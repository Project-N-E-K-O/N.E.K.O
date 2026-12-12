"""Stellar Window (Qingchuang & Xinghui) contract tests for auth & feedback standalone pages.

Covers the three standalone utility pages migrated onto static/css/neko-ui.css +
static/css/neko-page.css:
  - /cookies_login (templates/cookies_login.html + static/css/cookies_login.css)
  - /api/auth/guide (templates/cookies_guide.html + static/css/cookies_guide.css)
  - /api/proactive/feedback/manage (templates/feedback_devices.html + static/css/feedback_devices.css)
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

FEEDBACK_DEVICES_SAMPLE = [
    {
        "registration_id": "dev-main-desktop",
        "registration_version": 2,
        "display_name": "客厅主力电脑",
        "active": True,
        "is_current": True,
    },
    {
        "registration_id": "dev-work-laptop",
        "registration_version": 1,
        "display_name": "书房笔记本",
        "active": True,
        "is_current": False,
    },
    {
        "registration_id": "dev-old-tablet",
        "registration_version": 3,
        "display_name": "旧平板电脑",
        "active": False,
        "is_current": False,
    },
]

PAGE_SPECS = {
    "cookies_login": {
        "template": "cookies_login.html",
        "render_jinja": True,
        "path": "/cookies_login",
        "context": {"static_asset_version": "stellar-test"},
        "ready_selector": "#dynamic-fields .credential-input",
        "title_selector": ".nk-page-header__title",
    },
    "cookies_guide": {
        "template": "cookies_guide.html",
        "render_jinja": True,
        "path": "/api/auth/guide",
        "context": {"static_asset_version": "stellar-test"},
        "ready_selector": ".step[data-step='01'] img",
        "title_selector": ".nk-page-header__title",
    },
    "feedback_devices": {
        "template": "feedback_devices.html",
        "render_jinja": False,
        "path": "/api/proactive/feedback/manage",
        "context": {},
        "ready_selector": "#devices .feedback-device-row",
        "title_selector": ".nk-page-header__title",
    },
}


def _mount_page(
    page: Page,
    page_key: str,
    *,
    theme: str = "light",
    palette: str | None = None,
    viewport: tuple[int, int] = (1180, 780),
    query: str = "",
    ready_selector: str | None = None,
    settle_ms: int = 180,
    dismiss_feedback_info: bool = True,
    feedback_protocol: int = 2,
    feedback_upgrade: bool = False,
    feedback_devices: list[dict] | None = None,
    saved_cookie_platforms: set[str] | None = None,
) -> None:
    spec = PAGE_SPECS[page_key]
    if spec["render_jinja"]:
        html = TEMPLATES.get_template(spec["template"]).render(**spec["context"])
    else:
        html = (ROOT / "templates" / spec["template"]).read_text(encoding="utf-8")

    active_platforms = saved_cookie_platforms if saved_cookie_platforms is not None else {"netease", "bilibili"}
    devices_payload = feedback_devices if feedback_devices is not None else FEEDBACK_DEVICES_SAMPLE

    def route_handler(route):
        url = urlparse(route.request.url)
        path = url.path
        if path == spec["path"]:
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
            return
        if path.startswith("/static/"):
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
        elif path == "/api/auth/get_CanQRLoginList":
            payload = ["bilibili", "xhh"]
        elif path.startswith("/api/auth/cookies/"):
            platform = path.rsplit("/", 1)[-1]
            if route.request.method == "DELETE":
                active_platforms.discard(platform)
                payload = {"success": True, "message": "removed"}
            elif platform in active_platforms:
                payload = {
                    "success": True,
                    "data": {
                        "platform": platform,
                        "has_cookies": True,
                        "has_stored_credentials": True,
                        "credential_state": "active",
                    },
                }
            else:
                payload = {
                    "success": True,
                    "data": {
                        "platform": platform,
                        "has_cookies": False,
                        "has_stored_credentials": False,
                    },
                }
        elif path == "/api/proactive/feedback/status":
            payload = {
                "success": True,
                "owner_key": "stellar-owner",
                "protocol_version": feedback_protocol,
                "signed_in": True,
                "identity_verified": True,
                "upgrade_required": feedback_upgrade,
                "upload_paused": False,
                "fully_synced": False,
                "pending": 0,
                "settings_journal_pending": 0,
                "held": 0,
                "control_state": "ready",
            }
        elif path == "/api/proactive/feedback/devices":
            payload = {
                "success": True,
                "owner_key": "stellar-owner",
                "max_active_devices": 5,
                "activation_context": "stellar-activation-ctx",
                "devices": devices_payload,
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
        """
    )
    page.route("**/*", route_handler)
    target_url = f"http://neko.test{spec['path']}" + (f"?{query}" if query else "")
    page.goto(target_url, wait_until="domcontentloaded")
    page.wait_for_function("() => !window.i18next || window.i18next.isInitialized", timeout=10000)

    if page_key == "feedback_devices" and dismiss_feedback_info:
        page.evaluate(
            """() => {
                const dialog = document.getElementById('feedback-information');
                if (dialog && dialog.open) dialog.close();
            }"""
        )

    wait_sel = ready_selector
    if wait_sel is None:
        if page_key == "feedback_devices" and feedback_protocol != 2:
            wait_sel = "#coming-soon:not([hidden])"
        elif page_key == "feedback_devices" and feedback_upgrade:
            wait_sel = "#upgrade:not([hidden])"
        else:
            wait_sel = spec["ready_selector"]
    page.wait_for_selector(wait_sel, timeout=10000)

    if palette:
        page.evaluate("(id) => window.nekoTheme && window.nekoTheme.palettes && window.nekoTheme.palettes.set(id)", palette)
    elif not query:
        if theme == "dark":
            page.evaluate("() => document.documentElement.setAttribute('data-theme', 'dark')")
        else:
            page.evaluate("() => document.documentElement.removeAttribute('data-theme')")

    if settle_ms > 0:
        page.wait_for_timeout(settle_ms)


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
            const dayGoldExempt = (key) => [
                'warn', 'danger', 'status', 'star', 'upgrade',
            ].some((word) => key.includes(word));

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
                noHorizontalOverflow: document.documentElement.scrollWidth <= window.innerWidth,
            };
        }""",
        [theme == "dark", title_selector],
    )


@pytest.mark.frontend
@pytest.mark.parametrize("page_key", ["cookies_login", "cookies_guide", "feedback_devices"])
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_auth_feedback_pages_follow_stellar_typography_and_theme_tokens(
    page: Page,
    page_key: str,
    theme: str,
) -> None:
    _mount_page(page, page_key, theme=theme)
    result = _audit_typography_and_theme(
        page,
        theme=theme,
        title_selector=PAGE_SPECS[page_key]["title_selector"],
    )
    assert result["bodyFontMatches"] is True
    assert result["titleFontMatches"] is True
    assert result["maxWeight"] <= 500
    assert result["fontIssues"] == []
    assert result["colorIssues"] == []
    assert result["noHorizontalOverflow"] is True


@pytest.mark.frontend
@pytest.mark.parametrize("page_key", ["cookies_login", "cookies_guide", "feedback_devices"])
def test_auth_feedback_pages_respond_to_blackgold_palette_override(
    page: Page,
    page_key: str,
) -> None:
    _mount_page(page, page_key, theme="dark")
    xinghui = page.evaluate(
        """() => {
            const root = getComputedStyle(document.documentElement);
            return {
                litA: root.getPropertyValue('--nk-lit-a').trim(),
                skyA: root.getPropertyValue('--nk-sky-a').trim(),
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
    assert blackgold["litA"] != xinghui["litA"]


@pytest.mark.frontend
def test_cookies_login_anti_flat_dual_column_and_interactions(page: Page) -> None:
    _mount_page(page, "cookies_login", theme="light", viewport=(1180, 780))
    page.wait_for_selector(".status-card .plat-icon svg", timeout=5000)

    layout = page.evaluate(
        """() => {
            const sidebarEl = document.querySelector('.cookies-sidebar');
            const sidebar = sidebarEl.getBoundingClientRect();
            const stage = document.querySelector('.cookies-stage').getBoundingClientRect();
            const input = document.querySelector('#dynamic-fields .credential-input').getBoundingClientRect();
            const paw = document.querySelector('.encrypt-row .nk-pawmark').getBoundingClientRect();
            const submit = document.getElementById('submit-btn').getBoundingClientRect();
            const controls = getComputedStyle(document.querySelector('.neko-window-controls'));
            const activeTab = document.querySelector('.tab-btn.active');
            const delSvg = document.querySelector('.status-card .del-btn svg').getBoundingClientRect();
            return {
                dualColumn: stage.left > sidebar.right - 2 && Math.abs(stage.top - sidebar.top) < 20,
                unifiedSidebar: sidebarEl.classList.contains('nk-card') && sidebarEl.querySelectorAll('.nk-card, .nk-groupcard').length === 0,
                stageWidthOk: stage.width <= 720.5,
                pawAlignedWithInput: Math.abs(paw.left - input.left) <= 1.0,
                submitAlignedWithInput: Math.abs(submit.right - input.right) <= 1.0,
                submitAboveFold: submit.bottom <= 780,
                controlsFrameless: controls.backgroundColor === 'rgba(0, 0, 0, 0)' && parseFloat(controls.borderTopWidth) === 0,
                activeHasStarCorner: Boolean(activeTab && activeTab.classList.contains('nk-starcorner')),
                delIconVisible: delSvg.width >= 14 && delSvg.height >= 14,
                bodyHasStandalone: document.body.classList.contains('nk-standalone-page'),
            };
        }"""
    )
    assert layout == {
        "dualColumn": True,
        "unifiedSidebar": True,
        "stageWidthOk": True,
        "pawAlignedWithInput": True,
        "submitAlignedWithInput": True,
        "submitAboveFold": True,
        "controlsFrameless": True,
        "activeHasStarCorner": True,
        "delIconVisible": True,
        "bodyHasStandalone": True,
    }

    # Switch to Bilibili: QR prompt stays compact inline and off-theme-clean in dark mode.
    page.locator(".tab-btn[data-platform='bilibili']").click()
    page.wait_for_selector("#QRLogin .qr-open-btn", timeout=5000)
    qr_compact = page.evaluate(
        """() => {
            const prompt = document.querySelector('#QRLogin .qr-login-prompt').getBoundingClientRect();
            const btn = document.querySelector('#QRLogin .qr-open-btn').getBoundingClientRect();
            return btn.width < prompt.width * 0.5 && Math.abs((btn.top + btn.bottom) / 2 - (prompt.top + prompt.bottom) / 2) <= 2;
        }"""
    )
    assert qr_compact is True
    page.evaluate("() => window.nekoTheme.apply(true, { persist: false })")
    page.wait_for_timeout(260)
    bili_audit = _audit_typography_and_theme(page, theme="dark", title_selector=".nk-page-header__title")
    assert bili_audit["fontIssues"] == []
    assert bili_audit["colorIssues"] == []

    # Switch to YouTube: hides tutorial link, mounts nk-textarea.
    page.locator(".tab-btn[data-platform='youtube']").click()
    page.wait_for_selector("#input-cookie-string.nk-textarea", timeout=5000)
    assert page.locator("#main-panel > .tutorial-link").is_hidden()

    # Focus credential input triggers privacy mascot state and keeps aria-live bubble hidden.
    page.locator("#input-cookie-string").focus()
    privacy = page.evaluate(
        """() => ({
            privacyActive: document.querySelector('.character-banner').classList.contains('credential-privacy-active'),
            bubbleVisibility: getComputedStyle(document.querySelector('.mascot-bubble')).visibility,
        })"""
    )
    assert privacy == {"privacyActive": True, "bubbleVisibility": "hidden"}

    # Open delete confirmation dialog and verify button variants & theme audit.
    page.locator(".status-card .del-btn").first.click()
    page.wait_for_selector("#credential-confirm-dialog[open]", timeout=5000)
    dialog_check = page.evaluate(
        """() => {
            const cancel = document.querySelector('[data-confirm-cancel]');
            const accept = document.querySelector('[data-confirm-accept]');
            return {
                cancelGhost: cancel.classList.contains('nk-btn--ghost'),
                acceptDanger: accept.classList.contains('nk-btn--danger'),
            };
        }"""
    )
    assert dialog_check == {"cancelGhost": True, "acceptDanger": True}
    dialog_audit = _audit_typography_and_theme(page, theme="dark", title_selector=".nk-page-header__title")
    assert dialog_audit["fontIssues"] == []
    assert dialog_audit["colorIssues"] == []
    page.locator("[data-confirm-cancel]").click()
    page.wait_for_function("() => !document.getElementById('credential-confirm-dialog').open")

    # Narrow viewport collapses cleanly without horizontal overflow.
    page.set_viewport_size({"width": 640, "height": 780})
    page.wait_for_timeout(80)
    assert page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth") is True


@pytest.mark.frontend
def test_cookies_guide_anti_flat_single_column_and_theme_param(page: Page) -> None:
    _mount_page(page, "cookies_guide", theme="light", query="theme=dark", viewport=(900, 760))
    guide_state = page.evaluate(
        """() => {
            const shell = document.querySelector('.guide-shell').getBoundingClientRect();
            const stepsSection = document.querySelector('.steps');
            const firstStep = document.querySelector('.step[data-step="01"]').getBoundingClientRect();
            const imgs = Array.from(document.querySelectorAll('.steps img'));
            const backBtn = document.querySelector('.back-button');
            return {
                appliedDarkFromQuery: document.documentElement.getAttribute('data-theme') === 'dark',
                stageWidthOk: shell.width <= 720.5,
                unifiedStepsSheet: Boolean(stepsSection && stepsSection.classList.contains('nk-card')),
                firstStepInUpperHalf: firstStep.top < 260,
                stepCount: document.querySelectorAll('.step[data-step]').length,
                allImagesLoaded: imgs.length === 6 && imgs.every((img) => img.complete && img.naturalWidth > 0),
                backIsPrimary: Boolean(backBtn && backBtn.classList.contains('nk-btn--primary')),
            };
        }"""
    )
    assert guide_state == {
        "appliedDarkFromQuery": True,
        "stageWidthOk": True,
        "unifiedStepsSheet": True,
        "firstStepInUpperHalf": True,
        "stepCount": 5,
        "allImagesLoaded": True,
        "backIsPrimary": True,
    }
    dark_audit = _audit_typography_and_theme(page, theme="dark", title_selector=".nk-page-header__title")
    assert dark_audit["fontIssues"] == []
    assert dark_audit["colorIssues"] == []


@pytest.mark.frontend
def test_feedback_devices_static_html_states_and_anti_flat_geometry(page: Page) -> None:
    raw_html = (ROOT / "templates" / "feedback_devices.html").read_text(encoding="utf-8")
    assert "{{" not in raw_html
    assert "{%" not in raw_html

    # 1. Information dialog open on initial load: concise 2-sentence copy + 375x360 fit.
    _mount_page(
        page,
        "feedback_devices",
        theme="light",
        viewport=(900, 760),
        dismiss_feedback_info=False,
    )
    assert page.locator("#feedback-information[open]").is_visible()
    dialog_copy = page.evaluate(
        """() => ({
            paragraphCount: document.querySelectorAll('#feedback-information .feedback-information-body p').length,
            noteRemoved: document.getElementById('feedback-information-note') === null,
            dataLength: document.getElementById('feedback-information-data').textContent.trim().length,
            excludedText: document.getElementById('feedback-information-excluded').textContent.trim(),
        })"""
    )
    assert dialog_copy["paragraphCount"] == 2
    assert dialog_copy["noteRemoved"] is True
    assert dialog_copy["dataLength"] <= 35
    assert dialog_copy["excludedText"] == "不上传聊天记录、录音文件或屏幕截图。"

    dialog_audit = _audit_typography_and_theme(page, theme="light", title_selector=".nk-page-header__title")
    assert dialog_audit["fontIssues"] == []
    assert dialog_audit["colorIssues"] == []

    page.set_viewport_size({"width": 375, "height": 360})
    page.wait_for_timeout(80)
    fits_short = page.evaluate(
        """() => {
            const dialog = document.getElementById('feedback-information').getBoundingClientRect();
            const close = document.getElementById('feedback-information-close').getBoundingClientRect();
            return dialog.left >= 0 && dialog.right <= window.innerWidth
                && dialog.top >= 0 && dialog.bottom <= window.innerHeight
                && close.top >= dialog.top && close.bottom <= dialog.bottom
                && document.documentElement.scrollWidth <= window.innerWidth;
        }"""
    )
    assert fits_short is True

    # Dismiss dialog and verify single-sheet geometry & subpixel rail alignment at desktop width.
    page.set_viewport_size({"width": 900, "height": 760})
    page.locator("#feedback-information-close").click()
    page.wait_for_function("() => !document.getElementById('feedback-information').open")

    mgmt = page.evaluate(
        """() => {
            const stage = document.querySelector('.feedback-devices-stage').getBoundingClientRect();
            const cards = document.querySelectorAll('#management-content .nk-card, #management-content .nk-groupcard');
            const statusDot = document.querySelector('.feedback-status-line .nk-status-dot').getBoundingClientRect();
            const statusLine = document.getElementById('status').getBoundingClientRect();
            const refreshBtn = document.getElementById('refresh');
            const refreshRect = refreshBtn.getBoundingClientRect();
            const listRect = document.getElementById('devices').getBoundingClientRect();
            const rowLabel = document.querySelector('#devices .feedback-device-label').getBoundingClientRect();
            const removeBtn = document.querySelector('#devices .feedback-device-remove');
            const removeRect = removeBtn.getBoundingClientRect();
            const inputRect = document.getElementById('device-name').getBoundingClientRect();
            const activateBtn = document.getElementById('activate');
            const activateRect = activateBtn.getBoundingClientRect();
            return {
                stageWidthOk: stage.width <= 720.5,
                singleUnifiedSheet: cards.length === 1,
                listAboveFold: listRect.top < 260,
                statusDotCentered: Math.abs((statusDot.top + statusDot.bottom) / 2 - (statusLine.top + statusLine.bottom) / 2) <= 1.5,
                leftRailAligned: Math.abs(statusDot.left - rowLabel.left) <= 0.75 && Math.abs(rowLabel.left - inputRect.left) <= 0.75,
                rightRailAligned: Math.abs(refreshRect.right - removeRect.right) <= 0.75 && Math.abs(refreshRect.right - activateRect.right) <= 0.75,
                inlineComposerAligned: Math.abs(inputRect.top - activateRect.top) <= 1.5 && Math.abs(inputRect.height - activateRect.height) <= 1.5,
                removeIsDanger: removeBtn.classList.contains('nk-btn--danger'),
                activateIsPrimary: activateBtn.classList.contains('nk-btn--primary'),
                refreshIsSecondary: refreshBtn.classList.contains('nk-btn--secondary'),
            };
        }"""
    )
    assert mgmt == {
        "stageWidthOk": True,
        "singleUnifiedSheet": True,
        "listAboveFold": True,
        "statusDotCentered": True,
        "leftRailAligned": True,
        "rightRailAligned": True,
        "inlineComposerAligned": True,
        "removeIsDanger": True,
        "activateIsPrimary": True,
        "refreshIsSecondary": True,
    }

    # 2. Coming-soon fallback (protocol_version=1) in Xinghui dark theme.
    _mount_page(
        page,
        "feedback_devices",
        theme="dark",
        viewport=(900, 760),
        feedback_protocol=1,
    )
    assert page.locator("#coming-soon").is_visible()
    assert page.locator("#management-content").is_hidden()
    coming_soon_audit = _audit_typography_and_theme(page, theme="dark", title_selector=".nk-page-header__title")
    assert coming_soon_audit["fontIssues"] == []
    assert coming_soon_audit["colorIssues"] == []
    assert coming_soon_audit["noHorizontalOverflow"] is True
