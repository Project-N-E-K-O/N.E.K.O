"""Stellar Window (Qingchuang & Xinghui) contract tests for the custom avatar tool editor.

Covers:
  - /avatar_tool_editor standalone shell (templates/avatar_tool_editor.html +
    static/css/avatar_tool_editor.css)
  - React custom avatar tool editor workspace, interaction flow canvas, presets,
    interaction inspector, tool settings, surprise controls, and in-chat item manager
    across Qingchuang (day), Xinghui (night), and Black-Gold palettes.
"""

from __future__ import annotations

import json
import mimetypes
import os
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
BUNDLE_JS = ROOT / "static" / "react" / "neko-chat" / "neko-chat-window.iife.js"
BUNDLE_CSS = ROOT / "static" / "react" / "neko-chat" / "neko-chat-window.css"

LOCAL_TOOL_ID = "local-12345678-1234-4123-8123-123456789abc"
DEFAULT_LIMITS = {
    "maxTools": 64,
    "maxNameChars": 20,
    "maxMeaningChars": 100,
    "maxChangeImages": 16,
    "maxImages": 17,
    "maxInteractions": 16,
    "maxLinks": 32,
    "maxDelayMs": 600000,
    "maxImageBytes": 8_388_608,
    "maxImagePixels": 16_000_000,
    "maxAudioBytes": 5_242_880,
    "maxAudioDurationMs": 10_000,
    "maxTotalBytes": 268_435_456,
}

MOCK_TOOL_LIST_ITEM = {
    "recordVersion": 3,
    "id": LOCAL_TOOL_ID,
    "revision": "3-1",
    "name": "星糖棒棒",
    "initialImageUrl": f"/user_avatar_tools/{LOCAL_TOOL_ID}/image-000.png?v=3-1",
    "runtime": {
        "images": [
            {
                "id": "img-1",
                "url": f"/user_avatar_tools/{LOCAL_TOOL_ID}/image-000.png?v=3-1",
                "hasMeaning": True,
            },
            {
                "id": "img-2",
                "url": f"/user_avatar_tools/{LOCAL_TOOL_ID}/image-001.png?v=3-1",
                "hasMeaning": True,
            },
        ],
        "initialImageId": "img-1",
        "initialInteractionIds": ["ix-1"],
        "interactions": [
            {
                "id": "ix-1",
                "trigger": {"kind": "mouse-click"},
                "actions": {
                    "press": {"kind": "show", "imageId": "img-2"},
                    "release": {"kind": "keep"},
                },
            },
            {
                "id": "ix-2",
                "trigger": {"kind": "after", "delayMs": 1200},
                "actions": {
                    "complete": {"kind": "show", "imageId": "img-1"},
                },
            },
        ],
        "links": [{"from": "ix-1", "to": "ix-2"}],
        "special": {
            "probability": 0.25,
            "imageUrl": f"/user_avatar_tools/{LOCAL_TOOL_ID}/special.png?v=3-1",
            "hasMeaning": True,
        },
    },
}

MOCK_TOOL_DETAIL = {
    "recordVersion": 3,
    "id": LOCAL_TOOL_ID,
    "revision": "3-1",
    "name": "星糖棒棒",
    "images": [
        {
            "id": "img-1",
            "name": "常态糖果",
            "meaning": "递给她一颗未拆开的星星棒棒糖",
            "resource": "image-000.png",
            "url": f"/user_avatar_tools/{LOCAL_TOOL_ID}/image-000.png?v=3-1",
        },
        {
            "id": "img-2",
            "name": "咬了一口",
            "meaning": "她咬了一口棒棒糖，露出甜甜的笑",
            "resource": "image-001.png",
            "url": f"/user_avatar_tools/{LOCAL_TOOL_ID}/image-001.png?v=3-1",
        },
    ],
    "initialImageId": "img-1",
    "imageInteractions": {
        "initialImagePosition": {"x": 20, "y": 95},
        "initialLinks": [{"to": "ix-1", "sourceSide": "right", "targetSide": "left"}],
        "items": [
            {
                "id": "ix-1",
                "name": "点一下递出",
                "trigger": {"kind": "mouse-click"},
                "actions": {
                    "press": {"kind": "show", "imageId": "img-2"},
                    "release": {"kind": "keep"},
                },
                "editorPosition": {"x": 265, "y": 80},
            },
            {
                "id": "ix-2",
                "name": "稍后恢复",
                "trigger": {"kind": "after", "delayMs": 1200},
                "actions": {
                    "complete": {"kind": "show", "imageId": "img-1"},
                },
                "editorPosition": {"x": 265, "y": 250},
            },
        ],
        "links": [{"from": "ix-1", "to": "ix-2", "sourceSide": "bottom", "targetSide": "top"}],
    },
    "special": {
        "probability": 0.25,
        "image": {
            "resource": "special.png",
            "url": f"/user_avatar_tools/{LOCAL_TOOL_ID}/special.png?v=3-1",
        },
        "meaning": "彩蛋：抽中闪亮金星糖，她眼睛一下子亮起来",
    },
}

MOCK_ASSET_FILES = {
    "image-000.png": ROOT / "static" / "assets" / "avatar-tools" / "lollipop" / "primary-icon.png",
    "image-001.png": ROOT / "static" / "assets" / "avatar-tools" / "lollipop" / "secondary-icon.png",
    "special.png": ROOT / "static" / "assets" / "avatar-tools" / "lollipop" / "tertiary-icon.png",
}


def _require_built_react_bundle() -> None:
    if not BUNDLE_JS.is_file() or not BUNDLE_CSS.is_file():
        pytest.skip("react-neko-chat bundle not built; run `npm run build` in frontend/react-neko-chat")


def _build_route_handler(page_html: str, page_path: str):
    def route_handler(route):
        url = urlparse(route.request.url)
        path = url.path
        if path == page_path:
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=page_html)
            return
        if path.startswith("/static/"):
            asset = ROOT / path.lstrip("/")
            if asset.is_file():
                mime = mimetypes.guess_type(asset.name)[0] or "application/octet-stream"
                if mime.startswith("text/") or mime in (
                    "application/javascript",
                    "application/json",
                    "image/svg+xml",
                ):
                    mime = f"{mime}; charset=utf-8"
                route.fulfill(status=200, content_type=mime, body=asset.read_bytes())
                return
            route.fulfill(status=404, body=b"")
            return
        if path.startswith(f"/user_avatar_tools/{LOCAL_TOOL_ID}/"):
            filename = path.rsplit("/", 1)[-1]
            asset = MOCK_ASSET_FILES.get(filename)
            if asset and asset.is_file():
                route.fulfill(status=200, content_type="image/png", body=asset.read_bytes())
                return
            route.fulfill(status=404, body=b"")
            return

        if path == "/api/avatar-tools":
            payload = {"ok": True, "items": [MOCK_TOOL_LIST_ITEM], "limits": DEFAULT_LIMITS}
        elif path == f"/api/avatar-tools/{LOCAL_TOOL_ID}":
            payload = {"ok": True, "detail": MOCK_TOOL_DETAIL, "limits": DEFAULT_LIMITS}
        elif path == "/api/config/page_config":
            payload = {"lanlan_name": "小葵", "language": "zh-CN", "autostart_csrf_token": "stellar-csrf-token"}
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

    return route_handler


def _mount_editor_page(
    page: Page,
    *,
    mode: str = "edit",
    theme: str = "light",
    palette: str | None = None,
    viewport: tuple[int, int] = (1280, 820),
    settle_ms: int = 240,
) -> None:
    _require_built_react_bundle()
    html = TEMPLATES.get_template("avatar_tool_editor.html").render(
        static_asset_version="stellar-test",
        react_chat_asset_version="stellar-test",
    )
    query = f"?mode=edit&toolId={LOCAL_TOOL_ID}" if mode == "edit" else "?mode=create"
    page.set_viewport_size({"width": viewport[0], "height": viewport[1]})
    page.add_init_script(
        f"""
        localStorage.setItem('neko-dark-mode', {json.dumps('true' if theme == 'dark' else 'false')});
        localStorage.removeItem('neko-palette-dark');
        localStorage.removeItem('neko-palette-light');
        localStorage.setItem('i18nextLng', 'zh-CN');
        """
    )
    page.route("**/*", _build_route_handler(html, "/avatar_tool_editor"))
    page.goto(f"http://127.0.0.1:48911/avatar_tool_editor{query}", wait_until="domcontentloaded")
    page.wait_for_function("() => !window.i18next || window.i18next.isInitialized", timeout=10000)
    page.wait_for_selector(".avatar-tool-editor-workspace", timeout=10000)
    if mode == "edit":
        page.wait_for_selector(".avatar-tool-image-card", timeout=10000)
    if palette:
        page.evaluate(
            "(id) => window.nekoTheme && window.nekoTheme.palettes && window.nekoTheme.palettes.set(id)",
            palette,
        )
    elif theme == "dark":
        page.evaluate("() => document.documentElement.setAttribute('data-theme', 'dark')")
    else:
        page.evaluate("() => document.documentElement.removeAttribute('data-theme')")
    if settle_ms > 0:
        page.wait_for_timeout(settle_ms)


def _mount_chat_manager_harness(
    page: Page,
    *,
    theme: str = "light",
    viewport: tuple[int, int] = (1280, 820),
    settle_ms: int = 220,
) -> None:
    _require_built_react_bundle()
    harness_html = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8">
  <title>Avatar Tool Manager Harness</title>
  <script src="/static/i18n-i18next.js?v=stellar-test"></script>
  <link rel="stylesheet" href="/static/css/neko-ui.css?v=stellar-test">
  <link rel="stylesheet" href="/static/react/neko-chat/neko-chat-window.css?v=stellar-test">
  <script src="/static/common_dialogs.js?v=stellar-test"></script>
  <script src="/static/theme-manager.js?v=stellar-test"></script>
  <script src="/static/neko-ui.js?v=stellar-test" defer></script>
</head>
<body class="nk" style="margin:0; width:100vw; height:100vh; overflow:hidden; background:var(--nk-bg);">
  <div id="react-chat-window-root" style="width:100%; height:100%;"></div>
  <script src="/static/react/neko-chat/neko-chat-window.iife.js?v=stellar-test"></script>
  <script>
    window.NekoChatWindow.mountChatWindow(document.getElementById('react-chat-window-root'), {
      chatSurfaceMode: 'full',
      messages: [],
    });
  </script>
</body>
</html>"""
    page.set_viewport_size({"width": viewport[0], "height": viewport[1]})
    page.add_init_script(
        f"""
        localStorage.setItem('neko-dark-mode', {json.dumps('true' if theme == 'dark' else 'false')});
        localStorage.removeItem('neko-palette-dark');
        localStorage.removeItem('neko-palette-light');
        localStorage.setItem('i18nextLng', 'zh-CN');
        """
    )
    page.route("**/*", _build_route_handler(harness_html, "/manager_harness"))
    page.goto("http://127.0.0.1:48911/manager_harness", wait_until="domcontentloaded")
    page.wait_for_function("() => !window.i18next || window.i18next.isInitialized", timeout=10000)
    page.wait_for_selector(".composer-tool-btn--props", timeout=10000)
    if theme == "dark":
        page.evaluate("() => document.documentElement.setAttribute('data-theme', 'dark')")
    else:
        page.evaluate("() => document.documentElement.removeAttribute('data-theme')")
    page.locator(".composer-tool-btn--props").click()
    page.wait_for_selector(".full-avatar-tool-settings-button", timeout=5000)
    page.locator(".full-avatar-tool-settings-button").click()
    page.wait_for_selector(".avatar-tool-manager-dialog", timeout=10000)
    if settle_ms > 0:
        page.wait_for_timeout(settle_ms)


def _audit_typography_and_theme(
    page: Page,
    *,
    theme: str,
    title_selector: str | None = ".nk-page-header__title",
    root_selector: str | None = None,
) -> dict:
    return page.evaluate(
        """([isDark, titleSel, rootSel]) => {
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
                'warn', 'danger', 'badge', 'status', 'star', 'nk-btn--primary::after',
                'is-active', 'nk-switch', 'initial-badge',
            ].some((word) => key.includes(word));

            const scopeRoot = rootSel ? document.querySelector(rootSel) : document.body;
            const bodyFont = first(getComputedStyle(document.body).fontFamily);
            const titleNode = titleSel ? document.querySelector(titleSel) : null;
            const titleFont = titleNode ? first(getComputedStyle(titleNode).fontFamily) : null;
            const fontIssues = [];
            const colorIssues = [];
            let maxWeight = 0;

            const nodes = scopeRoot ? [scopeRoot, ...Array.from(scopeRoot.querySelectorAll('*'))] : [];
            for (const node of nodes) {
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
                        fontIssues.push(`${node.tagName.toLowerCase()}.${String(node.className || '').trim()}: ${issues.join(', ')} (${ownText.slice(0, 14)})`);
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
                titleFontMatches: !titleSel || titleFont === first(root.getPropertyValue('--nk-font-display')),
                maxWeight,
                fontIssues,
                colorIssues,
            };
        }""",
        [theme == "dark", title_selector, root_selector],
    )


def _maybe_save_shot(page: Page, filename: str) -> None:
    shot_dir = os.environ.get("NEKO_STELLAR_AVATAR_TOOLS_SHOT_DIR", "").strip()
    if not shot_dir:
        return
    target = Path(shot_dir)
    target.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(target / filename), full_page=False)


def test_avatar_tool_editor_template_uses_stellar_shell() -> None:
    """Standalone editor template must load the stellar stylesheet stack without legacy dark-mode or inline styles."""
    html = (ROOT / "templates" / "avatar_tool_editor.html").read_text(encoding="utf-8")
    assert "/static/css/neko-ui.css" in html
    assert "/static/css/window_controls.css" in html
    assert "/static/css/neko-page.css" in html
    assert "/static/css/avatar_tool_editor.css" in html
    assert "/static/theme-manager.js" in html
    assert "/static/neko-ui.js" in html
    assert "dark-mode.css" not in html
    assert "<style" not in html.lower()
    assert 'class="nk nk-standalone-page avatar-tool-editor-page"' in html
    assert 'class="nk-page-header avatar-tool-editor-header"' in html
    assert 'class="nk-page-header__title"' in html


@pytest.mark.frontend
@pytest.mark.parametrize("mode", ["create", "edit"])
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_avatar_tool_editor_follows_stellar_typography_and_theme_tokens(
    page: Page,
    mode: str,
    theme: str,
) -> None:
    """All visible typography and colors in both create and edit modes must obey Qingchuang/Xinghui tokens."""
    _mount_editor_page(page, mode=mode, theme=theme)
    result = _audit_typography_and_theme(page, theme=theme)
    assert result["bodyFontMatches"] is True
    assert result["titleFontMatches"] is True
    assert result["maxWeight"] <= 500
    assert result["fontIssues"] == []
    assert result["colorIssues"] == []


@pytest.mark.frontend
def test_avatar_tool_editor_responds_to_blackgold_palette_override(page: Page) -> None:
    """Switching to the blackgold dark palette must propagate into root tokens and React editor primary buttons."""
    _mount_editor_page(page, mode="edit", theme="dark")
    before = page.evaluate(
        """() => {
            const root = getComputedStyle(document.documentElement);
            const save = document.querySelector('.avatar-tool-create-actions .avatar-tool-manager-action.primary');
            return {
                skyA: root.getPropertyValue('--nk-sky-a').trim(),
                saveBg: save ? `${getComputedStyle(save).backgroundColor}|${getComputedStyle(save).backgroundImage}` : '',
            };
        }"""
    )
    page.evaluate("() => window.nekoTheme.palettes.set('blackgold')")
    page.wait_for_timeout(120)
    after = page.evaluate(
        """() => {
            const root = getComputedStyle(document.documentElement);
            const save = document.querySelector('.avatar-tool-create-actions .avatar-tool-manager-action.primary');
            return {
                theme: document.documentElement.getAttribute('data-theme'),
                palette: document.documentElement.getAttribute('data-nk-palette'),
                skyA: root.getPropertyValue('--nk-sky-a').trim(),
                saveBg: save ? `${getComputedStyle(save).backgroundColor}|${getComputedStyle(save).backgroundImage}` : '',
            };
        }"""
    )
    assert after["theme"] == "dark"
    assert after["palette"] == "blackgold"
    assert after["skyA"] != before["skyA"]
    assert after["saveBg"] != "" and after["saveBg"] != before["saveBg"]
    audit = _audit_typography_and_theme(page, theme="dark")
    assert audit["fontIssues"] == []
    assert audit["colorIssues"] == []


@pytest.mark.frontend
def test_avatar_tool_editor_header_and_antiflat_geometry(page: Page) -> None:
    """Standalone header, window controls, two-column split, collapsed privacy note, and unique primary CTA."""
    _mount_editor_page(page, mode="edit", theme="light", viewport=(1280, 820))
    geom = page.evaluate(
        """() => {
            const header = document.querySelector('.nk-page-header');
            const controls = document.querySelector('.neko-window-controls');
            const stage = document.querySelector('.avatar-tool-workspace-stage');
            const settings = document.querySelector('.avatar-tool-workspace-settings');
            const disclosure = document.querySelector('.avatar-tool-privacy-disclosure');
            const primaries = Array.from(document.querySelectorAll('.nk-btn--primary'));
            const save = document.querySelector('.avatar-tool-create-actions .avatar-tool-manager-action.primary');
            return {
                headerHeight: header ? header.getBoundingClientRect().height : 0,
                controlsBorderWidth: controls ? parseFloat(getComputedStyle(controls).borderTopWidth) : -1,
                stageRect: stage ? stage.getBoundingClientRect().toJSON() : null,
                settingsRect: settings ? settings.getBoundingClientRect().toJSON() : null,
                disclosureOpen: disclosure ? disclosure.open : null,
                primaryCount: primaries.length,
                saveRect: save ? save.getBoundingClientRect().toJSON() : null,
                viewportWidth: window.innerWidth,
                viewportHeight: window.innerHeight,
                scrollWidth: document.documentElement.scrollWidth,
            };
        }"""
    )
    assert 38 <= geom["headerHeight"] <= 68
    assert geom["controlsBorderWidth"] == 0
    assert geom["stageRect"] is not None and geom["settingsRect"] is not None
    assert geom["settingsRect"]["left"] >= geom["stageRect"]["right"] - 2
    assert geom["disclosureOpen"] is False
    assert geom["primaryCount"] == 1
    assert geom["saveRect"] is not None
    assert geom["saveRect"]["right"] + 8 <= geom["viewportWidth"]
    assert geom["saveRect"]["bottom"] <= geom["viewportHeight"]
    assert geom["scrollWidth"] <= geom["viewportWidth"] + 1

    # Progressive disclosure opens on demand and closes cleanly.
    page.locator(".avatar-tool-privacy-summary").click()
    assert page.locator(".avatar-tool-privacy-disclosure").evaluate("el => el.open") is True
    page.locator(".avatar-tool-privacy-summary").click()
    assert page.locator(".avatar-tool-privacy-disclosure").evaluate("el => el.open") is False


@pytest.mark.frontend
def test_avatar_tool_editor_interactive_canvas_presets_inspector_and_surprise(page: Page) -> None:
    """Exercise presets dropdown direction, edge style switch, node creation, inspector tab, and surprise slider."""
    _mount_editor_page(page, mode="edit", theme="light", viewport=(1280, 820))

    # 1. Open presets dropdown and verify downward opening inside viewport.
    trigger = page.locator(".avatar-tool-preset-trigger")
    trigger.click()
    page.wait_for_selector(".avatar-tool-preset-menu", timeout=5000)
    menu_geom = page.evaluate(
        """() => {
            const t = document.querySelector('.avatar-tool-preset-trigger').getBoundingClientRect();
            const m = document.querySelector('.avatar-tool-preset-menu').getBoundingClientRect();
            return {
                triggerBottom: t.bottom,
                menuTop: m.top,
                menuBottom: m.bottom,
                menuRight: m.right,
                viewportWidth: window.innerWidth,
                viewportHeight: window.innerHeight,
            };
        }"""
    )
    assert menu_geom["menuTop"] >= menu_geom["triggerBottom"] - 2
    assert menu_geom["menuBottom"] <= menu_geom["viewportHeight"]
    assert menu_geom["menuRight"] <= menu_geom["viewportWidth"]
    trigger.click()

    # 2. Switch edge style segmented control and confirm SVG edges remain rendered.
    curve_btn = page.locator(".avatar-tool-edge-style button").nth(1)
    curve_btn.click()
    assert curve_btn.get_attribute("aria-pressed") == "true"
    assert page.locator(".react-flow__edge-path").count() >= 2

    # 3. Click an existing interaction node to open the Interaction settings inspector.
    page.locator(".avatar-tool-interaction-node:not(.is-initial)").first.click()
    page.wait_for_selector(".avatar-tool-interaction-inspector", timeout=5000)
    assert page.locator(".avatar-tool-interaction-inspector .nk-btn--secondary").count() >= 1
    assert page.locator(".avatar-tool-interaction-inspector .nk-btn--danger").count() >= 1
    select_style = page.evaluate(
        """() => {
            const sel = document.querySelector('.avatar-tool-interaction-field select');
            const wrap = document.querySelector('.avatar-tool-select-wrap');
            const cs = sel ? getComputedStyle(sel) : null;
            const caret = wrap ? getComputedStyle(wrap, '::after') : null;
            return {
                appearance: cs ? cs.appearance : '',
                paddingRight: cs ? parseFloat(cs.paddingRight) : 0,
                textOverflow: cs ? cs.textOverflow : '',
                caretMask: caret ? (caret.maskImage || caret.webkitMaskImage || '') : '',
            };
        }"""
    )
    assert select_style["appearance"] == "none"
    assert select_style["paddingRight"] >= 32
    assert select_style["textOverflow"] == "ellipsis"
    assert "url(" in select_style["caretMask"]
    audit_inspector = _audit_typography_and_theme(page, theme="light")
    assert audit_inspector["fontIssues"] == []
    assert audit_inspector["colorIssues"] == []

    # 4. Switch back to Tool settings tab and verify star radio, native .nk-switch and .nk-slider.
    page.locator('.avatar-tool-create-pane-tabs [role="tab"]').first.click()
    page.wait_for_selector(".avatar-tool-create-special-toggle input.nk-switch", timeout=5000)
    controls_state = page.evaluate(
        """() => {
            const radio = document.querySelector('.avatar-tool-image-detail-initial-control input[type="radio"]');
            const radioCs = radio ? getComputedStyle(radio) : null;
            const radioStar = radio ? getComputedStyle(radio, '::after') : null;
            const sw = document.querySelector('.avatar-tool-create-special-toggle input.nk-switch');
            const sl = document.querySelector('.avatar-tool-create-special-probability input.nk-slider');
            return {
                radioChecked: radio ? radio.checked : false,
                radioAppearance: radioCs ? radioCs.appearance : '',
                radioStarOpacity: radioStar ? Number(radioStar.opacity) : 0,
                radioStarMask: radioStar ? (radioStar.maskImage || radioStar.webkitMaskImage || '') : '',
                switchChecked: sw ? sw.checked : false,
                hasNkSlider: sl ? sl.classList.contains('nk-slider') : false,
                pVar: sl ? sl.style.getPropertyValue('--p').trim() : '',
            };
        }"""
    )
    assert controls_state["radioChecked"] is True
    assert controls_state["radioAppearance"] == "none"
    assert controls_state["radioStarOpacity"] == 1
    assert "url(" in controls_state["radioStarMask"]
    assert controls_state["switchChecked"] is True
    assert controls_state["hasNkSlider"] is True
    assert controls_state["pVar"].endswith("%")


@pytest.mark.frontend
def test_avatar_tool_editor_narrow_viewport_stacks_without_overflow(page: Page) -> None:
    """Narrow viewports stack stage and settings cleanly without horizontal overflow."""
    _mount_editor_page(page, mode="edit", theme="dark", viewport=(760, 820))
    layout = page.evaluate(
        """() => {
            const stage = document.querySelector('.avatar-tool-workspace-stage').getBoundingClientRect();
            const settings = document.querySelector('.avatar-tool-workspace-settings').getBoundingClientRect();
            return {
                stageBottom: stage.bottom,
                settingsTop: settings.top,
                scrollWidth: document.documentElement.scrollWidth,
                viewportWidth: window.innerWidth,
            };
        }"""
    )
    assert layout["settingsTop"] >= layout["stageBottom"] - 2
    assert layout["scrollWidth"] <= layout["viewportWidth"] + 1


@pytest.mark.frontend
def test_standalone_editor_narrow_long_title_preserves_window_controls(page: Page) -> None:
    """Long localized titles at 320px width must ellipsize in a block child without clipping window controls."""
    _mount_editor_page(page, mode="edit", theme="light", viewport=(320, 720))
    metrics = page.evaluate(
        """() => {
            const titleText = document.querySelector('.avatar-tool-editor-header .avatar-tool-editor-title-text');
            const controls = document.querySelector('.avatar-tool-editor-header .neko-window-controls');
            const summary = document.querySelector('.avatar-tool-privacy-summary');
            titleText.textContent = 'Редактор пользовательских интерактивных предметов';
            const textCs = getComputedStyle(titleText);
            const controlsRect = controls.getBoundingClientRect();
            return {
                display: textCs.display,
                textOverflow: textCs.textOverflow,
                overflow: textCs.overflow,
                whiteSpace: textCs.whiteSpace,
                isTruncated: titleText.scrollWidth > titleText.clientWidth,
                controlsRight: Math.round(controlsRect.right),
                viewportWidth: window.innerWidth,
                summaryTabIndex: summary ? summary.tabIndex : -1,
            };
        }"""
    )
    assert metrics["display"] == "block", metrics
    assert metrics["textOverflow"] == "ellipsis", metrics
    assert metrics["overflow"] == "hidden", metrics
    assert metrics["whiteSpace"] == "nowrap", metrics
    assert metrics["isTruncated"] is True, metrics
    assert metrics["controlsRight"] <= metrics["viewportWidth"] + 1, metrics
    assert metrics["summaryTabIndex"] == 0, metrics


@pytest.mark.frontend
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_in_chat_avatar_tool_manager_follows_stellar_tokens(page: Page, theme: str) -> None:
    """In-chat AvatarToolItemManager dialog obeys Qingchuang/Xinghui typography, colors, and button roles."""
    _mount_chat_manager_harness(page, theme=theme)
    info = page.evaluate(
        """() => {
            const dlg = document.querySelector('.avatar-tool-manager-dialog');
            return {
                hasDialog: Boolean(dlg),
                primaryCount: dlg ? dlg.querySelectorAll('.nk-btn--primary').length : 0,
                ghostCount: dlg ? dlg.querySelectorAll('.nk-btn--ghost').length : 0,
                tonalCount: dlg ? dlg.querySelectorAll('.nk-btn--tonal').length : 0,
            };
        }"""
    )
    assert info["hasDialog"] is True
    assert info["primaryCount"] == 1
    assert info["ghostCount"] >= 1
    assert info["tonalCount"] >= 1
    audit = _audit_typography_and_theme(
        page,
        theme=theme,
        title_selector=None,
        root_selector=".avatar-tool-manager-dialog",
    )
    assert audit["fontIssues"] == []
    assert audit["colorIssues"] == []


@pytest.mark.frontend
def test_capture_stellar_avatar_tools_screenshots(page: Page) -> None:
    """Verify full-window states and optionally export acceptance screenshots when SHOT_DIR is configured."""
    # 1. Qingchuang day — edit mode populated with tool images and interaction graph
    _mount_editor_page(page, mode="edit", theme="light", viewport=(1280, 820))
    _maybe_save_shot(page, "avatar_tool_editor_day.png")

    # 2. Xinghui night — edit mode populated
    _mount_editor_page(page, mode="edit", theme="dark", viewport=(1280, 820))
    _maybe_save_shot(page, "avatar_tool_editor_night.png")

    # 3. Interaction inspector subview — day theme with node selected and Curve edges active
    _mount_editor_page(page, mode="edit", theme="light", viewport=(1280, 820))
    page.locator(".avatar-tool-edge-style button").nth(1).click()
    page.locator(".avatar-tool-interaction-node:not(.is-initial)").first.click()
    page.wait_for_selector(".avatar-tool-interaction-inspector", timeout=5000)
    page.wait_for_timeout(520)
    _maybe_save_shot(page, "avatar_tool_editor_interaction_inspector.png")

    # 4. Create mode in Black-Gold dark palette with Presets menu open
    _mount_editor_page(page, mode="create", theme="dark", palette="blackgold", viewport=(1280, 820))
    page.locator(".avatar-tool-preset-trigger").click()
    page.wait_for_selector(".avatar-tool-preset-menu", timeout=5000)
    page.wait_for_timeout(320)
    _maybe_save_shot(page, "avatar_tool_editor_create_blackgold.png")

    # 5. In-chat AvatarToolItemManager modal in Xinghui night
    _mount_chat_manager_harness(page, theme="dark", viewport=(1280, 820))
    page.evaluate("() => window.nekoTheme && window.nekoTheme.palettes && window.nekoTheme.palettes.set('xinghui')")
    page.locator(".avatar-tool-manager-header h2").click()
    page.wait_for_timeout(320)
    _maybe_save_shot(page, "avatar_tool_manager_night.png")
