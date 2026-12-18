"""Zero-backend Playwright and static contract tests for the upgraded storage-location overlay.

Covers:
  - Storage location onboarding intro, selection panel, restart preview, maintenance progress,
    and completion notice floating card (static/css/storage-location.css + frontend/app-shell/src/settings/app-storage-location.js)
  - Qingchuang (light), Xinghui (dark), and Blackgold (dark + data-nk-palette="blackgold") palettes
  - Typography (7-tier font sizes, weight <= 500, library font families) and zero off-theme colors
  - Legacy-host compatibility without neko-ui.css
"""

from __future__ import annotations

import json
import mimetypes
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest
from playwright.sync_api import Page, expect

from tests.static_app_parts import add_migrated_domain_bundle

ROOT = Path(__file__).resolve().parents[2]

STORAGE_CSS_REL = "static/css/storage-location.css"

PALETTES = [
    pytest.param("light", None, id="qingchuang"),
    pytest.param("dark", None, id="xinghui"),
    pytest.param("dark", "blackgold", id="blackgold"),
]

HOME_HEAD = (
    "<link rel='stylesheet' href='/static/css/index.css'>"
    "<link rel='stylesheet' href='/static/css/dark-mode.css'>"
    "<link rel='stylesheet' href='/static/css/neko-ui.css'>"
    "<link rel='stylesheet' href='/static/css/storage-location.css'>"
    "<script src='/static/neko-ui.js'></script>"
)

LEGACY_HEAD = (
    "<link rel='stylesheet' href='/static/css/dark-mode.css'>"
    "<link rel='stylesheet' href='/static/css/storage-location.css'>"
)

AUDIT_TYPOGRAPHY_JS = r"""(rootSelector) => {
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
        if (!text || /^[^\p{L}\p{N}]+$/u.test(text)) continue;
        const cs = getComputedStyle(node);
        if (cs.display === 'none' || cs.visibility === 'hidden' || Number(cs.opacity) === 0) continue;
        const size = Math.round(parseFloat(cs.fontSize) * 10) / 10;
        const weight = Number(cs.fontWeight);
        const family = firstFamily(cs.fontFamily);
        const tag = `${node.tagName.toLowerCase()}.${String(node.className || '').trim().replace(/\s+/g, '.')}`;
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

AUDIT_OFF_THEME_JS = r"""([rootSelector, isDark]) => {
    const parseColors = (text) => (String(text || '').match(/rgba?\([^)]*\)/g) || []).map((raw) => {
        const p = raw.replace(/rgba?\(|\)/g, '').replace(/\//g, ' ').split(/[\s,]+/).filter(Boolean).map(Number);
        return { r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1, raw };
    });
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
        const rect = node.getBoundingClientRect();
        if (rect.width < 1 || rect.height < 1) continue;
        const clsStr = String(typeof node.className === 'string' ? node.className : (node.className?.baseVal || ''));
        for (const pseudo of ['', '::before', '::after']) {
            const cs = getComputedStyle(node, pseudo || null);
            if (cs.display === 'none' || cs.visibility === 'hidden' || Number(cs.opacity) === 0) continue;
            if (pseudo && (cs.content === 'none' || cs.content === 'normal')) continue;
            const key = `${node.tagName.toLowerCase()}.${clsStr}${pseudo}`;
            if (!isDark && DAY_GOLD_ALLOWED.some((w) => key.includes(w))) continue;
            const props = [
                ['bg', cs.backgroundColor],
                ['img', cs.backgroundImage],
                ['shadow', cs.boxShadow],
                ['bt', parseFloat(cs.borderTopWidth) > 0 && cs.borderTopStyle !== 'none' ? cs.borderTopColor : ''],
                ['bl', parseFloat(cs.borderLeftWidth) > 0 && cs.borderLeftStyle !== 'none' ? cs.borderLeftColor : ''],
                ['outline', parseFloat(cs.outlineWidth) > 0 && cs.outlineStyle !== 'none' ? cs.outlineColor : ''],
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
    api_mocks: dict[str, Any] | None = None,
    viewport: dict[str, int] | None = None,
) -> None:
    mocks = api_mocks or {}
    head = LEGACY_HEAD if legacy else HOME_HEAD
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
def test_storage_location_template_and_css_contracts() -> None:
    index_html = (ROOT / "templates/index.html").read_text(encoding="utf-8")
    dark_idx = index_html.index("/static/css/dark-mode.css")
    ui_idx = index_html.index("/static/css/neko-ui.css")
    assert dark_idx < ui_idx

    assert f"/{STORAGE_CSS_REL}" in index_html
    assert index_html.index(f"/{STORAGE_CSS_REL}") > ui_idx, f"{STORAGE_CSS_REL} must load after neko-ui.css"
    css_text = (ROOT / STORAGE_CSS_REL).read_text(encoding="utf-8")
    css_no_comments = re.sub(r"/\*.*?\*/", "", css_text, flags=re.S)
    assert '[data-theme="dark"]' not in css_no_comments, f"{STORAGE_CSS_REL} must not contain [data-theme='dark'] overrides"

    lint_src = (ROOT / "docs/design/ui-overhaul/tools/design-lint.cjs").read_text(encoding="utf-8")
    assert f"'{STORAGE_CSS_REL}'" in lint_src, f"{STORAGE_CSS_REL} must be registered in design-lint.cjs PAGE_CSS"


@pytest.mark.frontend
@pytest.mark.parametrize(("theme", "palette"), PALETTES)
def test_storage_location_stellar_three_palettes_and_views(page: Page, theme: str, palette: str | None) -> None:
    status_ready = {"value": False}

    def status_response(_req):
        if not status_ready["value"]:
            return {
                "ok": True,
                "ready": False,
                "status": "maintenance",
                "lifecycle_state": "maintenance",
                "migration_stage": "transferring",
                "poll_interval_ms": 5000,
            }
        return {
            "ok": True,
            "ready": True,
            "completion_notice": {
                "completed": True,
                "completed_at": "2026-12-10T10:00:00Z",
                "target_root": "D:\\Games\\N.E.K.O",
                "retained_root": "C:\\Users\\demo\\AppData\\Local\\N.E.K.O",
                "retained_root_exists": True,
                "cleanup_available": True,
            },
        }

    mocks = {
        "/api/system/status": {"ok": True, "ready": False, "status": "migration_required", "storage": {"selection_required": True}},
        "/api/storage/location/bootstrap": {
            "ok": True,
            "selection_required": True,
            "blocking_reason": "selection_required",
            "current_root": "C:\\Users\\demo\\AppData\\Local\\N.E.K.O",
            "recommended_root": "D:\\Games\\N.E.K.O",
        },
        "/api/storage/location/select": {
            "ok": True,
            "result": "restart_required",
            "selected_root": "D:\\Games\\N.E.K.O",
            "restart_mode": "migrate",
            "estimated_required_bytes": 157286400,
            "target_free_bytes": 53687091200,
        },
        "/api/storage/location/status": status_response,
    }
    _mount_host(page, theme=theme, palette=palette, api_mocks=mocks)
    add_migrated_domain_bundle(page, "app-storage-location")
    page.wait_for_selector("#storage-location-overlay:not([hidden]) .storage-location-intro-card", timeout=5000)
    page.wait_for_timeout(450)

    # Intro view: sky glass + .nk-voice + no scrollbars + typography + colors
    intro_info = page.evaluate(
        """() => {
            const ov = document.querySelector('#storage-location-overlay');
            const modal = ov.querySelector('.storage-location-modal');
            const card = ov.querySelector('.storage-location-intro-card');
            const text = ov.querySelector('.storage-location-intro-text');
            return {
                ovPE: getComputedStyle(ov).pointerEvents,
                modalIce: modal.classList.contains('nk-glass--ice'),
                cardSky: card.classList.contains('nk-glass--sky'),
                textVoice: text.classList.contains('nk-voice'),
                noScrollH: modal.scrollHeight <= modal.clientHeight + 1,
                noScrollW: modal.scrollWidth <= modal.clientWidth + 1,
            };
        }"""
    )
    assert intro_info["ovPE"] == "auto"
    assert intro_info["modalIce"] is True
    assert intro_info["cardSky"] is True
    assert intro_info["textVoice"] is True
    assert intro_info["noScrollH"] is True
    assert intro_info["noScrollW"] is True
    assert page.evaluate(AUDIT_TYPOGRAPHY_JS, "#storage-location-overlay") == []
    assert page.evaluate(AUDIT_OFF_THEME_JS, ["#storage-location-overlay", theme == "dark"]) == []

    # Switch to Selection view -> verify monospace letter-spacing: 0 & no scrollbars
    page.click(".storage-location-intro-button--secondary")
    page.wait_for_selector(".storage-location-selection-panel")
    page.wait_for_timeout(200)
    sel_info = page.evaluate(
        """() => {
            const modal = document.querySelector('.storage-location-modal');
            const pathEl = document.querySelector('.storage-location-path');
            const cs = getComputedStyle(pathEl);
            return {
                letterSpacing: cs.letterSpacing,
                noScrollH: modal.scrollHeight <= modal.clientHeight + 1,
                noScrollW: modal.scrollWidth <= modal.clientWidth + 1,
            };
        }"""
    )
    assert sel_info["letterSpacing"] in ("0px", "normal")
    assert sel_info["noScrollH"] is True
    assert sel_info["noScrollW"] is True
    assert page.evaluate(AUDIT_TYPOGRAPHY_JS, "#storage-location-overlay") == []
    assert page.evaluate(AUDIT_OFF_THEME_JS, ["#storage-location-overlay", theme == "dark"]) == []

    # Trigger Restart Preview -> check preflight card
    page.click(".storage-location-selection-actions .storage-location-btn--primary")
    page.wait_for_selector(".storage-location-preview-panel:not([hidden])")
    assert page.evaluate(AUDIT_TYPOGRAPHY_JS, "#storage-location-overlay") == []
    assert page.evaluate(AUDIT_OFF_THEME_JS, ["#storage-location-overlay", theme == "dark"]) == []

    # Trigger Maintenance Progress view via external maintenance hook
    page.evaluate(
        """() => {
            window.appStorageLocation.enterExternalMaintenanceMode({
                status: 'maintenance',
                lifecycle_state: 'maintenance',
                migration_stage: 'transferring',
                target_root: 'D:\\\\Games\\\\N.E.K.O'
            });
        }"""
    )
    page.wait_for_selector(".storage-location-progress")
    assert page.evaluate(AUDIT_TYPOGRAPHY_JS, "#storage-location-overlay") == []
    assert page.evaluate(AUDIT_OFF_THEME_JS, ["#storage-location-overlay", theme == "dark"]) == []

    # Release startup gate & verify Completion Notice floating card
    status_ready["value"] = True
    page.evaluate(
        """async () => {
            document.querySelector('#storage-location-overlay').hidden = true;
            window.dispatchEvent(new CustomEvent('neko:startup-greeting-release', { detail: { released: true } }));
            await window.appStorageLocation.refreshCompletionNotice();
        }"""
    )
    page.wait_for_selector(".storage-location-completion-card:not([hidden])", timeout=5000)
    comp_info = page.evaluate(
        """() => {
            const card = document.querySelector('.storage-location-completion-card');
            const later = card.querySelector('.storage-location-completion-later');
            const link = card.querySelector('.storage-location-completion-link');
            return {
                cardSky: card.classList.contains('nk-glass--sky'),
                laterGhost: later.classList.contains('nk-btn--ghost') && later.hasAttribute('data-nk-ghost-exit'),
                laterBorder: getComputedStyle(later).borderTopWidth,
                linkUnderlineH: getComputedStyle(link, '::after').height,
                linkUnderlineOp: getComputedStyle(link, '::after').opacity,
            };
        }"""
    )
    assert comp_info["cardSky"] is True
    assert comp_info["laterGhost"] is True
    assert comp_info["laterBorder"] == "0px"
    assert comp_info["linkUnderlineH"] == "1px"
    assert comp_info["linkUnderlineOp"] == "0.28"
    assert page.evaluate(AUDIT_TYPOGRAPHY_JS, ".storage-location-completion-card") == []
    assert page.evaluate(AUDIT_OFF_THEME_JS, [".storage-location-completion-card", theme == "dark"]) == []


@pytest.mark.frontend
@pytest.mark.parametrize("legacy", [False, True])
def test_paused_migration_requires_confirmation_and_keeps_backups(page: Page, legacy: bool) -> None:
    txid = "0123456789abcdef0123456789abcdef"
    target = r"D:\Games\N.E.K.O" if legacy else r"/data/a\b/N.E.K.O"
    retained = (target + "\\.smtx\\" if legacy else target + "/.smtx/") + txid[:12]
    paused = {
        "ok": True, "ready": False, "status": "maintenance", "migration_pending": True,
        "blocking_reason": "migration_pending", "storage": {"migration_pending": True},
        "migration": {
            "txid": txid, "status": "rollback_required", "error_code": "migration_publish_conflict",
            "target_root": target, "can_accept_target": True, "transaction_root": retained,
        },
    }
    requests = []

    def accept(request):
        requests.append((request.headers.get("x-neko-storage-action"), request.post_data_json))
        return {"ok": True, "result": "restart_initiated", "retained_transaction_root": retained}

    mocks = {
        "/api/system/status": paused,
        "/api/storage/location/bootstrap": paused,
        "/api/storage/location/status": paused,
        "/api/storage/location/migration/accept-target": accept,
    }
    _mount_host(page, legacy=legacy, api_mocks=mocks)
    add_migrated_domain_bundle(page, "app-storage-location")
    action = page.get_by_role("button", name="使用目标现有数据")
    prompts = []
    page.once("dialog", lambda dialog: (prompts.append(dialog.message), dialog.dismiss()))
    action.click(timeout=5000)
    assert retained in prompts[0]
    assert not requests
    # The locale listener replaces the entire modal. A response must update
    # the new controls and survive a second rebuild after the request ends.
    page.evaluate("""() => {
        const fetch = window.fetch.bind(window);
        window.fetch = async (...args) => {
            const response = await fetch(...args);
            if (args[0] === '/api/storage/location/migration/accept-target') {
                window.dispatchEvent(new Event('localechange'));
            }
            return response;
        };
    }""")
    page.once("dialog", lambda dialog: dialog.accept())
    action.click()
    expect(page.get_by_role("status").filter(has_text=retained)).to_be_visible()
    page.evaluate("window.dispatchEvent(new Event('localechange'))")
    expect(page.get_by_role("status").filter(has_text=retained)).to_be_visible(timeout=1500)
    expect(action).to_be_hidden()
    assert requests == [("accept-target", {"txid": txid, "confirmed": True})]

    # On the next launch, keep the transaction visible without offering deletion.
    ready = {
        "ok": True, "ready": True, "status": "ready", "storage": {"migration_pending": False},
        "completion_notice": {
            "completed": True, "accepted_existing_target": True, "target_root": target,
            "retained_root": retained, "retained_root_exists": True, "cleanup_available": False,
        },
    }
    _mount_host(page, legacy=legacy, api_mocks={
        "/api/system/status": ready,
        "/api/storage/location/status": ready,
        "/api/storage/location/bootstrap": ready,
    })
    add_migrated_domain_bundle(page, "app-storage-location")
    page.evaluate("window.dispatchEvent(new CustomEvent('neko:startup-greeting-release', {detail:{released:true}}))")
    card = page.locator(".storage-location-completion-card")
    expect(card.get_by_text(retained, exact=True)).to_be_visible()
    expect(card.locator(".storage-location-btn--primary")).to_be_hidden()


@pytest.mark.frontend
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_legacy_hosts_without_neko_ui_render_storage_location_cleanly(page: Page, theme: str) -> None:
    mocks = {
        "/api/system/status": {"ok": True, "ready": False, "status": "migration_required", "storage": {"selection_required": True}},
        "/api/storage/location/bootstrap": {
            "ok": True,
            "selection_required": True,
            "blocking_reason": "selection_required",
            "current_root": "C:\\Legacy\\N.E.K.O",
            "recommended_root": "D:\\Legacy\\N.E.K.O",
        },
    }
    _mount_host(page, theme=theme, legacy=True, api_mocks=mocks)
    add_migrated_domain_bundle(page, "app-storage-location")
    page.wait_for_selector("#storage-location-overlay:not([hidden]) .storage-location-intro-card", timeout=5000)
    storage_legacy = page.evaluate(
        """() => {
            const modal = document.querySelector('.storage-location-modal');
            const btn = document.querySelector('.storage-location-intro-button--primary');
            return {
                bg: getComputedStyle(modal).backgroundColor,
                btnH: Math.round(btn.getBoundingClientRect().height),
                btnRadius: getComputedStyle(btn).borderTopLeftRadius,
            };
        }"""
    )
    assert storage_legacy["bg"] != "rgba(0, 0, 0, 0)"
    assert storage_legacy["btnH"] >= 36
    assert storage_legacy["btnRadius"] == "999px"


@pytest.mark.frontend
def test_storage_location_long_path_and_short_viewport_stay_scrollable(page: Page) -> None:
    """Long current roots stay single-line truncated and overflowing modal content stays scrollable."""
    deep_root = "C:\\" + "\\".join(f"deeply_nested_segment_{i:02d}" for i in range(18)) + "\\N.E.K.O"
    mocks = {
        "/api/system/status": {"ok": True, "ready": False, "status": "migration_required", "storage": {"selection_required": True}},
        "/api/storage/location/bootstrap": {
            "ok": True,
            "selection_required": True,
            "blocking_reason": "selection_required",
            "current_root": deep_root,
            "recommended_root": "D:\\NekoData\\N.E.K.O",
        },
    }
    _mount_host(page, theme="light", api_mocks=mocks)
    page.set_viewport_size({"width": 900, "height": 420})
    add_migrated_domain_bundle(page, "app-storage-location")
    page.wait_for_selector("#storage-location-overlay:not([hidden]) .storage-location-intro-card", timeout=5000)
    page.locator(".storage-location-intro-actions .nk-btn--secondary").click()
    page.wait_for_selector(".storage-location-selection-panel:visible", timeout=5000)

    metrics = page.evaluate(
        """() => {
            const modal = document.querySelector('.storage-location-modal');
            const inlinePath = document.querySelector('.storage-location-path-item--inline .storage-location-path');
            const mcs = getComputedStyle(modal);
            const pcs = getComputedStyle(inlinePath);
            modal.scrollTop = modal.scrollHeight;
            const actions = document.querySelector('.storage-location-actions');
            const aRect = actions.getBoundingClientRect();
            return {
                modalOverflowY: mcs.overflowY,
                modalOverflowX: mcs.overflowX,
                inlineWhiteSpace: pcs.whiteSpace,
                inlineTextOverflow: pcs.textOverflow,
                inlineHeight: Math.round(inlinePath.getBoundingClientRect().height),
                inlineTitle: inlinePath.title,
                actionsReachable: aRect.bottom <= window.innerHeight + 1,
            };
        }"""
    )
    assert metrics["modalOverflowY"] == "auto", metrics
    assert metrics["modalOverflowX"] == "hidden", metrics
    assert metrics["inlineWhiteSpace"] == "nowrap", metrics
    assert metrics["inlineTextOverflow"] == "ellipsis", metrics
    assert metrics["inlineHeight"] <= 44, metrics
    assert metrics["inlineTitle"] == deep_root, metrics
    assert metrics["actionsReachable"] is True, metrics
