"""Stellar Window (Qingchuang & Xinghui) contract tests for desktop mini-windows.

Covers the three upgraded standalone surfaces plus the web-embedded subtitle host:
  - /subtitle (templates/subtitle.html + static/css/subtitle.css + static/subtitle/*)
  - /static/subtitle-settings.html (static Electron subtitle settings window)
  - /toast (templates/toast.html + static/css/neko-notices.css + static/css/toast_window.css, including is_avatar_drag_hint)
  - web-embedded subtitle host compatibility (index.html markup with dark-mode.css loaded)
"""

from __future__ import annotations

import json
import mimetypes
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

import jinja2
import pytest
from playwright.sync_api import Page

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = jinja2.Environment(
    loader=jinja2.FileSystemLoader(str(ROOT / "templates")),
    autoescape=jinja2.select_autoescape(["html"]),
)

THEMES = [
    ("light", None),
    ("dark", None),
    ("dark", "blackgold"),
]

WEB_EMBEDDED_SUBTITLE_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8">
  <title>Embedded Subtitle Host</title>
  <link rel="stylesheet" href="/static/css/subtitle.css">
  <link rel="stylesheet" href="/static/css/dark-mode.css">
  <link rel="stylesheet" href="/static/css/neko-ui.css">
  <script src="/static/theme-manager.js"></script>
  <script src="/static/neko-ui.js"></script>
  <script src="/static/subtitle/subtitle-shared.js"></script>
</head>
<body class="subtitle-web-host">
  <div id="subtitle-display">
    <div id="subtitle-scroll">
      <span id="subtitle-text"></span>
    </div>
    <div id="subtitle-panel-controls" aria-hidden="true">
      <button id="subtitle-lock-btn" class="subtitle-panel-control-btn" type="button" aria-pressed="false">L</button>
      <button id="subtitle-settings-btn" class="subtitle-panel-control-btn" type="button" aria-expanded="false">S</button>
      <button id="subtitle-close-btn" class="subtitle-panel-control-btn" type="button">X</button>
    </div>
    <div id="subtitle-settings-panel" class="hidden">
      <div class="subtitle-settings-row">
        <label class="subtitle-settings-label" data-subtitle-label="fontSize" for="subtitle-font-size-select"><span class="subtitle-settings-label-text">字体</span></label>
        <select id="subtitle-font-size-select">
          <option value="16">小号</option>
          <option value="26" selected>默认</option>
          <option value="34">较大</option>
        </select>
      </div>
      <div class="subtitle-settings-row">
        <label class="subtitle-settings-label" data-subtitle-label="opacity" for="subtitle-opacity-slider"><span class="subtitle-settings-label-text">不透明度</span></label>
        <input id="subtitle-opacity-slider" type="range" min="0" max="100" step="5" value="80">
        <span id="subtitle-opacity-value">80%</span>
      </div>
      <div class="subtitle-settings-row">
        <label class="subtitle-settings-label" data-subtitle-label="colorScheme" for="subtitle-color-scheme-select"><span class="subtitle-settings-label-text">配色</span></label>
        <select id="subtitle-color-scheme-select">
          <option value="default" selected>默认</option>
          <option value="blue">蓝色</option>
        </select>
      </div>
      <div class="subtitle-settings-row">
        <label class="subtitle-settings-label" data-subtitle-label="danmakuMode" for="subtitle-danmaku-mode-btn"><span class="subtitle-settings-label-text">弹幕模式</span></label>
        <label class="subtitle-settings-switch subtitle-danmaku-switch">
          <input id="subtitle-danmaku-mode-btn" type="checkbox">
          <span class="subtitle-settings-track"></span>
        </label>
      </div>
    </div>
  </div>
</body>
</html>
"""


def _serve_static(route, path: str) -> bool:
    if not path.startswith("/static/"):
        return False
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
        return True
    route.fulfill(status=404, body=b"")
    return True


def _apply_theme(page: Page, theme: str, palette: str | None) -> None:
    if palette:
        page.evaluate(
            "(id) => window.nekoTheme && window.nekoTheme.palettes && window.nekoTheme.palettes.set(id)",
            palette,
        )
    elif theme == "dark":
        page.evaluate(
            """() => {
                document.documentElement.removeAttribute('data-nk-palette');
                document.documentElement.setAttribute('data-theme', 'dark');
            }"""
        )
    else:
        page.evaluate(
            """() => {
                document.documentElement.removeAttribute('data-nk-palette');
                document.documentElement.removeAttribute('data-theme');
            }"""
        )
    page.wait_for_timeout(120)


def _audit_surface(
    page: Page,
    *,
    theme: str,
    root_selectors: list[str],
    skip_size_selectors: list[str] | None = None,
    day_gold_exempt: list[str] | None = None,
) -> dict:
    return page.evaluate(
        """([isDark, rootSels, skipSizeSels, extraExempt]) => {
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
            const exemptWords = ['warn', 'danger', 'badge', 'star', 'nk-btn--primary::after'].concat(extraExempt || []);
            const isDayGoldExempt = (key) => exemptWords.some((word) => key.includes(word));

            const fontIssues = [];
            const colorIssues = [];
            const backdropIssues = [];
            let maxWeight = 0;
            const seen = new Set();

            for (const sel of rootSels) {
                for (const rootEl of document.querySelectorAll(sel)) {
                    for (const node of [rootEl, ...Array.from(rootEl.querySelectorAll('*'))]) {
                        if (seen.has(node)) continue;
                        seen.add(node);
                        if (['SCRIPT', 'STYLE', 'LINK', 'IMG', 'CANVAS', 'OPTION'].includes(node.tagName)) continue;
                        const rect = node.getBoundingClientRect();
                        if (rect.width < 1 || rect.height < 1) continue;
                        const cs = getComputedStyle(node);
                        if (cs.display === 'none' || cs.visibility === 'hidden' || Number(cs.opacity) === 0) continue;

                        if (cs.backdropFilter && cs.backdropFilter !== 'none') {
                            backdropIssues.push(`${node.tagName.toLowerCase()}#${node.id || ''}.${String(node.className || '').trim()}: ${cs.backdropFilter}`);
                        }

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
                            const skipSize = (skipSizeSels || []).some((s) => node.matches(s));
                            const issues = [];
                            if (!allowedFonts.includes(family)) issues.push(`font=${family}`);
                            if (!skipSize && !allowedSizes.includes(size)) issues.push(`size=${size}px`);
                            if (weight > 500) issues.push(`weight=${weight}`);
                            if (issues.length) {
                                fontIssues.push(`${node.tagName.toLowerCase()}#${node.id || ''}.${String(node.className || '').trim()}: ${issues.join(', ')} (${ownText.slice(0, 12)})`);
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
                                    if (!isDark && isDayGoldExempt(key)) continue;
                                    colorIssues.push(`${key} ${prop}=${c.raw}`);
                                }
                            };
                            check('bg', pcs.backgroundColor);
                            check('bgImg', pcs.backgroundImage);
                            check('shadow', pcs.boxShadow);
                            for (const side of ['Top', 'Right', 'Bottom', 'Left']) {
                                if (parseFloat(pcs['border' + side + 'Width']) > 0 && pcs['border' + side + 'Style'] !== 'none') {
                                    check('border', pcs['border' + side + 'Color']);
                                }
                            }
                            if (ownText && !pseudo) check('color', pcs.color);
                        }
                    }
                }
            }

            return {
                htmlBg: getComputedStyle(document.documentElement).backgroundColor,
                bodyBg: getComputedStyle(document.body).backgroundColor,
                maxWeight,
                fontIssues,
                colorIssues,
                backdropIssues,
            };
        }""",
        [theme == "dark", root_selectors, skip_size_selectors or [], day_gold_exempt or []],
    )


def _mount_subtitle_window(page: Page, *, theme: str = "light", palette: str | None = None) -> None:
    html = TEMPLATES.get_template("subtitle.html").render(static_asset_version="stellar-test")

    def route_handler(route):
        url = urlparse(route.request.url)
        if url.path == "/subtitle":
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
            return
        if _serve_static(route, url.path):
            return
        route.fulfill(status=200, content_type="application/json; charset=utf-8", body="{}")

    page.set_viewport_size({"width": 720, "height": 420})
    page.add_init_script(
        f"""
        localStorage.setItem('neko-dark-mode', {json.dumps('true' if theme == 'dark' else 'false')});
        localStorage.setItem('i18nextLng', 'zh-CN');
        window.__subtitleCalls = [];
        window.nekoSubtitle = {{
            isElectron: true,
            setMouseThrough(ignore) {{ window.__subtitleCalls.push(['setMouseThrough', ignore]); }},
            getCursorPoint() {{ return Promise.resolve({{ x: 0, y: 0 }}); }},
            getBounds() {{ return Promise.resolve({{ x: 100, y: 100, width: 655, height: 109 }}); }},
            setBounds(bounds) {{ window.__subtitleCalls.push(['setBounds', bounds]); }},
            resize(size) {{ window.__subtitleCalls.push(['resize', size]); }},
            close() {{ window.__subtitleCalls.push(['close']); }},
            changeSettings(patch) {{ window.__subtitleCalls.push(['changeSettings', patch]); }},
        }};
        """
    )
    page.route("**/*", route_handler)
    page.goto("http://neko.test/subtitle", wait_until="domcontentloaded")
    page.wait_for_function("() => Boolean(window.nekoSubtitleShared)", timeout=10000)
    page.wait_for_selector("#subtitle-display", timeout=10000)
    _apply_theme(page, theme, palette)


def _mount_subtitle_settings_window(
    page: Page, *, theme: str = "light", palette: str | None = None
) -> None:
    def route_handler(route):
        url = urlparse(route.request.url)
        if _serve_static(route, url.path):
            return
        route.fulfill(status=200, content_type="application/json; charset=utf-8", body="{}")

    page.set_viewport_size({"width": 360, "height": 300})
    page.add_init_script(
        f"""
        localStorage.setItem('neko-dark-mode', {json.dumps('true' if theme == 'dark' else 'false')});
        localStorage.setItem('i18nextLng', 'zh-CN');
        window.__settingsChanges = [];
        window.__settingsHandlers = {{}};
        window.nekoSubtitle = {{
            isElectron: true,
            changeSettings(patch) {{ window.__settingsChanges.push(patch); }},
            onSyncState(cb) {{ window.__settingsHandlers.sync = cb; }},
            onSettingsChange(cb) {{ window.__settingsHandlers.settings = cb; }},
            onThemeChange(cb) {{ window.__settingsHandlers.theme = cb; }},
        }};
        """
    )
    page.route("**/*", route_handler)
    page.goto("http://neko.test/static/subtitle-settings.html", wait_until="domcontentloaded")
    page.wait_for_selector("#subtitle-settings-panel", timeout=10000)
    _apply_theme(page, theme, palette)


def _mount_toast_window(
    page: Page,
    *,
    theme: str = "light",
    palette: str | None = None,
    query: str = "",
) -> None:
    query_params = {"nekoToastHost": "avatar-drag-hint"} if "avatar-drag-hint" in query else {}
    html = TEMPLATES.get_template("toast.html").render(
        static_asset_version="stellar-test",
        request=SimpleNamespace(query_params=query_params),
    )

    def route_handler(route):
        url = urlparse(route.request.url)
        if url.path == "/toast":
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
            return
        if _serve_static(route, url.path):
            return
        route.fulfill(status=200, content_type="application/json; charset=utf-8", body="{}")

    page.set_viewport_size({"width": 960, "height": 640})
    page.add_init_script(
        f"""
        localStorage.setItem('neko-dark-mode', {json.dumps('true' if theme == 'dark' else 'false')});
        localStorage.setItem('i18nextLng', 'zh-CN');
        window.__toastCalls = [];
        window.__toastCallbacks = {{}};
        window.nekoToastAPI = {{
            supportsStatusPointerTracking: false,
            setMouseThrough(ignore) {{ window.__toastCalls.push(['setMouseThrough', ignore]); }},
            copyText(val) {{ window.__toastCalls.push(['copyText', val]); return true; }},
            onShowStatusToast(cb) {{ window.__toastCallbacks.status = cb; }},
            onShowVoicePreparing(cb) {{ window.__toastCallbacks.voicePreparing = cb; }},
            onHideVoicePreparing(cb) {{ window.__toastCallbacks.voiceHide = cb; }},
            onShowReadyToSpeak(cb) {{ window.__toastCallbacks.voiceReady = cb; }},
            onShowProminentNotice(cb) {{ window.__toastCallbacks.prominent = cb; }},
        }};
        """
    )
    page.route("**/*", route_handler)
    page.goto(f"http://neko.test/toast{query}", wait_until="domcontentloaded")
    page.wait_for_function("() => document.readyState !== 'loading'", timeout=10000)
    if "avatar-drag-hint" not in query:
        page.wait_for_function("() => Boolean(window.__toastCallbacks.status)", timeout=10000)
        _apply_theme(page, theme, palette)


# =====================================================================
# 1. /subtitle 独立字幕窗合同
# =====================================================================


@pytest.mark.parametrize(("theme", "palette"), THEMES)
def test_subtitle_window_stellar_contract_across_three_themes(page: Page, theme: str, palette: str | None):
    _mount_subtitle_window(page, theme=theme, palette=palette)

    page.evaluate(
        """() => {
            window.dispatchEvent(new CustomEvent('neko-ws-transcript', {
                detail: {
                    translated: true,
                    transcript: '今天的风很温柔，窗外的云也亮亮的。',
                },
            }));
            const display = document.getElementById('subtitle-display');
            display.dataset.subtitlePanelState = 'settings';
            const panel = document.getElementById('subtitle-settings-panel');
            panel.classList.remove('hidden');
        }"""
    )
    page.wait_for_timeout(120)

    audit = _audit_surface(
        page,
        theme=theme,
        root_selectors=["#subtitle-display", "#subtitle-settings-panel"],
        skip_size_selectors=["#subtitle-text"],
    )
    assert audit["htmlBg"] == "rgba(0, 0, 0, 0)"
    assert audit["bodyBg"] == "rgba(0, 0, 0, 0)"
    assert audit["backdropIssues"] == []
    assert audit["maxWeight"] <= 500
    assert audit["fontIssues"] == []
    assert audit["colorIssues"] == []

    voice_info = page.evaluate(
        """() => {
            const textEl = document.getElementById('subtitle-text');
            const root = getComputedStyle(document.documentElement);
            return {
                hasVoiceClass: textEl.classList.contains('nk-voice'),
                fontFamily: getComputedStyle(textEl).fontFamily,
                voiceRound: root.getPropertyValue('--nk-font-voice-round').trim(),
                voiceHand: root.getPropertyValue('--nk-font-voice-hand').trim(),
            };
        }"""
    )
    assert voice_info["hasVoiceClass"] is True
    first_hand = voice_info["voiceHand"].split(",")[0].strip().strip("\"'")
    first_round = voice_info["voiceRound"].split(",")[0].strip().strip("\"'")
    assert first_hand in voice_info["fontFamily"] or first_round in voice_info["fontFamily"]


def test_subtitle_window_nts_override_and_core_interactions(page: Page):
    _mount_subtitle_window(page, theme="light")

    page.evaluate(
        """() => {
            window.dispatchEvent(new CustomEvent('neko-ws-transcript', {
                detail: { translated: true, transcript: '主题包覆盖测试' },
            }));
            document.documentElement.style.setProperty('--nts-ai-bubble-bg', 'rgb(120, 40, 160)');
            document.documentElement.style.setProperty('--nts-ai-bubble-border', 'rgb(200, 100, 220)');
            document.documentElement.style.setProperty('--nts-ai-bubble-text', 'rgb(250, 240, 255)');
        }"""
    )
    page.wait_for_timeout(80)

    overridden = page.evaluate(
        """() => {
            const display = document.getElementById('subtitle-display');
            const textEl = document.getElementById('subtitle-text');
            const cs = getComputedStyle(display);
            return {
                bgColor: cs.backgroundColor,
                bgImage: cs.backgroundImage,
                border: cs.borderTopColor,
                color: getComputedStyle(textEl).color,
            };
        }"""
    )
    # color-mix(in srgb, rgb(200, 100, 220) ...) serializes as color(srgb 0.784314 0.392157 0.862745 / ...)
    assert ("200" in overridden["border"] and "220" in overridden["border"]) or (
        "0.784" in overridden["border"] and "0.862" in overridden["border"]
    )
    assert overridden["color"] == "rgb(250, 240, 255)"
    # Single-layer opacity: background-color stays transparent while background-image carries the themed gradient.
    assert overridden["bgColor"] == "rgba(0, 0, 0, 0)", overridden
    assert ("120" in overridden["bgImage"] and "160" in overridden["bgImage"]) or (
        "0.470" in overridden["bgImage"] and "0.627" in overridden["bgImage"]
    ), overridden

    # Hidden class must outrank :root body #subtitle-display (1,1,1) so visible:false hides the panel.
    hidden_display = page.evaluate(
        """() => {
            const display = document.getElementById('subtitle-display');
            display.classList.add('hidden');
            const d = getComputedStyle(display).display;
            display.classList.remove('hidden');
            return d;
        }"""
    )
    assert hidden_display == "none"

    # Lock toggle & settings button interactions
    page.evaluate("() => { document.getElementById('subtitle-display').dataset.subtitlePanelState = 'controls'; }")
    page.click("#subtitle-lock-btn")
    assert page.locator("#subtitle-lock-btn").get_attribute("aria-pressed") == "true"

    # Settings control interactions inside the shared inline panel
    page.click("#subtitle-settings-btn")
    page.select_option("#subtitle-font-size-select", "34")
    page.select_option("#subtitle-color-scheme-select", "violet")
    page.evaluate(
        """() => {
            const slider = document.getElementById('subtitle-opacity-slider');
            slider.value = '60';
            slider.dispatchEvent(new Event('input', { bubbles: true }));
            const sw = document.getElementById('subtitle-danmaku-mode-btn');
            sw.click();
        }"""
    )
    state = page.evaluate(
        """() => ({
            opacityText: document.getElementById('subtitle-opacity-value').textContent,
            sliderFill: document.getElementById('subtitle-opacity-slider').style.getPropertyValue('--p'),
            schemeAttr: document.getElementById('subtitle-display').dataset.subtitleColorScheme,
            wrapScheme: document.querySelector('.subtitle-select-wrap--color')?.dataset.subtitleColorScheme,
            danmakuChecked: document.getElementById('subtitle-danmaku-mode-btn').checked,
            hasNkSwitch: document.getElementById('subtitle-danmaku-mode-btn').classList.contains('nk-switch'),
        })"""
    )
    assert state["opacityText"] == "60%"
    assert state["sliderFill"] == "60%"
    assert state["schemeAttr"] == "violet"
    assert state["wrapScheme"] == "violet"
    assert state["danmakuChecked"] is True
    assert state["hasNkSwitch"] is True


def test_web_embedded_subtitle_beats_legacy_dark_mode_css(page: Page):
    def route_handler(route):
        url = urlparse(route.request.url)
        if url.path == "/embedded-subtitle":
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=WEB_EMBEDDED_SUBTITLE_HTML)
            return
        if _serve_static(route, url.path):
            return
        route.fulfill(status=200, content_type="application/json; charset=utf-8", body="{}")

    page.set_viewport_size({"width": 800, "height": 500})
    page.add_init_script("localStorage.setItem('neko-dark-mode', 'true');")
    page.route("**/*", route_handler)
    page.goto("http://neko.test/embedded-subtitle", wait_until="domcontentloaded")
    page.wait_for_function("() => Boolean(window.nekoSubtitleShared)", timeout=10000)

    result = page.evaluate(
        """() => {
            window.nekoSubtitleShared.initSubtitleUI({ host: 'web' });
            document.getElementById('subtitle-text').textContent = '网页内嵌字幕夜间模式验证';
            const panel = document.getElementById('subtitle-settings-panel');
            panel.classList.remove('hidden');
            const display = document.getElementById('subtitle-display');
            const textEl = document.getElementById('subtitle-text');
            return {
                displayBg: getComputedStyle(display).backgroundColor,
                displayBgImage: getComputedStyle(display).backgroundImage,
                textColor: getComputedStyle(textEl).color,
                hasVoice: textEl.classList.contains('nk-voice'),
                panelHasSkyGlass: panel.classList.contains('nk-glass--sky'),
                selectWraps: document.querySelectorAll('.subtitle-select-wrap').length,
                switchClass: document.getElementById('subtitle-danmaku-mode-btn').classList.contains('nk-switch'),
            };
        }"""
    )
    # Must NOT fall back to legacy dark-mode.css #181a1d (rgb(24, 26, 29)) or #f2f4f8
    assert result["displayBg"] == "rgba(0, 0, 0, 0)"
    assert "linear-gradient" in result["displayBgImage"]
    assert result["textColor"] == "rgb(238, 234, 250)"  # Xinghui --nk-ink
    assert result["hasVoice"] is True
    assert result["panelHasSkyGlass"] is True
    assert result["selectWraps"] == 2
    assert result["switchClass"] is True


# =====================================================================
# 2. /static/subtitle-settings.html 字幕设置独立窗合同
# =====================================================================


def test_subtitle_settings_static_html_has_no_jinja_expressions():
    source = (ROOT / "static" / "subtitle-settings.html").read_text(encoding="utf-8")
    assert "{{" not in source
    assert "{%" not in source


@pytest.mark.parametrize(("theme", "palette"), THEMES)
def test_subtitle_settings_window_stellar_contract_across_three_themes(
    page: Page, theme: str, palette: str | None
):
    _mount_subtitle_settings_window(page, theme=theme, palette=palette)

    audit = _audit_surface(
        page,
        theme=theme,
        root_selectors=["#subtitle-settings-panel"],
    )
    assert audit["htmlBg"] == "rgba(0, 0, 0, 0)"
    assert audit["bodyBg"] == "rgba(0, 0, 0, 0)"
    assert audit["backdropIssues"] == []
    assert audit["maxWeight"] <= 500
    assert audit["fontIssues"] == []
    assert audit["colorIssues"] == []


def test_subtitle_settings_window_ipc_and_controls_contract(page: Page):
    _mount_subtitle_settings_window(page, theme="light")

    ids = page.evaluate(
        """() => [
            'subtitle-settings-panel',
            'subtitle-font-size-select',
            'subtitle-opacity-slider',
            'subtitle-opacity-value',
            'subtitle-color-scheme-select',
            'subtitle-danmaku-mode-btn',
        ].every((id) => Boolean(document.getElementById(id)))"""
    )
    assert ids is True

    # Incoming sync via neko-subtitle-state-sync updates controls
    page.evaluate(
        """() => {
            window.dispatchEvent(new CustomEvent('neko-subtitle-state-sync', {
                detail: {
                    fontSize: 34,
                    opacity: 55,
                    colorScheme: 'indigo',
                    danmakuMode: true,
                },
            }));
        }"""
    )
    synced = page.evaluate(
        """() => ({
            fontSize: document.getElementById('subtitle-font-size-select').value,
            opacity: document.getElementById('subtitle-opacity-slider').value,
            opacityText: document.getElementById('subtitle-opacity-value').textContent,
            sliderFill: document.getElementById('subtitle-opacity-slider').style.getPropertyValue('--p'),
            scheme: document.getElementById('subtitle-color-scheme-select').value,
            danmaku: document.getElementById('subtitle-danmaku-mode-btn').checked,
        })"""
    )
    assert synced == {
        "fontSize": "34",
        "opacity": "55",
        "opacityText": "55%",
        "sliderFill": "55%",
        "scheme": "indigo",
        "danmaku": True,
    }

    # Outgoing user edits invoke window.nekoSubtitle.changeSettings({ type, value })
    page.select_option("#subtitle-font-size-select", "16")
    page.select_option("#subtitle-color-scheme-select", "green")
    page.evaluate(
        """() => {
            const slider = document.getElementById('subtitle-opacity-slider');
            slider.value = '75';
            slider.dispatchEvent(new Event('input', { bubbles: true }));
            document.getElementById('subtitle-danmaku-mode-btn').click();
        }"""
    )
    changes = page.evaluate("() => window.__settingsChanges")
    assert {"type": "fontSize", "value": 16} in changes
    assert {"type": "colorScheme", "value": "green"} in changes
    assert {"type": "opacity", "value": 75} in changes
    assert {"type": "danmakuMode", "value": False} in changes

    # Settings panel .hidden must override body.subtitle-settings-window-host display:flex,
    # and header must remain non-draggable display chrome.
    panel_behavior = page.evaluate(
        """() => {
            const panel = document.getElementById('subtitle-settings-panel');
            const header = panel.querySelector('.subtitle-settings-header');
            const appRegion = getComputedStyle(header).getPropertyValue('-webkit-app-region').trim();
            panel.classList.add('hidden');
            const hiddenDisplay = getComputedStyle(panel).display;
            panel.classList.remove('hidden');
            const shownDisplay = getComputedStyle(panel).display;
            return { appRegion, hiddenDisplay, shownDisplay };
        }"""
    )
    assert panel_behavior["appRegion"] != "drag", panel_behavior
    assert panel_behavior["hiddenDisplay"] == "none", panel_behavior
    assert panel_behavior["shownDisplay"] == "flex", panel_behavior


@pytest.mark.parametrize(
    "locale",
    ["zh-CN", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"],
)
def test_subtitle_settings_window_eight_locales_no_truncation(page: Page, locale: str):
    locale_data = json.loads((ROOT / "static" / "locales" / f"{locale}.json").read_text(encoding="utf-8"))
    subtitle_strings = locale_data.get("subtitle", {})

    def route_handler(route):
        url = urlparse(route.request.url)
        if _serve_static(route, url.path):
            return
        route.fulfill(status=200, content_type="application/json; charset=utf-8", body="{}")

    page.set_viewport_size({"width": 340, "height": 300})
    page.add_init_script(
        f"""
        localStorage.setItem('neko-dark-mode', 'false');
        localStorage.setItem('i18nextLng', {json.dumps(locale)});
        const __subDict = {json.dumps(subtitle_strings, ensure_ascii=False)};
        window.t = (key) => {{
            if (!key.startsWith('subtitle.')) return key;
            return key.slice('subtitle.'.length).split('.').reduce(
                (acc, part) => (acc && typeof acc === 'object' ? acc[part] : undefined),
                __subDict
            ) || key;
        }};
        window.nekoSubtitle = {{
            isElectron: true,
            changeSettings() {{}},
        }};
        """
    )
    page.route("**/*", route_handler)
    page.goto("http://neko.test/static/subtitle-settings.html", wait_until="domcontentloaded")
    page.wait_for_selector("#subtitle-settings-panel", timeout=10000)
    page.evaluate(
        "(loc) => window.dispatchEvent(new CustomEvent('neko-subtitle-state-sync', { detail: { locale: loc, opacity: 80, fontSize: 26, colorScheme: 'default', danmakuMode: true } }))",
        locale,
    )
    page.wait_for_timeout(100)

    layout = page.evaluate(
        """() => {
            const panel = document.getElementById('subtitle-settings-panel');
            const list = panel.querySelector('.subtitle-settings-list');
            const header = panel.querySelector('.subtitle-settings-header');
            const title = panel.querySelector('.subtitle-settings-title');
            const hRect = header.getBoundingClientRect();
            const tRect = title.getBoundingClientRect();
            const rowIssues = [];
            for (const row of panel.querySelectorAll('.subtitle-settings-row')) {
                const rRect = row.getBoundingClientRect();
                const label = row.querySelector('.subtitle-settings-label');
                const ctl = row.children[1];
                if (!label || !ctl) continue;
                const lRect = label.getBoundingClientRect();
                const cRect = ctl.getBoundingClientRect();
                if (lRect.right > cRect.left + 1) {
                    rowIssues.push(`overlap:${label.textContent.trim()}(${Math.round(lRect.right)}>${Math.round(cRect.left)})`);
                }
                if (cRect.right > rRect.right + 1.5) {
                    rowIssues.push(`overflow:${label.textContent.trim()}(${Math.round(cRect.right)}>${Math.round(rRect.right)})`);
                }
                if (lRect.left < rRect.left - 1.5) {
                    rowIssues.push(`leftClip:${label.textContent.trim()}`);
                }
            }
            return {
                panelOverflowX: panel.scrollWidth - panel.clientWidth,
                listOverflowX: list.scrollWidth - list.clientWidth,
                titleFits: tRect.right <= hRect.right + 1 && title.textContent.trim().length > 0,
                rowIssues,
            };
        }"""
    )
    assert layout["panelOverflowX"] <= 1, f"{locale}: panel overflow {layout}"
    assert layout["listOverflowX"] <= 1, f"{locale}: list overflow {layout}"
    assert layout["titleFits"] is True, f"{locale}: title clipped {layout}"
    assert layout["rowIssues"] == [], f"{locale}: row issues {layout['rowIssues']}"


# =====================================================================
# 3. /toast 独立 Toast / 强提醒窗口合同
# =====================================================================


@pytest.mark.parametrize(("theme", "palette"), THEMES)
def test_toast_window_stellar_contract_across_three_themes(
    page: Page, theme: str, palette: str | None
):
    _mount_toast_window(page, theme=theme, palette=palette)

    # Dark-mode non-opacity check before show: dark glass must not sit at opacity:0 fading over light desktop
    if theme == "dark":
        pre_show = page.evaluate(
            """() => {
                const cs = getComputedStyle(document.getElementById('status-toast'));
                return { opacity: cs.opacity, clipPath: cs.clipPath };
            }"""
        )
        assert pre_show["opacity"] == "1"
        assert "inset" in pre_show["clipPath"]

    page.evaluate(
        """() => {
            window.__toastCallbacks.status({ message: '记忆归档已完成，点击可复制通知内容。', duration: 15000 });
            window.__toastCallbacks.voicePreparing({ message: '正在连接语音通道…' });
            window.__toastCallbacks.voiceReady({ message: '可以开始说话了！' });
            window.__toastCallbacks.prominent({
                title: '连接提醒',
                message: '已切换至**星辉夜间主题**，所有桌面小窗现已同步更新。\\n- 点击通知正文可一键复制\\n- 强提醒弹窗支持排队确认',
            });
        }"""
    )
    page.wait_for_timeout(180)

    audit = _audit_surface(
        page,
        theme=theme,
        root_selectors=[
            "#status-toast",
            "#voice-preparing-toast",
            "#voice-ready-toast",
            "#prominent-notice-overlay",
        ],
    )
    assert audit["htmlBg"] == "rgba(0, 0, 0, 0)"
    assert audit["bodyBg"] == "rgba(0, 0, 0, 0)"
    assert audit["backdropIssues"] == []
    assert audit["maxWeight"] <= 500
    assert audit["fontIssues"] == []
    assert audit["colorIssues"] == []

    # Verify primary button uses .nk-btn.nk-btn--primary, initial focus lands on dialog (not primary button),
    # the registry exclamation glyph in its own ring follows theme tokens cleanly without bitmap exclamation.png,
    # and pointer-events invariants hold
    toast_meta = page.evaluate(
        """() => {
            const btn = document.querySelector('#prominent-notice-overlay button');
            const dialog = document.querySelector('.prominent-notice-dialog');
            const header = document.querySelector('.prominent-notice-header');
            const title = document.querySelector('.prominent-notice-title');
            // The ring is the mark's own border and fill; the registry glyph (exclaim) is stem + dot.
            const ring = document.querySelector('#prominent-notice-overlay .prominent-notice-symbol');
            const svg = ring ? ring.querySelector(':scope > svg[data-nk-icon="exclaim"]') : null;
            const [stem, dot] = svg ? svg.querySelectorAll('path') : [];
            const hRect = header ? header.getBoundingClientRect() : null;
            const tRect = title ? title.getBoundingClientRect() : null;
            const sRect = ring ? ring.getBoundingClientRect() : null;
            const gRect = svg ? svg.getBoundingClientRect() : null;
            const spinner = document.querySelector('#voice-preparing-toast > .neko-notice-mark > svg[data-nk-icon="spinner"]');
            const check = document.querySelector('#voice-ready-toast > .neko-notice-mark > svg[data-nk-icon="check"]');
            const unclipped = Boolean(
                hRect && sRect
                && sRect.width >= 22 && sRect.width <= 26
                && sRect.height >= 22 && sRect.height <= 26
                && sRect.left >= hRect.left - 0.5
                && sRect.right <= hRect.right + 0.5
                && sRect.top >= hRect.top - 0.5
                && sRect.bottom <= hRect.bottom + 0.5
            );
            const verticallyAligned = Boolean(
                tRect && sRect
                && Math.abs((sRect.top + sRect.height / 2) - (tRect.top + tRect.height / 2)) <= 2.5
            );
            return {
                htmlPE: getComputedStyle(document.documentElement).pointerEvents,
                bodyPE: getComputedStyle(document.body).pointerEvents,
                overlayPE: getComputedStyle(document.getElementById('prominent-notice-overlay')).pointerEvents,
                btnIsPrimary: Boolean(btn && btn.classList.contains('nk-btn') && btn.classList.contains('nk-btn--primary')),
                dialogRole: dialog?.getAttribute('role'),
                initialFocusOnDialog: document.activeElement === dialog,
                hasLegacyBitmap: Boolean(document.querySelector('#prominent-notice-overlay img[src*="exclamation"]')),
                hasSvgSymbol: Boolean(svg && ring && stem && dot),
                glyphCentered: Boolean(
                    gRect
                    && Math.abs((gRect.left + gRect.right) - (sRect.left + sRect.right)) <= 1
                    && Math.abs((gRect.top + gRect.bottom) - (sRect.top + sRect.bottom)) <= 1
                ),
                voiceIconsDrawn: Boolean(spinner?.childElementCount && check?.childElementCount),
                symbolUnclipped: unclipped,
                symbolAligned: verticallyAligned,
                stemStroke: stem ? getComputedStyle(stem).stroke : null,
                dotStroke: dot ? getComputedStyle(dot).stroke : null,
                ringStyle: ring ? getComputedStyle(ring).borderTopStyle : null,
                ringWidth: ring ? parseFloat(getComputedStyle(ring).borderTopWidth) : 0,
            };
        }"""
    )
    expected_symbol_ink = {
        ("light", None): "rgb(33, 95, 151)",
        ("dark", None): "rgb(255, 216, 138)",
        ("dark", "blackgold"): "rgb(245, 212, 136)",
    }[(theme, palette)]
    assert toast_meta["htmlPE"] == "none"
    assert toast_meta["bodyPE"] == "none"
    assert toast_meta["overlayPE"] == "auto"
    assert toast_meta["btnIsPrimary"] is True
    assert toast_meta["dialogRole"] == "dialog"
    assert toast_meta["initialFocusOnDialog"] is True
    assert toast_meta["hasLegacyBitmap"] is False
    assert toast_meta["hasSvgSymbol"] is True
    assert toast_meta["glyphCentered"] is True
    assert toast_meta["voiceIconsDrawn"] is True
    assert toast_meta["symbolUnclipped"] is True
    assert toast_meta["symbolAligned"] is True
    assert toast_meta["stemStroke"] == expected_symbol_ink
    assert toast_meta["dotStroke"] == expected_symbol_ink
    assert toast_meta["ringStyle"] == "solid" and toast_meta["ringWidth"] >= 1


@pytest.mark.parametrize("width", [540, 1024])
def test_niri_status_toast_owns_layout_only_in_the_native_host(page: Page, width: int):
    _mount_toast_window(page, theme="light")
    page.set_viewport_size({"width": width, "height": 400})
    before, native, restored = page.evaluate(
        """() => {
            const root = document.documentElement;
            const toast = document.querySelector('#status-toast');
            root.style.setProperty('--neko-niri-pet-crop-offset-y', '37');
            function read() {
                const s = getComputedStyle(toast);
                return [s.top, s.right, s.minWidth, s.maxWidth, s.boxSizing,
                        s.getPropertyValue('--neko-niri-status-layout').trim(),
                        toast.style.cssText];
            }
            const before = read();
            root.classList.add('neko-niri-status-toast-window-host');
            const native = read();
            root.classList.remove('neko-niri-status-toast-window-host');
            return [before, native, read()];
        }"""
    )
    assert native[:6] == ["20px", "20px", "280px", "500px", "border-box", "1"]
    assert native[6] == before[6]
    assert before[:2] == (["47px", "10px"] if width <= 600 else ["57px", "20px"])
    assert before[5] == ""
    assert restored == before


def test_toast_window_css_uses_design_motion_tokens_without_entry_scaling():
    css = (ROOT / "static" / "css" / "neko-notices.css").read_text(encoding="utf-8")
    assert "scale(0.98)" not in css
    assert "scale(0.96)" not in css
    assert "var(--nk-rise-shift" in css
    assert "450ms" not in css
    assert "300ms" not in css
    assert "200ms" not in css


def test_toast_window_nts_override_and_interactions(page: Page):
    _mount_toast_window(page, theme="light")

    page.evaluate(
        """() => {
            document.documentElement.style.setProperty('--nts-modal-bg', 'rgb(30, 50, 90)');
            document.documentElement.style.setProperty('--nts-modal-text', 'rgb(240, 248, 255)');
            document.documentElement.style.setProperty('--nts-modal-radius', '18px');
            document.documentElement.style.setProperty('--nts-overlay-bg', 'rgba(10, 20, 40, 0.5)');
            document.documentElement.style.setProperty('--nts-accent', 'rgb(180, 70, 210)');
            window.__toastCallbacks.status({ message: '测试复制与关闭', duration: 15000 });
            window.__toastCallbacks.prominent({ title: '第一条', message: '第一条提醒正文' });
            window.__toastCallbacks.prominent({ title: '第二条', message: '第二条提醒正文' });
            window.__toastCallbacks.prominent({ title: '第三条', message: '第三条提醒正文' });
        }"""
    )
    page.wait_for_timeout(120)

    styled = page.evaluate(
        """() => {
            const toast = document.getElementById('status-toast');
            const overlay = document.getElementById('prominent-notice-overlay');
            const dialog = document.querySelector('.prominent-notice-dialog');
            const stem = document.querySelector('.prominent-notice-symbol > svg[data-nk-icon="exclaim"] path');
            return {
                toastBg: getComputedStyle(toast).backgroundColor,
                toastColor: getComputedStyle(toast).color,
                toastRadius: getComputedStyle(toast).borderTopLeftRadius,
                overlayBg: getComputedStyle(overlay).backgroundColor,
                dialogBg: getComputedStyle(dialog).backgroundColor,
                dialogRadius: getComputedStyle(dialog).borderTopLeftRadius,
                symbolStroke: stem ? getComputedStyle(stem).stroke : null,
            };
        }"""
    )
    assert styled["toastBg"] == "rgb(30, 50, 90)"
    assert styled["toastColor"] == "rgb(240, 248, 255)"
    assert styled["toastRadius"] == "18px"
    assert styled["overlayBg"] == "rgba(10, 20, 40, 0.5)"
    assert styled["dialogBg"] == "rgb(30, 50, 90)"
    assert styled["dialogRadius"] == "18px"
    assert styled["symbolStroke"] == "rgb(180, 70, 210)"

    # Dismiss 1st -> 2nd shows "下一个" because 3rd is queued
    # The leaving overlay keeps taking clicks until the script removes it and hands over to the next notice.
    # Read it inside the click itself: the overlay only lives for another 200 ms.
    page.evaluate(
        """() => document.addEventListener('click', () => {
            const overlay = document.querySelector('#prominent-notice-overlay.is-leaving');
            window.__leaving = overlay
                && [getComputedStyle(overlay).pointerEvents, overlay.contains(document.elementFromPoint(5, 5))];
        }, { once: true })"""
    )
    page.click("#prominent-notice-overlay button")
    assert page.evaluate("() => window.__leaving") == ["auto", True]
    page.wait_for_timeout(260)
    assert page.locator(".prominent-notice-title").text_content() == "第二条"
    assert page.locator("#prominent-notice-overlay button").text_content().strip() == "下一个"

    # Dismiss 2nd via Space on focused dialog -> 3rd shows "确认"
    page.keyboard.press("Space")
    page.wait_for_timeout(260)
    assert page.locator(".prominent-notice-title").text_content() == "第三条"
    assert page.locator("#prominent-notice-overlay button").text_content().strip() == "确认"

    # Dismiss 3rd via Enter on focused dialog -> overlay removed
    page.keyboard.press("Enter")
    page.wait_for_timeout(260)
    assert page.locator("#prominent-notice-overlay").count() == 0

    # Multiline status toast must preserve explicit \n line breaks (white-space: pre-wrap)
    multiline_check = page.evaluate(
        """() => {
            const el = document.getElementById('status-toast-text');
            window.__toastCallbacks.status({ message: '单行测试', duration: 15000 });
            const singleH = el.getBoundingClientRect().height;
            window.__toastCallbacks.status({ message: '第一行错误\\n第二行解决建议', duration: 15000 });
            const multiH = el.getBoundingClientRect().height;
            const ws = getComputedStyle(el).whiteSpace;
            window.__toastCallbacks.status({ message: '测试复制与关闭', duration: 15000 });
            return { ws, singleH, multiH };
        }"""
    )
    assert multiline_check["ws"] == "pre-wrap", multiline_check
    assert multiline_check["multiH"] >= multiline_check["singleH"] * 1.6, multiline_check

    # Click status toast text to copy, then click close button
    page.click("#status-toast-text")
    page.wait_for_timeout(60)
    copied_calls = page.evaluate("() => window.__toastCalls.filter((c) => c[0] === 'copyText')")
    assert copied_calls == [["copyText", "测试复制与关闭"]]

    page.click("#status-toast-close")
    page.wait_for_timeout(60)
    assert page.locator("#status-toast.hide").count() == 1


def test_toast_window_avatar_drag_hint_branch_stays_transparent(page: Page):
    _mount_toast_window(page, theme="light", query="?nekoToastHost=avatar-drag-hint")

    branch = page.evaluate(
        """() => ({
            hasStatusToast: Boolean(document.getElementById('status-toast')),
            hasNekoUiCss: Boolean(document.querySelector('link[href*="neko-ui.css"]')),
            hasToastWindowCss: Boolean(document.querySelector('link[href*="toast_window.css"]')),
            hasDragHintScript: Boolean(document.querySelector('script[src*="avatar-multiscreen-drag-hint.js"]')),
            htmlBg: getComputedStyle(document.documentElement).backgroundColor,
            bodyBg: getComputedStyle(document.body).backgroundColor,
            bodyPE: getComputedStyle(document.body).pointerEvents,
        })"""
    )
    assert branch == {
        "hasStatusToast": False,
        "hasNekoUiCss": True,
        "hasToastWindowCss": False,
        "hasDragHintScript": True,
        "htmlBg": "rgba(0, 0, 0, 0)",
        "bodyBg": "rgba(0, 0, 0, 0)",
        "bodyPE": "none",
    }
