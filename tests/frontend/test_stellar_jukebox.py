"""Stellar Window (Qingchuang & Xinghui) contract tests for the Jukebox UI suite.

Covers all three upgraded Jukebox surfaces:
  - /jukebox (templates/jukebox.html + static/css/jukebox_window.css)
  - /jukebox/manager (templates/jukebox_manager.html + static/css/jukebox_manager.css)
  - In-page music player UI (static/css/music_ui.css + static/jukebox/music_ui.js)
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

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = jinja2.Environment(
    loader=jinja2.FileSystemLoader([str(ROOT / "templates"), str(ROOT)]),
    autoescape=jinja2.select_autoescape(["html"]),
)

SAMPLE_SONGS_PAYLOAD = {
    "success": True,
    "songs": [
        {
            "id": "song-1",
            "name": "晴窗星雨",
            "artist": "N.E.K.O",
            "filename": "sunny_rain.mp3",
            "visible": True,
            "defaultAction": "act-1",
            "actions": [
                {"id": "act-1", "name": "星光华尔兹", "format": "vmd", "visible": True},
                {"id": "act-2", "name": "轻盈小跳", "format": "vrma", "visible": True},
            ],
        },
        {
            "id": "song-2",
            "name": "夜空回声",
            "artist": "星野",
            "filename": "night_echo.mp3",
            "visible": True,
            "defaultAction": "act-2",
            "actions": [
                {"id": "act-2", "name": "轻盈小跳", "format": "vrma", "visible": True},
            ],
        },
        {
            "id": "song-3",
            "name": "星屑圆舞曲",
            "artist": "小葵",
            "filename": "stardust_waltz.mp3",
            "visible": True,
            "defaultAction": None,
            "actions": [],
        },
    ],
}

SAMPLE_MANAGER_DATA = {
    "success": True,
    "songs": {
        "song-1": {
            "name": "晴窗星雨",
            "artist": "N.E.K.O",
            "filename": "sunny_rain.mp3",
            "visible": True,
            "defaultAction": "act-1",
        },
        "song-2": {
            "name": "夜空回声",
            "artist": "星野",
            "filename": "night_echo.mp3",
            "visible": True,
            "defaultAction": "act-2",
        },
        "song-3": {
            "name": "星屑圆舞曲",
            "artist": "小葵",
            "filename": "stardust_waltz.mp3",
            "visible": True,
            "defaultAction": None,
        },
    },
    "actions": {
        "act-1": {
            "name": "星光华尔兹",
            "filename": "starlight_waltz.vmd",
            "format": "vmd",
            "visible": True,
        },
        "act-2": {
            "name": "轻盈小跳",
            "filename": "light_hop.vrma",
            "format": "vrma",
            "visible": True,
        },
        "act-3": {
            "name": "夜樱流步",
            "filename": "sakura_step.bvh",
            "format": "bvh",
            "visible": True,
        },
    },
    "bindings": {
        "song-1": {
            "act-1": {"offset": 0},
            "act-2": {"offset": 12},
        },
        "song-2": {
            "act-2": {"offset": 0},
        },
    },
}

IN_PAGE_MUSIC_HARNESS_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>In-page Music UI Stellar Harness</title>
  <link rel="stylesheet" href="/static/css/neko-ui.css">
  <link rel="stylesheet" href="/static/libs/APlayer.min.css">
  <link rel="stylesheet" href="/static/css/music_ui.css">
  <script src="/static/theme-manager.js"></script>
  <script src="/static/neko-ui.js" defer></script>
  <style>
    html, body {
      margin: 0;
      padding: 0;
      width: 100%;
      height: 100%;
      background: var(--nk-bg);
      color: var(--nk-ink);
      font-family: var(--nk-font);
      display: flex;
      align-items: center;
      justify-content: center;
      box-sizing: border-box;
    }
    .harness-stage {
      width: min(440px, calc(100vw - 32px));
      display: flex;
      flex-direction: column;
      gap: 16px;
    }
    #music-player-mount.compact-music-player-mount {
      --compact-surface-width: 420px;
    }
  </style>
</head>
<body class="nk">
  <div class="harness-stage">
    <div id="music-player-mount" class="compact-music-player-mount" data-music-player-mount="compact-surface"></div>
  </div>
  <script>
    window.t = function (key, opts) {
      if (opts && typeof opts === 'object' && typeof opts.defaultValue === 'string') return opts.defaultValue;
      if (typeof opts === 'string') return opts;
      return key;
    };
    class MockAPlayer {
      constructor(config) {
        this._listeners = {};
        const url = (config.audio && config.audio[0] && config.audio[0].url) || '';
        this.audio = new EventTarget();
        Object.assign(this.audio, {
          src: url,
          currentSrc: url,
          paused: true,
          ended: false,
          currentTime: 64,
          duration: 215,
          volume: typeof config.volume === 'number' ? config.volume : 0.45,
          readyState: 4,
          error: null,
        });
        this.audio.play = () => {
          this.audio.ended = false;
          this.audio.paused = false;
          this.emit('play');
          this.emit('playing');
          this.emit('timeupdate');
          return Promise.resolve();
        };
        this.audio.pause = () => {
          if (!this.audio.paused) {
            this.audio.paused = true;
            this.emit('pause');
          }
        };
        this.list = {
          audios: (config.audio || []).slice(),
          clear: function () { this.audios = []; },
          add: function (items) {
            if (Array.isArray(items)) this.audios.push.apply(this.audios, items);
            else if (items) this.audios.push(items);
          },
          switch: function () {},
        };
        window.__MOCK_APLAYER__ = this;
      }
      on(ev, fn) {
        (this._listeners[ev] = this._listeners[ev] || []).push(fn);
      }
      emit(ev) {
        (this._listeners[ev] || []).forEach((fn) => fn());
      }
      play() { return this.audio.play(); }
      pause() { this.audio.pause(); }
      toggle() {
        if (this.audio.paused) this.play();
        else this.pause();
      }
      seek(sec) {
        this.audio.currentTime = sec;
        this.emit('timeupdate');
      }
      volume(val) {
        if (typeof val === 'number') {
          this.audio.volume = val;
          return this.audio.volume;
        }
        return this.audio.volume;
      }
      destroy() {
        this.audio.paused = true;
      }
    }
    window.APlayer = MockAPlayer;
    window.initializeAPlayer = async function (config) {
      return new MockAPlayer(config);
    };
  </script>
  <script src="/static/jukebox/music_ui.js"></script>
</body>
</html>
"""


def _render_template(template_name: str, *, with_theme_package: bool = False) -> str:
    template = TEMPLATES.get_template(template_name)
    ctx: dict[str, object] = {"static_asset_version": "stellar-test"}
    if with_theme_package:
        ctx["theme_packages_available"] = lambda _req: True
        ctx["request"] = object()
    return template.render(**ctx)


def _install_common_routes(page: Page, *, html_routes: dict[str, str]) -> None:
    def route_handler(route):
        url = route.request.url
        parsed = urlparse(url)
        path = parsed.path

        if parsed.netloc != "neko.test":
            route.abort()
            return

        if path in html_routes:
            route.fulfill(
                status=200,
                content_type="text/html; charset=utf-8",
                body=html_routes[path],
            )
            return

        if path.startswith("/static/"):
            rel = path.lstrip("/")
            file_path = ROOT / rel
            if file_path.is_file():
                mime, _ = mimetypes.guess_type(str(file_path))
                route.fulfill(
                    status=200,
                    content_type=mime or "application/octet-stream",
                    body=file_path.read_bytes(),
                )
                return
            route.fulfill(status=404, body="not found")
            return

        if path == "/api/theme-packages/active.css":
            route.fulfill(
                status=200,
                content_type="text/css; charset=utf-8",
                body="/* test theme package */\n",
            )
            return

        if path in ("/api/jukebox/config", "/api/jukebox/manager/data"):
            payload = SAMPLE_MANAGER_DATA
        elif path == "/api/jukebox/config/summary":
            payload = {"success": True, "revision": 1}
        elif path == "/api/jukebox/songs":
            payload = SAMPLE_SONGS_PAYLOAD
        elif path == "/api/music/domains":
            payload = {"success": True, "domains": ["music.163.com"]}
        elif path == "/api/jukebox/state":
            payload = {
                "success": True,
                "is_playing": False,
                "current_song": None,
                "current_action": None,
                "volume": 0.72,
                "play_mode": "single",
            }
        elif path == "/api/config/page_config":
            payload = {"lanlan_name": "小葵", "language": "zh-CN"}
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

    page.route("**/*", route_handler)


def _apply_theme(page: Page, *, theme: str, palette: str | None = None) -> None:
    if palette:
        page.evaluate(
            "(id) => window.nekoTheme && window.nekoTheme.palettes && window.nekoTheme.palettes.set(id)",
            palette,
        )
    elif theme == "dark":
        page.evaluate(
            """() => {
                if (window.nekoTheme && window.nekoTheme.palettes) {
                    window.nekoTheme.palettes.set('xinghui');
                } else {
                    document.documentElement.setAttribute('data-theme', 'dark');
                    document.documentElement.removeAttribute('data-nk-palette');
                }
            }"""
        )
    else:
        page.evaluate(
            """() => {
                if (window.nekoTheme && window.nekoTheme.palettes) {
                    window.nekoTheme.palettes.set('qingchuang');
                } else {
                    document.documentElement.removeAttribute('data-theme');
                    document.documentElement.removeAttribute('data-nk-palette');
                }
            }"""
        )
    page.wait_for_timeout(120)


def _mount_jukebox(
    page: Page,
    *,
    theme: str = "light",
    palette: str | None = None,
    viewport: tuple[int, int] = (560, 560),
) -> None:
    page.set_viewport_size({"width": viewport[0], "height": viewport[1]})
    page.add_init_script(
        f"""
        localStorage.setItem('neko-dark-mode', {json.dumps('true' if theme == 'dark' else 'false')});
        localStorage.setItem('i18nextLng', 'zh-CN');
        """
    )
    _install_common_routes(page, html_routes={"/jukebox": _render_template("jukebox.html")})
    page.goto("http://neko.test/jukebox", wait_until="domcontentloaded")
    page.wait_for_selector(".jukebox-container #jukebox-song-list tr[data-song-id]", timeout=10000)
    page.wait_for_selector(".jukebox-notice-disclosure", timeout=10000)
    # The cover stickers load on their own, after the player may already be up.
    page.wait_for_selector(".jukebox-sleeve > .nk-sticker", state="attached", timeout=10000)
    _apply_theme(page, theme=theme, palette=palette)


def _mount_jukebox_manager(
    page: Page,
    *,
    theme: str = "light",
    palette: str | None = None,
    viewport: tuple[int, int] = (1080, 760),
) -> None:
    page.set_viewport_size({"width": viewport[0], "height": viewport[1]})
    page.add_init_script(
        f"""
        localStorage.setItem('neko-dark-mode', {json.dumps('true' if theme == 'dark' else 'false')});
        localStorage.setItem('i18nextLng', 'zh-CN');
        """
    )
    _install_common_routes(page, html_routes={"/jukebox/manager": _render_template("jukebox_manager.html")})
    page.goto("http://neko.test/jukebox/manager", wait_until="domcontentloaded")
    page.wait_for_selector(".jukebox-sam-panel .sam-item", timeout=10000)
    page.wait_for_selector(".jukebox-sam-panel .sam-header.nk-page-header", timeout=10000)
    _apply_theme(page, theme=theme, palette=palette)


def _mount_in_page_music_ui(
    page: Page,
    *,
    theme: str = "light",
    palette: str | None = None,
    viewport: tuple[int, int] = (520, 260),
) -> None:
    page.set_viewport_size({"width": viewport[0], "height": viewport[1]})
    page.add_init_script(
        f"""
        localStorage.setItem('neko-dark-mode', {json.dumps('true' if theme == 'dark' else 'false')});
        localStorage.setItem('i18nextLng', 'zh-CN');
        """
    )
    _install_common_routes(page, html_routes={"/music-harness": IN_PAGE_MUSIC_HARNESS_HTML})
    page.goto("http://neko.test/music-harness", wait_until="domcontentloaded")
    page.wait_for_function("() => typeof window.sendMusicMessageDetailed === 'function'", timeout=10000)
    # Prime the one-time document audio-unlock gesture before starting playback.
    page.locator("body").click(position={"x": 4, "y": 4})
    _apply_theme(page, theme=theme, palette=palette)
    page.evaluate(
        """async () => {
            await window.sendMusicMessageDetailed({
                name: '晴窗星雨',
                artist: 'N.E.K.O',
                url: 'https://music.163.com/song/media/outer/url?id=10001.mp3',
            }, true);
        }"""
    )
    page.wait_for_selector("#music-player-bar.music-player-bar", timeout=10000)
    page.wait_for_function(
        "() => window.__MOCK_APLAYER__ && !window.__MOCK_APLAYER__.audio.paused && document.getElementById('music-player-bar').classList.contains('is-playing')",
        timeout=5000,
    )
    page.wait_for_timeout(120)


def _audit_typography_and_theme(page: Page, *, theme: str, root_selector: str = "body") -> dict:
    return page.evaluate(
        """([isDark, rootSel]) => {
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
            ].some((word) => key.includes(word));

            const scopeRoot = document.querySelector(rootSel) || document.body;
            const fontIssues = [];
            const colorIssues = [];
            let maxWeight = 0;

            for (const node of [scopeRoot, ...Array.from(scopeRoot.querySelectorAll('*'))]) {
                if (
                    node.tagName === 'SCRIPT'
                    || node.tagName === 'STYLE'
                    || node.tagName === 'LINK'
                    || node.tagName === 'IMG'
                    || node.tagName === 'CANVAS'
                ) continue;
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
                        if (pcs.stroke && pcs.stroke !== 'none') check('stroke', pcs.stroke);
                        if (pcs.fill && pcs.fill !== 'none') check('fill', pcs.fill);
                    }
                    if (ownText || (pseudo && pcs.content && pcs.content !== '""')) {
                        check('color', pcs.color);
                    }
                }
            }

            return {
                fontIssues,
                colorIssues,
                maxWeight,
                tokens: {
                    litA: root.getPropertyValue('--nk-lit-a').trim(),
                    skyA: root.getPropertyValue('--nk-sky-a').trim(),
                    primary: root.getPropertyValue('--nk-primary').trim(),
                },
            };
        }""",
        [theme == "dark", root_selector],
    )


def _is_transparent_color(value: str) -> bool:
    text = (value or "").strip().lower()
    if text == "transparent":
        return True
    match = re.match(r"rgba\(\s*\d+\s*,\s*\d+\s*,\s*\d+\s*,\s*([0-9.]+)\s*\)", text)
    return bool(match and float(match.group(1)) == 0.0)


def test_jukebox_css_and_templates_follow_stellar_source_contracts():
    """Verify CSS files avoid dark-mode selector overrides and templates drop dark-mode.css."""
    for rel_css in (
        "static/css/jukebox_window.css",
        "static/css/jukebox_manager.css",
        "static/css/music_ui.css",
    ):
        css_text = (ROOT / rel_css).read_text(encoding="utf-8")
        css_no_comments = re.sub(r"/\*[\s\S]*?\*/", "", css_text)
        assert '[data-theme="dark"]' not in css_no_comments, f"{rel_css} must not override [data-theme='dark']"
        assert '[data-theme="light"]' not in css_no_comments, f"{rel_css} must not override [data-theme='light']"

    for rel_tpl in ("templates/jukebox.html", "templates/jukebox_manager.html"):
        tpl_text = (ROOT / rel_tpl).read_text(encoding="utf-8")
        assert "dark-mode.css" not in tpl_text, f"{rel_tpl} must not load legacy dark-mode.css"
        assert "/static/css/neko-ui.css" in tpl_text
        assert "/static/theme-manager.js" in tpl_text
        assert "/static/neko-ui.js" in tpl_text


def test_jukebox_song_names_can_be_swiped_on_touch():
    """Touch has no hover: a cut-off name is swiped, and drops the ellipsis (its hidden tail is never painted) meanwhile."""
    shell = (ROOT / "static/jukebox/jukebox/shell.js").read_text(encoding="utf-8")
    touch = re.search(r"@media \(hover: none\) \{\s*\.jukebox-table tr:not\(:has\(:focus-visible\)\) \.song-text \{([^}]*)\}", shell)
    assert touch, "the song list lost its touch rule"
    assert "overflow-x: auto" in touch.group(1)
    assert "text-overflow: clip" in touch.group(1)
    assert "animation-timeline: scroll(self inline)" in touch.group(1)
    assert "@keyframes jukebox-song-swipe-reveal" in shell


@pytest.mark.frontend
@pytest.mark.parametrize(
    ("theme", "palette"),
    [
        ("light", None),
        ("dark", None),
        ("dark", "blackgold"),
    ],
)
def test_jukebox_window_stellar_tokens_and_themes(page: Page, theme: str, palette: str | None):
    """Verify /jukebox passes typography, theme color, capsule-free winbtn, and disclosure checks."""
    _mount_jukebox(page, theme=theme, palette=palette)

    # Activate a track visually so Now Playing strip, active row, and transport controls are audited too.
    page.evaluate(
        """() => {
            const firstRow = document.querySelector('#jukebox-song-list tr[data-song-id]');
            if (firstRow) {
                const playBtn = firstRow.querySelector('.play-btn');
                if (playBtn) playBtn.classList.add('playing');
            }
            const controlsRow = document.querySelector('.jukebox-controls-row');
            if (controlsRow) controlsRow.classList.add('is-playing');
            const progress = document.getElementById('jukebox-progress-slider');
            if (progress) {
                progress.value = '42';
                progress.style.setProperty('--jb-progress', '42%');
            }
            const cur = document.getElementById('jukebox-time-current');
            const dur = document.getElementById('jukebox-time-total');
            if (cur) cur.textContent = '01:28';
            if (dur) dur.textContent = '03:35';
            const title = document.getElementById('jukebox-now-title');
            const artist = document.getElementById('jukebox-now-artist');
            if (title) title.textContent = '晴窗星雨';
            if (artist) artist.textContent = 'N.E.K.O';
            // Mount a visible APlayer preview fixture inside container to verify legacy color overrides.
            const ap = document.createElement('div');
            ap.className = 'aplayer aplayer-audit-fixture';
            ap.innerHTML =
                '<div class="aplayer-info">'
                + '<div class="aplayer-music"><span class="aplayer-title">晴窗星雨</span><span class="aplayer-author"> - N.E.K.O</span></div>'
                + '<div class="aplayer-controller"><div class="aplayer-bar-wrap"><div class="aplayer-bar">'
                + '<div class="aplayer-loaded" style="width:70%"></div>'
                + '<div class="aplayer-played" style="width:42%;background:#b7daff"><span class="aplayer-thumb" style="background:#b7daff"></span></div>'
                + '</div></div></div></div>';
            document.querySelector('.jukebox-container').appendChild(ap);
        }"""
    )
    page.wait_for_timeout(80)

    audit = _audit_typography_and_theme(page, theme=theme, root_selector=".jukebox-container")
    assert audit["fontIssues"] == [], f"/jukebox typography issues ({theme}/{palette}): {audit['fontIssues']}"
    assert audit["colorIssues"] == [], f"/jukebox off-theme color issues ({theme}/{palette}): {audit['colorIssues']}"
    assert audit["maxWeight"] <= 500

    chrome = page.evaluate(
        """() => {
            const winbtns = Array.from(document.querySelectorAll('.jukebox-minimize, .jukebox-close')).map((el) => {
                const cs = getComputedStyle(el);
                const r = el.getBoundingClientRect();
                return {
                    w: Math.round(r.width),
                    h: Math.round(r.height),
                    bg: cs.backgroundColor,
                    border: parseFloat(cs.borderTopWidth),
                    shadow: cs.boxShadow,
                };
            });
            const details = document.querySelector('.jukebox-notice-disclosure');
            const apPlayedBg = getComputedStyle(document.querySelector('.aplayer-audit-fixture .aplayer-played')).backgroundImage;
            const sortBtnInSequenceCol = Boolean(document.querySelector('.jukebox-sequence-th .jukebox-sort-lock-btn'));
            const toolbarSortBtn = document.querySelector('.jukebox-list-toolbar .jukebox-sort-lock-btn');
            const sortRect = toolbarSortBtn ? toolbarSortBtn.getBoundingClientRect() : null;
            return {
                hasBodyClass: document.body.classList.contains('nk-jukebox-window'),
                hasDarkModeLink: Boolean(document.querySelector('link[href*="dark-mode.css"]')),
                noticeOpen: details ? details.open : null,
                winbtns,
                apPlayedBg,
                sortBtnInSequenceCol,
                toolbarSortText: toolbarSortBtn ? toolbarSortBtn.textContent.trim() : null,
                toolbarSortHasSvg: Boolean(toolbarSortBtn && toolbarSortBtn.querySelector('svg')),
                toolbarSortAriaLabel: toolbarSortBtn ? (toolbarSortBtn.getAttribute('aria-label') || '').trim() : '',
                toolbarSortTooltip: toolbarSortBtn ? (toolbarSortBtn.getAttribute('data-tooltip') || '').trim() : '',
                toolbarSortNativeTitle: toolbarSortBtn ? toolbarSortBtn.getAttribute('title') : null,
                toolbarSortWidth: sortRect ? Math.round(sortRect.width) : 0,
                toolbarSortHeight: sortRect ? Math.round(sortRect.height) : 0,
            };
        }"""
    )
    assert chrome["hasBodyClass"] is True
    assert chrome["hasDarkModeLink"] is False
    assert chrome["noticeOpen"] is False
    assert chrome["sortBtnInSequenceCol"] is False
    assert chrome["toolbarSortText"] == ""
    assert chrome["toolbarSortHasSvg"] is True
    assert chrome["toolbarSortAriaLabel"] != ""
    assert chrome["toolbarSortTooltip"] != ""
    assert chrome["toolbarSortNativeTitle"] is None
    assert chrome["toolbarSortWidth"] <= 26 and chrome["toolbarSortHeight"] <= 26
    assert len(chrome["winbtns"]) == 2
    for btn in chrome["winbtns"]:
        assert btn["w"] == 30 and btn["h"] == 30
        assert _is_transparent_color(btn["bg"]), f"expected transparent winbtn bg, got {btn['bg']}"
        assert btn["border"] == 0
        assert btn["shadow"] == "none"
    assert "linear-gradient" in chrome["apPlayedBg"]


@pytest.mark.frontend
def test_jukebox_window_interactions_and_blackgold_shift(page: Page):
    """Verify /jukebox disclosure toggle, playback mode cycle, and Blackgold palette shift."""
    _mount_jukebox(page, theme="dark")
    xinghui_tokens = _audit_typography_and_theme(page, theme="dark", root_selector=".jukebox-container")["tokens"]

    _apply_theme(page, theme="dark", palette="blackgold")
    blackgold_tokens = _audit_typography_and_theme(page, theme="dark", root_selector=".jukebox-container")["tokens"]
    assert blackgold_tokens["skyA"] != xinghui_tokens["skyA"]
    assert blackgold_tokens["litA"] != xinghui_tokens["litA"]

    # Toggle notice disclosure open and closed.
    assert page.locator(".jukebox-notice-disclosure").evaluate("el => el.open") is False
    page.locator(".jukebox-notice-summary").click()
    assert page.locator(".jukebox-notice-disclosure").evaluate("el => el.open") is True
    page.locator(".jukebox-notice-summary").click()
    assert page.locator(".jukebox-notice-disclosure").evaluate("el => el.open") is False

    # Cycle playback mode button.
    initial_mode = page.evaluate("() => window.Jukebox.State.playbackMode")
    page.locator(".jukebox-mode-btn").first.click()
    next_mode = page.evaluate("() => window.Jukebox.State.playbackMode")
    assert next_mode != initial_mode

    # Toggle playlist drag-reorder mode via the icon-only sort-lock toolbar button.
    sort_btn = page.locator(".jukebox-list-toolbar .jukebox-sort-lock-btn")
    first_row = page.locator("#jukebox-song-list tr[data-song-id]").first
    assert sort_btn.get_attribute("aria-pressed") == "false"
    assert first_row.evaluate("row => row.draggable") is False
    assert sort_btn.inner_text().strip() == ""
    locked_aria = (sort_btn.get_attribute("aria-label") or "").strip()
    locked_tooltip = (sort_btn.get_attribute("data-tooltip") or "").strip()
    locked_svg = sort_btn.inner_html()
    assert locked_aria != "" and locked_tooltip != ""
    assert sort_btn.get_attribute("title") is None
    # Locked state shows the shared icon-registry padlock (same icon as the in-page jukebox).
    assert 'data-nk-icon="lock"' in locked_svg and "<path" in locked_svg

    sort_btn.click()
    page.wait_for_timeout(60)
    assert sort_btn.get_attribute("aria-pressed") == "true"
    assert first_row.evaluate("row => row.draggable") is True
    assert sort_btn.inner_text().strip() == ""
    unlocked_aria = (sort_btn.get_attribute("aria-label") or "").strip()
    unlocked_tooltip = (sort_btn.get_attribute("data-tooltip") or "").strip()
    unlocked_svg = sort_btn.inner_html()
    assert unlocked_aria != locked_aria and unlocked_tooltip != locked_tooltip
    assert sort_btn.get_attribute("title") is None
    assert unlocked_svg != locked_svg
    assert 'data-nk-icon="unlock"' in unlocked_svg and "<path" in unlocked_svg

    handle_style = page.evaluate(
        """() => {
            const idxCell = document.querySelector('#jukebox-song-list tr[data-song-id] td.song-index');
            const cs = getComputedStyle(idxCell, '::before');
            return {
                content: cs.content,
                display: cs.display,
                animationName: cs.animationName,
            };
        }"""
    )
    assert handle_style["content"] not in ("none", "normal")
    assert handle_style["display"] == "inline-block"
    assert handle_style["animationName"] == "jukebox-drag-wiggle"

    unlocked_audit = _audit_typography_and_theme(page, theme="dark", root_selector=".jukebox-container")
    assert unlocked_audit["fontIssues"] == []
    assert unlocked_audit["colorIssues"] == []

    sort_btn.click()
    assert sort_btn.get_attribute("aria-pressed") == "false"
    assert first_row.evaluate("row => row.draggable") is False
    relocked_content = page.evaluate(
        "() => getComputedStyle(document.querySelector('#jukebox-song-list tr[data-song-id] td.song-index'), '::before').content"
    )
    assert relocked_content == "none"

    # Progress and volume fill CSS variables track non-drag updates (playback timer, volume sync, mute).
    sync_fills = page.evaluate(
        """() => {
            const progressSlider = document.getElementById('jukebox-progress-slider');
            const volumeTrack = document.querySelector('.jukebox-volume-track');
            const fakePlayer = { audio: { currentTime: 80, duration: 200, volume: 0.3 } };
            const origGetPlayer = window.Jukebox.getPlayer;
            window.Jukebox.getPlayer = () => fakePlayer;
            try {
                window.Jukebox._updateProgressDisplay();
                const progressAfterTick = progressSlider.style.getPropertyValue('--jb-progress').trim();

                window.Jukebox.initVolumeSlider();
                const volAfterInit = volumeTrack.style.getPropertyValue('--jb-volume').trim();

                window.Jukebox.State.isMuted = false;
                window.Jukebox.toggleMute();
                const volAfterMute = volumeTrack.style.getPropertyValue('--jb-volume').trim();

                window.Jukebox.toggleMute();
                const volAfterUnmute = volumeTrack.style.getPropertyValue('--jb-volume').trim();

                return { progressAfterTick, volAfterInit, volAfterMute, volAfterUnmute };
            } finally {
                window.Jukebox.getPlayer = origGetPlayer;
            }
        }"""
    )
    assert sync_fills["progressAfterTick"] == "40.00%"
    assert sync_fills["volAfterInit"] == "30.0%"
    assert sync_fills["volAfterMute"] == "0.0%"
    assert sync_fills["volAfterUnmute"] == "30.0%"

    # Error styling survives unrelated list/sort updates and clears only on playback status transitions.
    error_lifecycle = page.evaluate(
        """() => {
            const statusEl = document.getElementById('jukebox-status-text');
            window.Jukebox.showError('Test error');
            const hasAfterShow = statusEl.classList.contains('is-error');
            window.Jukebox.updateSongSortLockControls();
            const hasAfterUnrelated = statusEl.classList.contains('is-error');
            window.Jukebox.updateStoppedStatus();
            const hasAfterStop = statusEl.classList.contains('is-error');
            return { hasAfterShow, hasAfterUnrelated, hasAfterStop };
        }"""
    )
    assert error_lifecycle == {
        "hasAfterShow": True,
        "hasAfterUnrelated": True,
        "hasAfterStop": False,
    }

    # Folded notice preview updates when language changes dynamically (embedded / non-reload refreshLocale path).
    preview_before = page.locator(".jukebox-notice-preview").inner_text().strip()
    page.evaluate(
        """async () => {
            const prevStandalone = window.__NEKO_JUKEBOX_STANDALONE__;
            window.__NEKO_JUKEBOX_STANDALONE__ = false;
            try {
                if (typeof window.changeLanguage === 'function') {
                    await window.changeLanguage('en');
                }
            } finally {
                window.__NEKO_JUKEBOX_STANDALONE__ = prevStandalone;
            }
        }"""
    )
    page.wait_for_timeout(120)
    preview_after = page.locator(".jukebox-notice-preview").inner_text().strip()
    assert preview_after != "" and preview_after != preview_before
    assert "MMD" in preview_after and "Songs" in page.locator("#jukebox-now-artist").inner_text()


@pytest.mark.frontend
def test_jukebox_and_manager_keep_theme_package_last(page: Page):
    """Verify stylesheet promotion keeps page CSS after injected legacy styles and before #neko-theme-package."""
    _install_common_routes(
        page,
        html_routes={
            "/jukebox": _render_template("jukebox.html", with_theme_package=True),
            "/jukebox/manager": _render_template("jukebox_manager.html", with_theme_package=True),
        },
    )

    page.set_viewport_size({"width": 660, "height": 580})
    page.goto("http://neko.test/jukebox", wait_until="domcontentloaded")
    page.wait_for_selector(".jukebox-container #jukebox-song-list tr[data-song-id]", timeout=10000)
    jb_order = page.evaluate(
        """() => {
            const headChildren = Array.from(document.head.children);
            const injectedIdx = headChildren.indexOf(document.getElementById('jukebox-styles'));
            const pageIdx = headChildren.indexOf(document.getElementById('jukebox-window-css'));
            const themeIdx = headChildren.indexOf(document.getElementById('neko-theme-package'));
            return { injectedIdx, pageIdx, themeIdx };
        }"""
    )
    assert jb_order["injectedIdx"] >= 0
    assert jb_order["injectedIdx"] < jb_order["pageIdx"] < jb_order["themeIdx"], f"Unexpected /jukebox head order: {jb_order}"

    page.set_viewport_size({"width": 860, "height": 720})
    page.goto("http://neko.test/jukebox/manager", wait_until="domcontentloaded")
    page.wait_for_selector(".jukebox-sam-panel .sam-item", timeout=10000)
    mgr_order = page.evaluate(
        """() => {
            const headChildren = Array.from(document.head.children);
            const pageIdx = headChildren.indexOf(document.getElementById('jukebox-manager-css'));
            const themeIdx = headChildren.indexOf(document.getElementById('neko-theme-package'));
            const lastStyleIdx = headChildren.reduce((acc, el, idx) => (el.tagName === 'STYLE' ? idx : acc), -1);
            return { lastStyleIdx, pageIdx, themeIdx };
        }"""
    )
    assert mgr_order["lastStyleIdx"] >= 0
    assert mgr_order["lastStyleIdx"] < mgr_order["pageIdx"] < mgr_order["themeIdx"], f"Unexpected /jukebox/manager head order: {mgr_order}"


@pytest.mark.frontend
@pytest.mark.parametrize(
    ("theme", "palette"),
    [
        ("light", None),
        ("dark", None),
        ("dark", "blackgold"),
    ],
)
def test_jukebox_manager_stellar_tokens_anti_flat_and_tabs(page: Page, theme: str, palette: str | None):
    """Verify /jukebox/manager passes typography, theme colors, anti-flat geometry, and all three tabs."""
    _mount_jukebox_manager(page, theme=theme, palette=palette)

    for tab_name in ("songs", "actions", "bindings"):
        page.locator(f'.sam-tab[data-tab="{tab_name}"]').click()
        page.wait_for_timeout(80)
        aria_states = page.evaluate(
            """() => Array.from(document.querySelectorAll('.sam-tab')).map((tab) => ({
                tab: tab.dataset.tab,
                active: tab.classList.contains('active'),
                selected: tab.getAttribute('aria-selected'),
                tabindex: tab.getAttribute('tabindex'),
            }))"""
        )
        for entry in aria_states:
            expected = "true" if entry["tab"] == tab_name else "false"
            expected_tabindex = "0" if entry["tab"] == tab_name else "-1"
            assert entry["selected"] == expected, f"tab aria-selected mismatch on {tab_name}: {aria_states}"
            assert entry["tabindex"] == expected_tabindex, f"tab tabindex mismatch on {tab_name}: {aria_states}"
        audit = _audit_typography_and_theme(page, theme=theme, root_selector=".jukebox-sam-panel")
        assert audit["fontIssues"] == [], f"/jukebox/manager[{tab_name}] typography ({theme}/{palette}): {audit['fontIssues']}"
        assert audit["colorIssues"] == [], f"/jukebox/manager[{tab_name}] colors ({theme}/{palette}): {audit['colorIssues']}"
        assert audit["maxWeight"] <= 500

    # Verify roving-tabindex keyboard navigation (ArrowRight/ArrowLeft/Home/End) across tabs.
    page.locator('.sam-tab[data-tab="songs"]').focus()
    page.keyboard.press("ArrowRight")
    assert page.evaluate("() => document.activeElement?.dataset?.tab") == "actions"
    assert page.locator('.sam-tab[data-tab="actions"]').get_attribute("aria-selected") == "true"
    assert page.locator('.sam-tab[data-tab="actions"]').get_attribute("tabindex") == "0"
    assert page.locator('.sam-tab[data-tab="songs"]').get_attribute("tabindex") == "-1"
    page.keyboard.press("End")
    assert page.evaluate("() => document.activeElement?.dataset?.tab") == "bindings"
    assert page.locator('.sam-tab[data-tab="bindings"]').get_attribute("aria-selected") == "true"
    page.keyboard.press("ArrowLeft")
    assert page.evaluate("() => document.activeElement?.dataset?.tab") == "actions"
    page.keyboard.press("Home")
    assert page.evaluate("() => document.activeElement?.dataset?.tab") == "songs"
    assert page.locator('.sam-tab[data-tab="songs"]').get_attribute("aria-selected") == "true"

    # Return to songs tab and verify anti-flat stage geometry, single primary CTA, and trailing danger action.
    page.locator('.sam-tab[data-tab="songs"]').click()
    page.wait_for_timeout(60)
    page.locator(".songs-panel .sam-song-select").first.check()
    page.wait_for_timeout(80)

    layout = page.evaluate(
        """() => {
            const panel = document.querySelector('.songs-panel.active');
            const item = document.querySelector('.songs-panel .sam-item');
            const closeBtn = document.querySelector('.sam-close-btn');
            const closeCs = getComputedStyle(closeBtn);
            const closeRect = closeBtn.getBoundingClientRect();
            const exportBtn = document.querySelector('.sam-btn-export-all');
            const dangerBtn = document.querySelector('.sam-btn-song-danger');
            const dangerCs = getComputedStyle(dangerBtn);
            const primaryBtns = Array.from(document.querySelectorAll('.jukebox-sam-panel .nk-btn--primary'));
            const checkedBox = document.querySelector('.songs-panel .sam-song-select:checked');
            const checkedCs = checkedBox ? getComputedStyle(checkedBox) : null;
            const checkedAfter = checkedBox ? getComputedStyle(checkedBox, '::after') : null;
            const selectAllBox = document.getElementById('select-all-songs');
            const selectAllAfter = selectAllBox ? getComputedStyle(selectAllBox, '::after') : null;
            const hint = document.querySelector('.sam-footer .sam-unified-hint');
            const buttonsRow = document.querySelector('.sam-footer .sam-footer-buttons');
            return {
                standaloneClass: document.body.classList.contains('nk-standalone-page'),
                hasDarkModeLink: Boolean(document.querySelector('link[href*="dark-mode.css"]')),
                stageWidth: Math.round(panel.getBoundingClientRect().width),
                itemShadow: getComputedStyle(item).boxShadow,
                closeW: Math.round(closeRect.width),
                closeH: Math.round(closeRect.height),
                closeBg: closeCs.backgroundColor,
                closeBorder: parseFloat(closeCs.borderTopWidth),
                primaryCount: primaryBtns.length,
                dangerVisible: dangerBtn.getBoundingClientRect().width > 0,
                dangerBorder: parseFloat(dangerCs.borderTopWidth),
                dangerLeft: Math.round(dangerBtn.getBoundingClientRect().left),
                exportRight: Math.round(exportBtn.getBoundingClientRect().right),
                checkboxAppearance: checkedCs ? checkedCs.appearance : '',
                checkboxSize: checkedBox ? Math.round(checkedBox.getBoundingClientRect().width) : 0,
                checkboxMask: checkedAfter ? (checkedAfter.maskImage || checkedAfter.webkitMaskImage || '') : '',
                selectAllIndeterminate: Boolean(selectAllBox && selectAllBox.indeterminate),
                selectAllBarMask: selectAllAfter ? (selectAllAfter.maskImage || selectAllAfter.webkitMaskImage || '') : '',
                hintBeforeButtonsInDom: Boolean(
                    hint && buttonsRow && (hint.compareDocumentPosition(buttonsRow) & Node.DOCUMENT_POSITION_FOLLOWING)
                ),
                hintCssOrder: hint ? getComputedStyle(hint).order : '',
            };
        }"""
    )
    assert layout["standaloneClass"] is True
    assert layout["hasDarkModeLink"] is False
    assert layout["stageWidth"] <= 820
    assert layout["closeW"] == 30 and layout["closeH"] == 30
    assert _is_transparent_color(layout["closeBg"]), f"expected transparent close bg, got {layout['closeBg']}"
    assert layout["closeBorder"] == 0
    assert layout["primaryCount"] == 1
    assert layout["dangerVisible"] is True
    assert layout["dangerBorder"] == 0
    assert layout["dangerLeft"] > layout["exportRight"]
    assert layout["checkboxAppearance"] == "none"
    assert layout["checkboxSize"] == 20
    assert "url(" in layout["checkboxMask"]
    assert layout["selectAllIndeterminate"] is True
    assert layout["selectAllBarMask"] == "none"
    assert layout["hintBeforeButtonsInDom"] is True
    assert layout["hintCssOrder"] == "0"

    # Open the destructive confirmation modal and verify it follows Stellar rules too.
    page.locator(".sam-btn-song-danger").click()
    page.wait_for_selector(".sam-danger-modal", state="visible", timeout=5000)
    modal_audit = _audit_typography_and_theme(page, theme=theme, root_selector=".sam-danger-modal")
    assert modal_audit["fontIssues"] == []
    assert modal_audit["colorIssues"] == []
    assert modal_audit["maxWeight"] <= 500
    page.locator(".sam-danger-modal-cancel").click()
    page.wait_for_timeout(60)


@pytest.mark.frontend
@pytest.mark.parametrize(
    ("theme", "palette"),
    [
        ("light", None),
        ("dark", None),
        ("dark", "blackgold"),
    ],
)
def test_in_page_music_ui_stellar_tokens_and_interactions(page: Page, theme: str, palette: str | None):
    """Verify in-page music_ui follows Stellar sky-glass tokens, typography, and interactions."""
    _mount_in_page_music_ui(page, theme=theme, palette=palette)

    # Also expose a visible APlayer block inside the bar to assert legacy APlayer overrides.
    page.evaluate(
        """() => {
            const bar = document.getElementById('music-player-bar');
            const ap = document.createElement('div');
            ap.className = 'aplayer aplayer-inline-audit';
            ap.innerHTML =
                '<div class="aplayer-info">'
                + '<div class="aplayer-music"><span class="aplayer-title">晴窗星雨</span><span class="aplayer-author"> - N.E.K.O</span></div>'
                + '<div class="aplayer-controller"><div class="aplayer-bar-wrap"><div class="aplayer-bar">'
                + '<div class="aplayer-played" style="width:45%;background:#44b7fe"><span class="aplayer-thumb" style="background:#44b7fe"></span></div>'
                + '</div></div></div></div>';
            bar.appendChild(ap);
        }"""
    )

    # Expand volume popover so its surface is audited too.
    page.locator(".music-bar-volume-btn").click()
    page.wait_for_timeout(120)

    audit = _audit_typography_and_theme(page, theme=theme, root_selector="#music-player-bar")
    assert audit["fontIssues"] == [], f"music_ui typography issues ({theme}/{palette}): {audit['fontIssues']}"
    assert audit["colorIssues"] == [], f"music_ui off-theme color issues ({theme}/{palette}): {audit['colorIssues']}"
    assert audit["maxWeight"] <= 500

    details = page.evaluate(
        """() => {
            const bar = document.getElementById('music-player-bar');
            const rootCs = getComputedStyle(document.documentElement);
            const closeBtn = bar.querySelector('.music-bar-close');
            const closeCs = getComputedStyle(closeBtn);
            return {
                hasDynamicPrimary: bar.style.getPropertyValue('--dynamic-primary-color').trim(),
                hasDynamicRandom: bar.style.getPropertyValue('--dynamic-random-color').trim(),
                rootPollutedBg: rootCs.getPropertyValue('--music-bar-bg').trim(),
                rootPollutedAccent: rootCs.getPropertyValue('--player-accent').trim(),
                playHasSvg: Boolean(bar.querySelector('.music-bar-play svg')),
                volHasSvg: Boolean(bar.querySelector('.music-bar-volume-btn svg')),
                closeHasSvg: Boolean(closeBtn.querySelector('svg')),
                closeBg: closeCs.backgroundColor,
                closeBorder: parseFloat(closeCs.borderTopWidth),
                volumeExpanded: bar.querySelector('.music-bar-volume-container').classList.contains('expanded'),
                animationFillMode: getComputedStyle(bar).animationFillMode,
                apPlayedBg: getComputedStyle(bar.querySelector('.aplayer-inline-audit .aplayer-played')).backgroundImage,
            };
        }"""
    )
    assert details["hasDynamicPrimary"] == ""
    assert details["hasDynamicRandom"] == ""
    assert details["rootPollutedBg"] == ""
    assert details["rootPollutedAccent"] == ""
    assert details["playHasSvg"] is True
    assert details["volHasSvg"] is True
    assert details["closeHasSvg"] is True
    assert _is_transparent_color(details["closeBg"]), f"expected transparent close bg, got {details['closeBg']}"
    assert details["closeBorder"] == 0
    assert details["volumeExpanded"] is True
    assert details["animationFillMode"] == "backwards"
    assert "linear-gradient" in details["apPlayedBg"]
    music_ui_src = (ROOT / "static/jukebox/music_ui.js").read_text(encoding="utf-8")
    assert "volumeBtn.textContent = '🔇'" not in music_ui_src

    # Toggle play/pause and verify visual state transitions cleanly.
    page.locator(".music-bar-play").click()
    page.wait_for_timeout(60)
    assert page.locator("#music-player-bar").evaluate("el => el.classList.contains('is-paused')") is True
    page.locator(".music-bar-play").click()
    page.wait_for_timeout(60)
    assert page.locator("#music-player-bar").evaluate("el => el.classList.contains('is-playing')") is True

    # Close removes the player bar.
    page.locator(".music-bar-close").click()
    page.wait_for_function("() => !document.getElementById('music-player-bar')", timeout=5000)


ALL_LOCALES = ("zh-CN", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")


@pytest.mark.frontend
def test_jukebox_and_manager_8_locale_no_overflow(page: Page):
    """Verify /jukebox and /jukebox/manager render cleanly across all 8 locales without horizontal overflow."""
    _install_common_routes(
        page,
        html_routes={
            "/jukebox": _render_template("jukebox.html"),
            "/jukebox/manager": _render_template("jukebox_manager.html"),
        },
    )

    for locale in ALL_LOCALES:
        # 1. /jukebox at minimum standalone window width (560x540)
        page.set_viewport_size({"width": 560, "height": 540})
        page.goto(f"http://neko.test/jukebox?ui_lang={locale}", wait_until="domcontentloaded")
        page.wait_for_function(
            "(lang) => Boolean(window.i18n && window.i18n.isInitialized && window.i18n.language === lang)",
            arg=locale,
            timeout=10000,
        )
        page.wait_for_selector(".jukebox-container #jukebox-song-list tr[data-song-id]", timeout=10000)
        page.wait_for_selector(".jukebox-list-toolbar .jukebox-sort-lock-btn", timeout=10000)
        jb_check = page.evaluate(
            """() => {
                const vw = window.innerWidth;
                const overflow = document.documentElement.scrollWidth > vw + 1;
                const headerBtns = Array.from(document.querySelectorAll('.jukebox-header-buttons button'))
                    .filter((b) => getComputedStyle(b).display !== 'none' && !b.hidden);
                const clipped = headerBtns.filter((b) => b.getBoundingClientRect().right > vw + 1).length;
                const sortBtn = document.querySelector('.jukebox-list-toolbar .jukebox-sort-lock-btn');
                const sr = sortBtn.getBoundingClientRect();
                const toolbar = document.querySelector('.jukebox-list-toolbar').getBoundingClientRect();
                return {
                    overflow,
                    clipped,
                    sortFits: sr.right <= toolbar.right + 1 && Math.round(sr.width) <= 26 && Math.round(sr.height) <= 26,
                    sortAria: (sortBtn.getAttribute('aria-label') || '').trim(),
                    sortTooltip: (sortBtn.getAttribute('data-tooltip') || '').trim(),
                    sortNativeTitle: sortBtn.getAttribute('title'),
                };
            }"""
        )
        assert jb_check["overflow"] is False, f"/jukebox horizontal overflow in {locale}"
        assert jb_check["clipped"] == 0, f"/jukebox header buttons clipped in {locale}"
        assert jb_check["sortFits"] is True, f"/jukebox sort button geometry failed in {locale}: {jb_check}"
        assert jb_check["sortAria"] != "" and jb_check["sortTooltip"] != "", f"/jukebox missing localized label in {locale}"
        assert jb_check["sortNativeTitle"] is None, f"/jukebox sort button should not set duplicate native title in {locale}"

        # 2. /jukebox/manager at narrow desktop width (760x680)
        page.set_viewport_size({"width": 760, "height": 680})
        page.goto(f"http://neko.test/jukebox/manager?ui_lang={locale}", wait_until="domcontentloaded")
        page.wait_for_function(
            "(lang) => Boolean(window.i18n && window.i18n.isInitialized && window.i18n.language === lang)",
            arg=locale,
            timeout=10000,
        )
        page.wait_for_selector(".jukebox-sam-panel .sam-item", timeout=10000)
        page.locator(".songs-panel .sam-song-select").first.check()
        page.wait_for_timeout(60)
        mgr_check = page.evaluate(
            """() => {
                const vw = window.innerWidth;
                const overflow = document.documentElement.scrollWidth > vw + 1;
                const header = document.querySelector('.sam-header');
                const title = header.querySelector('.sam-title').getBoundingClientRect();
                const tabs = header.querySelector('.sam-tabs').getBoundingClientRect();
                const closeBtn = header.querySelector('.sam-close-btn').getBoundingClientRect();
                const footerBtns = Array.from(document.querySelectorAll('.sam-footer button, .sam-click-add'))
                    .filter((b) => getComputedStyle(b).display !== 'none' && b.getBoundingClientRect().width > 0);
                const clippedBtns = footerBtns.filter((b) => b.getBoundingClientRect().right > vw + 1).length;
                return {
                    overflow,
                    titleOverlapsTabs: title.right > tabs.left + 1,
                    tabsOverlapClose: tabs.right > closeBtn.left + 1,
                    closeClipped: closeBtn.right > vw + 1,
                    clippedBtns,
                };
            }"""
        )
        assert mgr_check["overflow"] is False, f"/jukebox/manager horizontal overflow in {locale}"
        assert mgr_check["titleOverlapsTabs"] is False, f"/jukebox/manager title overlaps tabs in {locale}"
        assert mgr_check["tabsOverlapClose"] is False, f"/jukebox/manager tabs overlap close in {locale}"
        assert mgr_check["closeClipped"] is False, f"/jukebox/manager close clipped in {locale}"
        assert mgr_check["clippedBtns"] == 0, f"/jukebox/manager footer button clipped in {locale}"


# Only the song list gives way in this window, so everything around it has to leave it some room. What is
# left between the list's own title row (and header row, when shown) and its bottom edge, in pixels.
SONG_LIST_ROOM = """() => {
    const list = document.querySelector('.jukebox-content').getBoundingClientRect();
    const bar = document.querySelector('.jukebox-list-toolbar').getBoundingClientRect();
    const head = document.querySelector('.jukebox-table thead').getBoundingClientRect();
    const player = document.querySelector('.jukebox-controls-row').getBoundingClientRect();
    return { room: Math.round(list.bottom - Math.max(bar.bottom, head.height ? head.bottom : 0)),
             listBottom: Math.round(list.bottom), playerTop: Math.round(player.top), playerBottom: Math.round(player.bottom) };
}"""


@pytest.mark.frontend
@pytest.mark.parametrize("viewport", [(640, 560), (560, 480), (640, 470)])
def test_jukebox_song_list_keeps_two_songs_with_every_panel_open(page: Page, viewport):
    """At its default size and down to a small laptop: calibrating and reading the notice leave the song list its room."""
    _mount_jukebox(page, viewport=viewport)
    page.evaluate(
        """() => {
            document.getElementById('jukebox-calibration-section').style.display = 'block';
            Jukebox.toggleCalibrationPanel();
            document.querySelector('.jukebox-notice-disclosure').open = true;
        }"""
    )
    page.wait_for_timeout(120)
    seen = page.evaluate(SONG_LIST_ROOM)
    assert seen["room"] >= 90, seen
    assert seen["listBottom"] <= seen["playerTop"] and seen["playerBottom"] <= viewport[1], seen


@pytest.mark.frontend
def test_jukebox_column_names_stay_for_a_screen_reader_when_the_header_is_folded(page: Page):
    _mount_jukebox(page, viewport=(640, 470))
    assert page.evaluate("() => document.querySelector('.jukebox-table thead').getBoundingClientRect().height") <= 1
    cdp = page.context.new_cdp_session(page)
    nodes = cdp.send("Accessibility.getFullAXTree")["nodes"]
    names = [n["name"]["value"] for n in nodes if not n["ignored"] and n["role"]["value"] == "columnheader"]
    assert len(names) == 4 and all(names), names


@pytest.mark.frontend
def test_jukebox_calibration_button_hands_the_focus_to_the_panel_and_back(page: Page):
    """In a low window the open panel takes the place of the button that opened it."""
    _mount_jukebox(page, viewport=(640, 560))
    page.evaluate("() => { document.getElementById('jukebox-calibration-section').style.display = 'block'; }")
    page.focus("#jukebox-calibration-toggle")
    page.keyboard.press("Enter")
    assert page.evaluate("() => document.activeElement.className").split()[0] == "jukebox-calibration-close"
    page.keyboard.press("Enter")
    assert page.evaluate("() => document.activeElement.id") == "jukebox-calibration-toggle"


@pytest.mark.frontend
@pytest.mark.parametrize("viewport", [(1100, 800), (480, 600), (420, 360), (420, 160)])
@pytest.mark.parametrize("row", ["first", "last"])
def test_jukebox_manager_candidates_can_be_seen_and_picked(page: Page, viewport, row):
    """The list that "+" opens used to be cut off whole by the row it sits in, at any window size."""
    _mount_jukebox_manager(page, viewport=viewport)
    page.evaluate(
        """() => {
            const SAM = Jukebox.SongActionManager;
            for (let i = 0; i < 14; i++) {
                SAM.data.actions['more-' + i] = { name: '动作 ' + i, format: 'vmd', visible: true };
                SAM.data.songs['more-' + i] = { name: '歌 ' + i, artist: '', visible: true };
            }
            SAM.renderTab('bindings');
            window.__bound = [];
            SAM.bindSongToAction = (song, action) => window.__bound.push([song, action]);
        }"""
    )
    page.locator('.sam-tab[data-tab="bindings"]').click()
    page.wait_for_timeout(350)
    add = getattr(page.locator(".songs-for-drop .sam-add-binding-btn"), row)
    add.scroll_into_view_if_needed()
    add.click()
    page.wait_for_timeout(120)
    seen = page.evaluate(
        """async () => {
            const list = document.querySelector('.sam-add-binding-dropdown'), box = list.getBoundingClientRect();
            const options = [...list.children], missed = [];
            for (const option of options) {
                list.scrollTop = option.offsetTop;
                await new Promise((done) => requestAnimationFrame(done));
                const r = option.getBoundingClientRect();
                const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
                if (!option.contains(hit)) missed.push(option.textContent.trim());
            }
            return { options: options.length, missed, inside: box.top >= 0 && box.left >= 0 && box.bottom <= innerHeight && box.right <= innerWidth };
        }"""
    )
    assert seen["options"] >= 14 and seen["missed"] == [] and seen["inside"] is True, seen
    page.locator(".sam-add-binding-option").last.click()
    assert len(page.evaluate("() => window.__bound")) == 1
    assert page.locator(".sam-add-binding-dropdown").count() == 0


@pytest.mark.frontend
def test_jukebox_manager_says_what_a_bulk_delete_takes_inside_the_window(page: Page):
    """Its button stands at the right edge, and what it says used to run out of the window."""
    _mount_jukebox_manager(page, viewport=(480, 600))
    page.locator(".sam-btn-song-danger").hover()
    box = page.locator(".sam-danger-tooltip:visible").first.bounding_box()
    assert box and box["x"] >= 0 and box["x"] + box["width"] <= 480, box


@pytest.mark.frontend
def test_jukebox_manager_candidates_close_on_a_press_outside(page: Page):
    _mount_jukebox_manager(page, viewport=(480, 600))
    page.locator('.sam-tab[data-tab="bindings"]').click()
    page.wait_for_timeout(350)
    page.locator(".songs-for-drop .sam-add-binding-btn").first.click()
    assert page.locator(".sam-add-binding-dropdown").is_visible()
    page.locator(".sam-title").click()
    assert not page.locator(".sam-add-binding-dropdown").is_visible()
    page.locator(".sam-add-binding-input").click()
    assert page.locator(".sam-add-binding-dropdown").is_visible()
    page.keyboard.press("Escape")
    assert page.locator(".sam-add-binding-input").count() == 0


@pytest.mark.frontend
@pytest.mark.parametrize("viewport", [(480, 600), (420, 360)])
def test_jukebox_manager_candidates_leave_with_the_row_they_belong_to(page: Page, viewport):
    """Scrolled out of its list, the field takes its candidates with it: left floating, a stray press would bind."""
    _mount_jukebox_manager(page, viewport=viewport)
    page.evaluate(
        """() => {
            const SAM = Jukebox.SongActionManager;
            for (let i = 0; i < 14; i++) SAM.data.songs['more-' + i] = { name: '歌 ' + i, artist: '', visible: true };
            SAM.renderTab('bindings');
        }"""
    )
    page.locator('.sam-tab[data-tab="bindings"]').click()
    page.wait_for_timeout(350)
    scroll = """async (by) => {
        const list = document.querySelector('.songs-for-drop .sam-bindings-list') || document.querySelector('.songs-for-drop');
        list.scrollTop += by;
        await new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)));
        const input = document.querySelector('.sam-add-binding-input').getBoundingClientRect(), drop = document.querySelector('.sam-add-binding-dropdown');
        return { moved: list.scrollTop, shown: drop.matches(':popover-open'), input: input.top, drop: drop.getBoundingClientRect().top };
    }"""
    page.locator(".songs-for-drop .sam-add-binding-btn").nth(1).click()
    near = page.evaluate(scroll, 6)
    assert near["moved"] >= 5 and near["shown"] is True, near
    gone = page.evaluate(scroll, 400)
    assert gone["moved"] > 200 and gone["shown"] is False, gone


@pytest.mark.frontend
def test_jukebox_manager_candidates_close_when_nothing_matches(page: Page):
    _mount_jukebox_manager(page, viewport=(480, 600))
    page.locator('.sam-tab[data-tab="bindings"]').click()
    page.wait_for_timeout(350)
    page.locator(".songs-for-drop .sam-add-binding-btn").first.click()
    field, dropdown = page.locator(".sam-add-binding-input"), page.locator(".sam-add-binding-dropdown")
    field.fill("没有这一首")
    assert not dropdown.is_visible()
    field.click()
    assert not dropdown.is_visible()
    field.fill("")
    assert dropdown.is_visible()


@pytest.mark.frontend
@pytest.mark.parametrize("viewport", [(480, 470), (420, 360)])
def test_jukebox_manager_lists_keep_a_row_in_a_low_window(page: Page, viewport):
    """Both lists keep a title and a whole row, even when the buttons below fold into four lines."""
    _mount_jukebox_manager(page, viewport=viewport)
    page.locator('.sam-tab[data-tab="bindings"]').click()
    page.evaluate("() => document.querySelectorAll('.sam-btn-export-all').forEach((b) => { b.textContent = 'Экспортировать всё (включая скрытые)'; })")
    page.wait_for_timeout(350)
    lists = page.evaluate(
        "() => [...document.querySelectorAll('.sam-bindings-list')].map((l) => ({ list: l.clientHeight, row: l.querySelector('.sam-binding-item').offsetHeight }))"
    )
    assert all(item["list"] >= item["row"] for item in lists), lists
    # The rows below the tabs scroll, and the buttons can still be brought into the window.
    page.locator(".sam-btn-export-all").last.scroll_into_view_if_needed()
    box = page.locator(".sam-btn-export-all").last.bounding_box()
    assert box["y"] + box["height"] <= viewport[1] + 1, box
    assert page.locator(".sam-close-btn").bounding_box()["y"] >= 0


HOME_JUKEBOX_HARNESS_HTML = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<link rel="stylesheet" href="/static/css/neko-ui.css">
<script>window.t = (key, fallback) => (typeof fallback === 'string' ? fallback : key);</script>
<script src="/static/avatar/avatar-ui-icons.js"></script>
</head><body class="nk-dialogs">
<script src="/static/jukebox/jukebox-loader.js"></script>
</body></html>"""


@pytest.mark.frontend
@pytest.mark.parametrize(
    ("viewport", "beside"),
    [((1440, 900), True), ((1180, 860), True), ((1000, 860), False)],
)
def test_home_jukebox_manager_is_roomy_and_wears_the_window_look(page: Page, viewport, beside: bool):
    """The manager opened inside the home page: same controls as its own window, never squeezed.

    It stands beside the jukebox while there is room for it, and floats centred at its full
    size when there is not.
    """
    page.set_viewport_size({"width": viewport[0], "height": viewport[1]})
    _install_common_routes(page, html_routes={"/home-harness": HOME_JUKEBOX_HARNESS_HTML})
    page.goto("http://neko.test/home-harness", wait_until="domcontentloaded")
    page.evaluate("() => window.__nekoJukeboxToggle()")
    page.wait_for_function("() => window.Jukebox?.SongActionManager?.element", timeout=15000)
    page.wait_for_function(
        "() => ['jukebox-window-css', 'jukebox-manager-css'].every((id) => document.getElementById(id)?.sheet)"
    )
    page.evaluate("() => window.Jukebox.SongActionManager.show()")
    page.wait_for_selector(".jukebox-sam-panel .sam-item", timeout=10000)
    page.wait_for_selector(".jukebox-sleeve > .nk-sticker", state="attached", timeout=10000)
    seen = page.evaluate(
        """() => {
            const panel = document.querySelector('.jukebox-sam-panel.nk-jukebox-embed');
            const box = panel.getBoundingClientRect();
            const player = document.querySelector('.jukebox-container').getBoundingClientRect();
            const has = (selector, name) => [...panel.querySelectorAll(selector)].every((el) => el.classList.contains(name));
            return {
                width: box.width, left: box.left, right: box.right, height: box.height,
                player: player.left, view: [innerWidth, innerHeight],
                secondary: has('.sam-btn-export-all', 'nk-btn--secondary'),
                danger: has('.sam-btn-song-danger', 'nk-btn--danger'),
                primary: has('.sam-click-add', 'nk-btn--primary'),
                closeIcon: Boolean(panel.querySelector('.sam-close-btn > svg[data-nk-icon="x"]')),
                uploadFirst: panel.querySelector('.sam-footer').firstElementChild.classList.contains('sam-unified-hint'),
                sleeve: document.querySelector('.jukebox-controls-row').classList.contains('has-sleeve'),
                sticker: Boolean(document.querySelector('.jukebox-sleeve > .nk-sticker')),
            };
        }"""
    )
    assert seen["secondary"] and seen["danger"] and seen["primary"] and seen["closeIcon"] and seen["uploadFirst"]
    assert seen["sleeve"] and seen["sticker"], "the home page player wears the same sleeve as its own window"
    assert seen["width"] >= 560
    assert seen["height"] >= min(760, seen["view"][1] - 24) - 1
    assert seen["left"] >= 0 and seen["right"] <= seen["view"][0]
    if beside:
        assert seen["right"] <= seen["player"]
    else:
        assert seen["width"] == 680
        assert abs((seen["left"] + seen["right"]) / 2 - seen["view"][0] / 2) <= 1


@pytest.mark.frontend
def test_home_jukebox_manager_stops_at_its_narrowest_without_sliding(page: Page):
    """Dragging the left edge past the narrowest width must not push the panel to the right."""
    page.set_viewport_size({"width": 500, "height": 900})
    _install_common_routes(page, html_routes={"/home-harness": HOME_JUKEBOX_HARNESS_HTML})
    page.goto("http://neko.test/home-harness", wait_until="domcontentloaded")
    page.evaluate("() => window.__nekoJukeboxToggle()")
    page.wait_for_function("() => window.Jukebox?.SongActionManager?.element", timeout=15000)
    page.wait_for_function("() => document.getElementById('jukebox-manager-css')?.sheet")
    # The panel was built in a small window that has grown since.
    page.set_viewport_size({"width": 1440, "height": 900})
    page.evaluate("""() => {
        const wrapper = document.querySelector('.jukebox-wrapper');
        Object.assign(wrapper.style, { left: '920px', top: '20px', right: 'auto', bottom: 'auto' });
    }""")
    page.evaluate("() => window.Jukebox.SongActionManager.show()")
    page.wait_for_selector(".jukebox-sam-panel .sam-item", timeout=10000)
    edges = "() => { const b = document.querySelector('.jukebox-sam-panel').getBoundingClientRect(); return [b.left, b.right]; }"
    left, right = page.evaluate(edges)
    page.mouse.move(left + 1, 500)
    page.mouse.down()
    page.mouse.move(left + 500, 500, steps=8)
    page.mouse.up()
    new_left, new_right = page.evaluate(edges)
    assert abs(new_right - right) <= 1
    assert abs((new_right - new_left) - 560) <= 1


@pytest.mark.frontend
def test_home_jukebox_song_list_scrolls_even_without_the_dress_script(page: Page):
    page.set_viewport_size({"width": 1440, "height": 900})
    _install_common_routes(page, html_routes={"/home-harness": HOME_JUKEBOX_HARNESS_HTML})
    page.route("**/jukebox-dress.js*", lambda route: route.fulfill(status=404, body="not found"))
    page.goto("http://neko.test/home-harness", wait_until="domcontentloaded")
    page.evaluate("() => window.__nekoJukeboxToggle()")
    page.wait_for_selector(".jukebox-container #jukebox-song-list tr[data-song-id]", timeout=15000)
    page.wait_for_function("() => document.getElementById('jukebox-window-css')?.sheet")
    scrolled = page.evaluate(
        """() => {
            const list = document.querySelector('.jukebox-content');
            const row = document.querySelector('#jukebox-song-list tr');
            for (let i = 0; i < 60; i += 1) row.parentNode.appendChild(row.cloneNode(true));
            list.scrollTop = 200;
            return [Boolean(list.querySelector('.jukebox-table-scroll')), getComputedStyle(list).overflowY, list.scrollTop];
        }"""
    )
    assert scrolled == [False, "auto", 200]


START_FIRST_SONG = """(rename) => {
    const { State } = window.Jukebox;
    const song = State.songs[0];
    if (rename) song.name = rename;
    Object.assign(State, { isPlaying: true, isPaused: false, currentSong: song });
    window.Jukebox.updatePlayingStatus(song);
}"""


@pytest.mark.frontend
def test_jukebox_now_playing_sleeve_and_record(page: Page):
    """The player card is a record sleeve: a cover per song, and a record that turns only while it plays."""
    _mount_jukebox(page, viewport=(480, 720))
    look = """() => {
        const row = document.querySelector('.jukebox-controls-row');
        const art = getComputedStyle(row.querySelector('.jukebox-record-art'));
        const title = row.querySelector('.jukebox-now-title');
        return {
            sleeve: row.classList.contains('has-sleeve'),
            cover: row.querySelector('.jukebox-sleeve').dataset.cover,
            sticker: Boolean(row.querySelector('.jukebox-sleeve > .nk-sticker')),
            width: row.querySelector('.jukebox-sleeve').offsetWidth,
            spin: [art.animationName, art.animationPlayState],
            angle: art.rotate,
            shell: getComputedStyle(row.querySelector('.jukebox-record')).rotate,
            out: parseFloat(getComputedStyle(row.querySelector('.jukebox-record')).translate),
            titleLines: Math.round(title.offsetHeight / parseFloat(getComputedStyle(title).lineHeight)),
        };
    }"""
    idle = page.evaluate(look)
    assert idle["sleeve"] and idle["sticker"] and idle["width"] == 104
    assert idle["cover"] == "cat-headphones"
    assert idle["spin"] == ["jukebox-record-spin", "paused"]

    page.evaluate(START_FIRST_SONG, "一首名字特别特别长、怎么都放不下的歌（钢琴伴奏现场版）")
    page.wait_for_timeout(1200)
    playing = page.evaluate(look)
    assert playing["cover"] != "cat-headphones" and playing["sticker"]
    assert playing["spin"][1] == "running"
    assert playing["out"] > idle["out"]
    assert playing["titleLines"] == 1

    page.evaluate(
        "() => { const s = window.Jukebox.State; s.isPaused = true; window.Jukebox.updatePausedStatus(s.currentSong); }"
    )
    page.wait_for_timeout(150)   # the pause reaches the compositor a frame later
    paused = page.evaluate(look)
    page.wait_for_timeout(200)
    assert paused["spin"][1] == "paused"
    later = page.evaluate(look)
    assert later["angle"] == paused["angle"] != "0deg"
    # Sliding back behind the sleeve must not wind the record backwards either.
    assert playing["shell"] == paused["shell"] == later["shell"]
    assert later["out"] < playing["out"]
    assert paused["cover"] == playing["cover"]


@pytest.mark.frontend
def test_jukebox_cover_belongs_to_the_song(page: Page):
    _mount_jukebox(page, viewport=(480, 720))
    covers = page.evaluate(
        """() => {
            const sleeve = document.querySelector('.jukebox-sleeve');
            const play = (id) => {
                const { State } = window.Jukebox;
                Object.assign(State, { isPlaying: true, isPaused: false, currentSong: { id, name: id, artist: '' } });
                window.Jukebox.updatePlayingStatus(State.currentSong);
                return sleeve.dataset.cover;
            };
            const ids = Array.from({ length: 60 }, (_, i) => 'song-' + i);
            const first = ids.map(play);
            return { first, again: ids.map(play), known: first.every((id) => window.NekoStickers.has(id)) };
        }"""
    )
    assert covers["first"] == covers["again"]
    assert covers["known"]
    assert len(set(covers["first"])) >= 12


@pytest.mark.frontend
@pytest.mark.parametrize("viewport", [(380, 720), (640, 500)])
def test_jukebox_goes_back_to_the_small_cover_when_there_is_no_room(page: Page, viewport):
    _mount_jukebox(page, viewport=viewport)
    page.evaluate(START_FIRST_SONG, None)
    page.wait_for_timeout(120)
    seen = page.evaluate(
        """() => {
            const row = document.querySelector('.jukebox-controls-row');
            const box = row.getBoundingClientRect();
            return {
                sleeve: row.classList.contains('has-sleeve'),
                record: row.querySelector('.jukebox-record').offsetWidth,
                cover: row.querySelector('.jukebox-now-cover').offsetWidth,
                inside: [...row.querySelectorAll('button')].every((b) => b.getBoundingClientRect().right <= box.right),
            };
        }"""
    )
    assert seen == {"sleeve": False, "record": 0, "cover": 34, "inside": True}


@pytest.mark.frontend
def test_home_jukebox_stops_watching_a_closed_panel(page: Page):
    page.set_viewport_size({"width": 1440, "height": 900})
    page.add_init_script(
        """
        const Native = window.ResizeObserver;
        window.__sleeveWatchers = [];
        window.ResizeObserver = class extends Native {
            observe(target, options) {
                if (target.classList.contains('jukebox-container')) window.__sleeveWatchers.push({ target, live: true, by: this });
                super.observe(target, options);
            }
            disconnect() {
                for (const entry of window.__sleeveWatchers) if (entry.by === this) entry.live = false;
                super.disconnect();
            }
        };
        """
    )
    _install_common_routes(page, html_routes={"/home-harness": HOME_JUKEBOX_HARNESS_HTML})
    page.goto("http://neko.test/home-harness", wait_until="domcontentloaded")
    for _ in range(3):
        page.evaluate("() => window.__nekoJukeboxToggle()")
        page.wait_for_selector(".jukebox-controls-row.has-sleeve", timeout=15000)
        page.evaluate("() => window.Jukebox.destroy()")
        page.wait_for_selector(".jukebox-container", state="detached")
        page.wait_for_timeout(100)
    watchers = page.evaluate("() => window.__sleeveWatchers.map(({ target, live }) => [target.isConnected, live])")
    assert watchers == [[False, False]] * 3


@pytest.mark.frontend
def test_jukebox_record_holds_its_angle_when_paused_while_still_rolling_out(page: Page):
    _mount_jukebox(page, viewport=(480, 720))
    page.evaluate(START_FIRST_SONG, None)
    angles = page.evaluate(
        """async () => {
            const record = document.querySelector('.jukebox-record');
            const frame = () => new Promise((resolve) => requestAnimationFrame(resolve));
            const angle = () => parseFloat(getComputedStyle(record).rotate);
            const roll = record.getAnimations().find((a) => a.animationName === 'jukebox-record-roll-out');
            roll.currentTime = roll.effect.getComputedTiming().duration * 0.4;
            const state = window.Jukebox.State;
            state.isPaused = true;
            window.Jukebox.updatePausedStatus(state.currentSong);
            for (let i = 0; i < 3; i += 1) await frame();
            const held = angle();
            for (let i = 0; i < 10; i += 1) await frame();
            return { held, later: angle() };
        }"""
    )
    assert -150 < angles["held"] < 0
    assert angles["later"] == angles["held"]


@pytest.mark.frontend
def test_jukebox_paused_record_keeps_its_angle_across_the_small_layout(page: Page):
    _mount_jukebox(page, viewport=(480, 720))
    page.evaluate(START_FIRST_SONG, None)
    page.wait_for_timeout(1200)
    page.evaluate(
        "() => { const s = window.Jukebox.State; s.isPaused = true; window.Jukebox.updatePausedStatus(s.currentSong); }"
    )
    page.wait_for_timeout(150)   # the pause reaches the compositor a frame later
    angles = """() => ['.jukebox-record', '.jukebox-record-art'].map(
        (part) => getComputedStyle(document.querySelector(part)).rotate)"""
    before = page.evaluate(angles)
    assert before[1] != "0deg"
    page.set_viewport_size({"width": 380, "height": 720})
    page.wait_for_selector(".jukebox-controls-row:not(.has-sleeve)")
    assert not page.locator(".jukebox-record").is_visible()
    page.set_viewport_size({"width": 480, "height": 720})
    page.wait_for_selector(".jukebox-controls-row.has-sleeve")
    assert page.locator(".jukebox-record").is_visible()
    assert page.evaluate(angles) == before


@pytest.mark.frontend
@pytest.mark.parametrize("where", ["window", "home"])
def test_jukebox_works_before_the_cover_stickers_arrive(page: Page, where):
    page.set_viewport_size({"width": 480, "height": 720} if where == "window" else {"width": 1440, "height": 900})
    _install_common_routes(
        page, html_routes={"/jukebox": _render_template("jukebox.html"), "/home-harness": HOME_JUKEBOX_HARNESS_HTML}
    )
    held = []
    page.route("**/neko-stickers.js*", lambda route: held.append(route))
    if where == "window":
        page.goto("http://neko.test/jukebox", wait_until="commit")
    else:
        page.goto("http://neko.test/home-harness", wait_until="domcontentloaded")
        page.evaluate("() => { window.__nekoJukeboxToggle(); }")
    page.wait_for_selector(".jukebox-container #jukebox-song-list tr[data-song-id]", timeout=10000)
    page.wait_for_selector(".jukebox-controls-row.has-sleeve", timeout=10000)
    assert len(held) == 1
    assert page.locator(".jukebox-sleeve > .nk-sticker").count() == 0
    held[0].fallback()
    page.wait_for_selector(".jukebox-sleeve > .nk-sticker", timeout=10000)
