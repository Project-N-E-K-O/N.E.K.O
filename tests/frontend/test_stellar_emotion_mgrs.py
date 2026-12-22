"""Stellar Window (Qingchuang & Xinghui) contract tests for the three symmetric emotion managers.

Covers the three standalone emotion mapping manager pages migrated onto
static/css/neko-ui.css + static/css/neko-page.css + static/css/emotion_manager_shared.css:
  - /live2d_emotion_manager (templates/live2d_emotion_manager.html)
  - /vrm_emotion_manager (templates/vrm_emotion_manager.html)
  - /mmd_emotion_manager (templates/mmd_emotion_manager.html)
"""

from __future__ import annotations

import json
import mimetypes
from pathlib import Path
from urllib.parse import urlparse

import jinja2
import pytest
from playwright.sync_api import Browser, Page

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = jinja2.Environment(
    loader=jinja2.FileSystemLoader(str(ROOT / "templates")),
    autoescape=jinja2.select_autoescape(["html"]),
)

LIVE2D_MODELS = [
    {"name": "桃子猫", "source": "builtin"},
    {"name": "晴空少女", "source": "user_mods"},
]
LIVE2D_MODEL_FILES = {
    "success": True,
    "motion_files": [
        "motions/开心挥手.motion3.json",
        "motions/欢呼跳跃.motion3.json",
        "motions/委屈低头.motion3.json",
        "motions/叉腰生气.motion3.json",
        "motions/惊讶后仰.motion3.json",
        "motions/自然待机.motion3.json",
    ],
    "expression_files": [
        "expressions/弯眼微笑.exp3.json",
        "expressions/星星眼.exp3.json",
        "expressions/泪眼委屈.exp3.json",
        "expressions/鼓腮生气.exp3.json",
        "expressions/平静神态.exp3.json",
        "expressions/惊喜睁眼.exp3.json",
    ],
}
LIVE2D_MAPPING = {
    "success": True,
    "config": {
        "motions": {
            "happy": ["motions/开心挥手.motion3.json", "motions/欢呼跳跃.motion3.json"],
            "sad": ["motions/委屈低头.motion3.json"],
            "angry": ["motions/叉腰生气.motion3.json"],
            "surprised": ["motions/惊讶后仰.motion3.json"],
            "Idle": ["motions/自然待机.motion3.json"],
        },
        "expressions": {
            "happy": ["expressions/弯眼微笑.exp3.json", "expressions/星星眼.exp3.json"],
            "sad": ["expressions/泪眼委屈.exp3.json"],
            "angry": ["expressions/鼓腮生气.exp3.json"],
            "neutral": ["expressions/平静神态.exp3.json"],
            "surprised": ["expressions/惊喜睁眼.exp3.json"],
        },
    },
}

VRM_MODELS = {
    "success": True,
    "models": [
        {"name": "星辉小猫", "url": "/static/vrm/stellar_neko.vrm"},
        {"name": "晴窗少女", "url": "/static/vrm/sunny_girl.vrm"},
    ],
}
VRM_EXPRESSIONS = ["happy", "joy", "relaxed", "sad", "angry", "surprised", "blink", "fun"]
VRM_MAPPING = {
    "success": True,
    "config": {
        "neutral": ["neutral"],
        "happy": ["happy", "joy"],
        "relaxed": ["relaxed", "fun"],
        "sad": ["sad"],
        "angry": ["angry"],
        "surprised": ["surprised"],
    },
}

MMD_MODELS = {
    "success": True,
    "models": [
        {"name": "花火 3.0", "url": "/static/mmd/hanabi_3.0.pmx"},
        {"name": "星光歌姬", "url": "/static/mmd/starlight.pmx"},
    ],
}
MMD_MORPHS = [
    "default",
    "笑い",
    "にこり",
    "微笑み",
    "穏やか",
    "悲しい",
    "泣き",
    "怒り",
    "むっ",
    "驚き",
    "びっくり",
    "恐怖",
]
MMD_MAPPING = {
    "success": True,
    "mapping": {
        "neutral": ["default"],
        "happy": ["笑い", "にこり"],
        "relaxed": ["穏やか", "微笑み"],
        "sad": ["悲しい", "泣き"],
        "angry": ["怒り", "むっ"],
        "surprised": ["驚き", "びっくり"],
        "fear": ["恐怖"],
    },
}

PAGE_SPECS = {
    "live2d": {
        "template": "live2d_emotion_manager.html",
        "path": "/live2d_emotion_manager",
        "page_css": "live2d_emotion_manager.css",
        "first_model": "桃子猫",
        "emotion_count": 6,
        "has_tip": False,
        "has_preview": False,
        "first_multiselect_selector": '.emotion-motion-select[data-emotion="happy"]',
    },
    "vrm": {
        "template": "vrm_emotion_manager.html",
        "path": "/vrm_emotion_manager",
        "page_css": "vrm_emotion_manager.css",
        "first_model": "星辉小猫",
        "emotion_count": 6,
        "has_tip": True,
        "has_preview": True,
        "first_multiselect_selector": '.emotion-expression-select[data-emotion="neutral"]',
    },
    "mmd": {
        "template": "mmd_emotion_manager.html",
        "path": "/mmd_emotion_manager",
        "page_css": "mmd_emotion_manager.css",
        "first_model": "花火 3.0",
        "emotion_count": 7,
        "has_tip": True,
        "has_preview": True,
        "first_multiselect_selector": '.emotion-morph-select[data-emotion="neutral"]',
    },
}


def _mount_emotion_page(
    page: Page,
    page_key: str,
    *,
    theme: str = "light",
    palette: str | None = None,
    locale: str = "zh-CN",
    viewport: tuple[int, int] = (1280, 820),
    select_first_model: bool = True,
    vrm_source_state: str = "ready",
    vrm_mapping_override: dict | None = None,
    settle_ms: int = 180,
) -> list[dict]:
    spec = PAGE_SPECS[page_key]
    html = TEMPLATES.get_template(spec["template"]).render(static_asset_version="stellar-test")
    post_requests: list[dict] = []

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

        if route.request.method == "POST":
            try:
                body = route.request.post_data_json
            except Exception:
                body = None
            post_requests.append({"path": path, "body": body})
            route.fulfill(
                status=200,
                content_type="application/json; charset=utf-8",
                body=json.dumps({"success": True}),
            )
            return

        if path == "/api/live2d/models":
            payload = LIVE2D_MODELS
        elif path.startswith("/api/live2d/model_files/"):
            payload = LIVE2D_MODEL_FILES
        elif path.startswith("/api/live2d/emotion_mapping/"):
            payload = LIVE2D_MAPPING
        elif path == "/api/model/vrm/models":
            payload = VRM_MODELS
        elif path.startswith("/api/model/vrm/emotion_mapping/"):
            payload = vrm_mapping_override if vrm_mapping_override is not None else VRM_MAPPING
        elif path == "/api/model/mmd/models":
            payload = MMD_MODELS
        elif path == "/api/model/mmd/emotion_mapping":
            payload = MMD_MAPPING
        elif path == "/api/config/steam_language":
            payload = {
                "success": True,
                "steam_language": "schinese",
                "i18n_language": locale,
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

    opener_script = ""
    if page_key == "vrm":
        opener_script = f"""
        const vrmState = {json.dumps(vrm_source_state)};
        const vrmExprs = {json.dumps(VRM_EXPRESSIONS)};
        window.__vrmPreviewCalls = [];
        const vrmSource = {{
            request(info) {{
                if (vrmState === 'failed') {{
                    return {{ state: 'failed', error: '模型加载失败，请点击重试加载' }};
                }}
                return {{
                    state: vrmState,
                    modelUrl: info.url,
                    loadToken: 1,
                    expressions: vrmExprs,
                }};
            }},
            isCurrent(cap) {{
                return vrmState === 'ready' && Boolean(cap && cap.loadToken === 1);
            }},
            preview(cap, exprName) {{
                if (!this.isCurrent(cap)) return false;
                window.__vrmPreviewCalls.push(exprName);
                return true;
            }},
        }};
        Object.defineProperty(window, 'opener', {{
            configurable: true,
            get() {{
                return {{ closed: false, VRMEmotionSource: vrmSource }};
            }},
        }});
        """
    elif page_key == "mmd":
        opener_script = f"""
        window.__mmdPreviewCalls = [];
        const mmdMorphs = {json.dumps(MMD_MORPHS, ensure_ascii=False)};
        Object.defineProperty(window, 'opener', {{
            configurable: true,
            get() {{
                return {{
                    closed: false,
                    mmdManager: {{
                        expression: {{
                            getMorphNames() {{ return mmdMorphs; }},
                            _clearEmotionMorphs() {{}},
                            setMorphWeight(name, weight) {{
                                window.__mmdPreviewCalls.push({{ name, weight }});
                                return true;
                            }},
                        }},
                    }},
                    postMessage() {{}},
                }};
            }},
        }});
        """

    page.add_init_script(
        f"""
        localStorage.setItem('neko-dark-mode', {json.dumps('true' if theme == 'dark' else 'false')});
        localStorage.setItem('i18nextLng', {json.dumps(locale)});
        localStorage.setItem('neko_tutorial_emotion_manager', 'true');
        {opener_script}
        """
    )
    page.route("**/*", route_handler)
    page.goto(f"http://neko.test{spec['path']}", wait_until="domcontentloaded")
    page.wait_for_function(
        "() => Boolean(window.i18next && window.i18next.isInitialized)",
        timeout=10000,
    )
    page.wait_for_selector(f'.singleselect-item[data-value="{spec["first_model"]}"]', state="attached", timeout=10000)

    if select_first_model:
        page.locator("#model-singleselect .singleselect-header").click()
        page.locator(f'.singleselect-item[data-value="{spec["first_model"]}"]').click()
        if page_key == "vrm" and vrm_source_state != "ready":
            page.wait_for_selector("#emotion-load-state:not([hidden])", timeout=10000)
        else:
            page.wait_for_function(
                "() => getComputedStyle(document.getElementById('emotion-config')).display !== 'none'",
                timeout=10000,
            )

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
    return post_requests


def _audit_typography_and_theme(page: Page, *, theme: str) -> dict:
    return page.evaluate(
        """([isDark]) => {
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
                'warn', 'danger', 'status', 'unavailable-bindings', 'star',
            ].some((word) => key.includes(word));

            const bodyFont = first(getComputedStyle(document.body).fontFamily);
            const titleNode = document.querySelector('.nk-page-header__title');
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
        [theme == "dark"],
    )


@pytest.mark.frontend
@pytest.mark.parametrize("page_key", ["live2d", "vrm", "mmd"])
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_emotion_mgrs_follow_stellar_typography_and_theme_tokens(
    page: Page,
    page_key: str,
    theme: str,
) -> None:
    _mount_emotion_page(page, page_key, theme=theme)
    shell = page.evaluate(
        """(expectedCss) => {
            const links = Array.from(document.querySelectorAll('link[rel="stylesheet"]')).map((l) => l.getAttribute('href') || '');
            return {
                hasDarkModeCss: links.some((h) => h.includes('dark-mode.css')),
                hasNekoUiCss: links.some((h) => h.includes('neko-ui.css')),
                hasNekoPageCss: links.some((h) => h.includes('neko-page.css')),
                hasSharedCss: links.some((h) => h.includes('emotion_manager_shared.css')),
                hasPageCss: links.some((h) => h.includes(expectedCss)),
                hasStandaloneBody: document.body.classList.contains('nk')
                    && document.body.classList.contains('nk-standalone-page'),
                hasNekoUiApi: Boolean(window.NekoUI && typeof window.NekoUI.flash === 'function'),
            };
        }""",
        PAGE_SPECS[page_key]["page_css"],
    )
    assert shell == {
        "hasDarkModeCss": False,
        "hasNekoUiCss": True,
        "hasNekoPageCss": True,
        "hasSharedCss": True,
        "hasPageCss": True,
        "hasStandaloneBody": True,
        "hasNekoUiApi": True,
    }

    audit = _audit_typography_and_theme(page, theme=theme)
    assert audit["bodyFontMatches"] is True
    assert audit["titleFontMatches"] is True
    assert audit["maxWeight"] <= 500
    assert audit["fontIssues"] == []
    assert audit["colorIssues"] == []


@pytest.mark.frontend
@pytest.mark.parametrize("page_key", ["live2d", "vrm", "mmd"])
def test_emotion_mgrs_respond_to_blackgold_palette_override(page: Page, page_key: str) -> None:
    _mount_emotion_page(page, page_key, theme="dark")
    xinghui = page.evaluate(
        """() => {
            const root = getComputedStyle(document.documentElement);
            return {
                litA: root.getPropertyValue('--nk-lit-a').trim(),
                skyA: root.getPropertyValue('--nk-sky-a').trim(),
                surfaceSolid: root.getPropertyValue('--nk-surface-solid').trim(),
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
                surfaceSolid: root.getPropertyValue('--nk-surface-solid').trim(),
                theme: document.documentElement.getAttribute('data-theme'),
                palette: document.documentElement.getAttribute('data-nk-palette'),
            };
        }"""
    )
    assert blackgold["theme"] == "dark"
    assert blackgold["palette"] == "blackgold"
    assert blackgold["skyA"] != xinghui["skyA"]
    assert blackgold["litA"] != xinghui["litA"]
    assert blackgold["surfaceSolid"] != xinghui["surfaceSolid"]

    audit = _audit_typography_and_theme(page, theme="dark")
    assert audit["maxWeight"] <= 500
    assert audit["fontIssues"] == []
    assert audit["colorIssues"] == []


@pytest.mark.frontend
def test_emotion_mgrs_anti_flat_geometry_and_strict_symmetry(page: Page) -> None:
    snapshots: dict[str, dict] = {}
    for page_key, spec in PAGE_SPECS.items():
        _mount_emotion_page(page, page_key, theme="light", viewport=(1280, 820))
        metrics = page.evaluate(
            """() => {
                const header = document.querySelector('.nk-page-header');
                const title = document.querySelector('.nk-page-header__title');
                const titleCs = getComputedStyle(title);
                const stage = document.querySelector('.emotion-stage');
                const toolbar = document.querySelector('.emotion-toolbar');
                const grid = document.querySelector('.emotion-grid');
                const cards = Array.from(document.querySelectorAll('.emotion-section'));
                const saveBtn = document.getElementById('save-btn');
                const resetBtn = document.getElementById('reset-btn');
                const tipTrigger = document.querySelector('.emotion-tip-trigger');
                const firstTrigger = document.querySelector('.multiselect-header');
                const firstTriggerCs = getComputedStyle(firstTrigger);
                const headerRect = header.getBoundingClientRect();
                const stageRect = stage.getBoundingClientRect();
                const tbRect = toolbar.getBoundingClientRect();
                const gridRect = grid.getBoundingClientRect();
                const c0 = cards[0].getBoundingClientRect();
                const c1 = cards[1].getBoundingClientRect();
                const c2 = cards[2].getBoundingClientRect();
                const lastCard = cards[cards.length - 1].getBoundingClientRect();
                const saveRect = saveBtn.getBoundingClientRect();
                const resetRect = resetBtn.getBoundingClientRect();
                const firstTriggerRect = firstTrigger.getBoundingClientRect();
                const previewButtons = document.querySelector('.preview-buttons');
                const previewPadTop = previewButtons ? parseFloat(getComputedStyle(previewButtons).paddingTop) : null;
                const litPrimaryButtons = document.querySelectorAll('.nk-btn--primary').length;
                const hasPinBtn = Boolean(document.querySelector('[data-neko-window-control="pin"]'));
                return {
                    headerHeight: Math.round(headerRect.height),
                    titleFontSize: parseFloat(titleCs.fontSize),
                    titleLetterSpacing: parseFloat(titleCs.letterSpacing),
                    stageWidth: Math.round(stageRect.width),
                    toolbarTop: Math.round(tbRect.top),
                    toolbarHeight: Math.round(tbRect.height),
                    gridTop: Math.round(gridRect.top),
                    gridBelowToolbar: gridRect.top >= tbRect.bottom + 8,
                    cardCount: cards.length,
                    threeColumnMatrix: (
                        c1.left > c0.right
                        && c2.left > c1.right
                        && Math.abs(c1.top - c0.top) < 4
                        && Math.abs(c2.top - c0.top) < 4
                    ),
                    cardWidth: Math.round(c0.width),
                    allCardsAboveFold: lastCard.bottom <= window.innerHeight + 1,
                    firstTriggerBorderWidth: parseFloat(firstTriggerCs.borderTopWidth) || 0,
                    firstTriggerCompact: firstTriggerRect.width <= c0.width,
                    litPrimaryButtons,
                    saveHeight: Math.round(saveRect.height),
                    resetHeight: Math.round(resetRect.height),
                    saveAboveFold: saveRect.top >= headerRect.bottom && saveRect.bottom <= window.innerHeight + 1,
                    actionsInToolbar: (
                        saveRect.left >= tbRect.left
                        && resetRect.right <= tbRect.right + 1
                        && Math.abs(resetRect.top - saveRect.top) < 2
                        && (resetRect.left - saveRect.right) >= 12
                        && (resetRect.left - saveRect.right) <= 40
                    ),
                    previewPadTop,
                    hasPinBtn,
                    tipPresent: Boolean(tipTrigger),
                    noHorizontalOverflow: document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1,
                };
            }"""
        )
        assert metrics["cardCount"] == spec["emotion_count"]
        assert 780 <= metrics["stageWidth"] <= 880
        assert 42 <= metrics["toolbarHeight"] <= 64
        assert metrics["gridBelowToolbar"] is True
        assert metrics["titleFontSize"] == 22.0
        assert metrics["titleLetterSpacing"] <= 2.2
        assert metrics["threeColumnMatrix"] is True
        assert 240 <= metrics["cardWidth"] <= 290
        assert metrics["allCardsAboveFold"] is True
        assert metrics["firstTriggerBorderWidth"] == 0
        assert metrics["firstTriggerCompact"] is True
        assert metrics["litPrimaryButtons"] == 1
        assert metrics["saveHeight"] == 32
        assert metrics["resetHeight"] == 32
        assert metrics["saveAboveFold"] is True
        assert metrics["actionsInToolbar"] is True
        if spec["has_preview"]:
            assert metrics["previewPadTop"] is not None and metrics["previewPadTop"] >= 12
        assert metrics["hasPinBtn"] is False
        assert metrics["noHorizontalOverflow"] is True
        assert metrics["gridTop"] < 180
        if spec["has_tip"]:
            assert metrics["tipPresent"] is True
            page.locator(".emotion-tip-trigger").click()
            assert page.locator(".emotion-tip-bubble").is_visible()
            page.locator(".emotion-tip-trigger").click()
        snapshots[page_key] = metrics

    # Strict cross-page symmetry: identical header, stage, toolbar, card width, and top alignment.
    assert snapshots["live2d"]["headerHeight"] == snapshots["vrm"]["headerHeight"] == snapshots["mmd"]["headerHeight"]
    assert snapshots["live2d"]["stageWidth"] == snapshots["vrm"]["stageWidth"] == snapshots["mmd"]["stageWidth"]
    assert snapshots["live2d"]["toolbarHeight"] == snapshots["vrm"]["toolbarHeight"] == snapshots["mmd"]["toolbarHeight"]
    assert abs(snapshots["live2d"]["cardWidth"] - snapshots["vrm"]["cardWidth"]) <= 2
    assert abs(snapshots["vrm"]["cardWidth"] - snapshots["mmd"]["cardWidth"]) <= 2
    assert snapshots["live2d"]["toolbarTop"] == snapshots["vrm"]["toolbarTop"] == snapshots["mmd"]["toolbarTop"]
    assert snapshots["live2d"]["gridTop"] == snapshots["vrm"]["gridTop"] == snapshots["mmd"]["gridTop"]


@pytest.mark.frontend
def test_emotion_mgrs_companion_760x520_geometry_zero_void_and_open_up(page: Page) -> None:
    snapshots: dict[str, dict] = {}
    for page_key, spec in PAGE_SPECS.items():
        _mount_emotion_page(page, page_key, theme="light", viewport=(760, 520))
        metrics = page.evaluate(
            """async () => {
                const st = document.getElementById('status-message');
                if (st) st.style.display = 'none';
                await Promise.allSettled(
                    document.getAnimations({ subtree: true })
                        .filter((a) => Number.isFinite(a.effect?.getComputedTiming?.()?.endTime))
                        .map((a) => a.finished)
                );
                const header = document.querySelector('.nk-page-header');
                const pageBody = document.querySelector('.nk-page-body');
                const stage = document.querySelector('.emotion-stage');
                const toolbar = document.querySelector('.emotion-toolbar');
                const grid = document.querySelector('.emotion-grid');
                const cards = Array.from(document.querySelectorAll('.emotion-section'));
                const saveBtn = document.getElementById('save-btn');
                const resetBtn = document.getElementById('reset-btn');
                const preview = document.querySelector('.preview-section');
                const previewButtons = document.querySelector('.preview-buttons');
                const headerRect = header.getBoundingClientRect();
                const stageRect = stage.getBoundingClientRect();
                const tbRect = toolbar.getBoundingClientRect();
                const gridRect = grid.getBoundingClientRect();
                const c0 = cards[0].getBoundingClientRect();
                const c1 = cards[1].getBoundingClientRect();
                const c2 = cards[2].getBoundingClientRect();
                const lastCard = cards[cards.length - 1].getBoundingClientRect();
                const previewRect = preview && !preview.hidden ? preview.getBoundingClientRect() : null;
                const saveRect = saveBtn.getBoundingClientRect();
                const resetRect = resetBtn.getBoundingClientRect();
                const contentBottom = Math.max(
                    ...cards.map((c) => c.getBoundingClientRect().bottom),
                    previewRect ? previewRect.bottom : 0
                );
                const previewPadTop = previewButtons ? parseFloat(getComputedStyle(previewButtons).paddingTop) : null;
                const previewNoScroll = previewButtons
                    ? (previewButtons.scrollHeight <= previewButtons.clientHeight + 2)
                    : true;
                return {
                    headerHeight: Math.round(headerRect.height),
                    stageWidth: Math.round(stageRect.width),
                    toolbarTop: Math.round(tbRect.top),
                    toolbarHeight: Math.round(tbRect.height),
                    gridTop: Math.round(gridRect.top),
                    cardCount: cards.length,
                    threeColumnMatrix: (
                        c1.left > c0.right
                        && c2.left > c1.right
                        && Math.abs(c1.top - c0.top) < 4
                        && Math.abs(c2.top - c0.top) < 4
                    ),
                    cardWidth: Math.round(c0.width),
                    contentBottom: Math.round(contentBottom),
                    fillRatio: contentBottom / window.innerHeight,
                    bottomMargin: Math.round(window.innerHeight - contentBottom),
                    actionsSameRowInToolbar: (
                        saveRect.left >= tbRect.left
                        && resetRect.right <= tbRect.right + 1
                        && Math.abs(resetRect.top - saveRect.top) < 2
                        && (resetRect.left - saveRect.right) >= 12
                    ),
                    previewFullWidth: previewRect
                        ? Math.abs(previewRect.width - gridRect.width) <= 2 && previewRect.top >= lastCard.bottom
                        : null,
                    previewSpansTwoColsFlushWithLastCard: previewRect
                        ? (
                            previewRect.left > lastCard.right
                            && Math.abs(previewRect.top - lastCard.top) <= 2
                            && Math.abs(previewRect.bottom - lastCard.bottom) <= 2
                            && Math.abs(previewRect.right - gridRect.right) <= 2
                        )
                        : null,
                    previewPadTop,
                    previewNoScroll,
                    noDocOverflow: (
                        document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1
                        && document.documentElement.scrollHeight <= document.documentElement.clientHeight + 1
                    ),
                    noBodyScroll: (
                        !pageBody
                        || (
                            pageBody.scrollWidth <= pageBody.clientWidth + 1
                            && pageBody.scrollHeight <= pageBody.clientHeight + 1
                        )
                    ),
                };
            }"""
        )
        assert metrics["cardCount"] == spec["emotion_count"]
        assert 40 <= metrics["toolbarHeight"] <= 54
        assert metrics["threeColumnMatrix"] is True
        assert 224 <= metrics["cardWidth"] <= 244
        assert metrics["contentBottom"] <= 520
        assert metrics["fillRatio"] >= 0.86, f"{page_key} fillRatio={metrics['fillRatio']:.3f} leaves excessive bottom void"
        assert metrics["bottomMargin"] <= 65, f"{page_key} bottomMargin={metrics['bottomMargin']}px > 65px"
        assert metrics["actionsSameRowInToolbar"] is True
        if page_key == "vrm":
            assert metrics["previewFullWidth"] is True
            assert metrics["previewNoScroll"] is True
        elif page_key == "mmd":
            assert metrics["previewSpansTwoColsFlushWithLastCard"] is True
            assert metrics["previewNoScroll"] is True
        if spec["has_preview"]:
            assert metrics["previewPadTop"] is not None and metrics["previewPadTop"] >= 12
        assert metrics["noDocOverflow"] is True
        assert metrics["noBodyScroll"] is True

        # Bottom-row emotion card opens upward (open-up) inside the 520px companion window without clipping.
        last_trigger = page.locator(".emotion-section").last.locator(".multiselect-header").last
        last_trigger.click()
        up_state = page.evaluate(
            """async () => {
                const active = document.querySelector('.custom-multiselect.active');
                const menu = active.querySelector('.multiselect-options');
                const trigger = active.querySelector('.multiselect-header');
                const header = document.querySelector('.nk-page-header');
                const anims = menu.getAnimations ? menu.getAnimations({ subtree: true }) : [];
                await Promise.allSettled(anims.map((a) => a.finished));
                await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
                const menuRect = menu.getBoundingClientRect();
                const triggerRect = trigger.getBoundingClientRect();
                const headerRect = header.getBoundingClientRect();
                const firstItem = menu.querySelector('.multiselect-item');
                const ir = firstItem.getBoundingClientRect();
                const hit = document.elementFromPoint(ir.left + ir.width / 2, ir.top + ir.height / 2);
                return {
                    isOpenUp: active.classList.contains('open-up'),
                    aboveTrigger: menuRect.bottom <= triggerRect.top + 1,
                    withinViewport: menuRect.top >= headerRect.bottom - 1 && menuRect.bottom <= window.innerHeight + 1,
                    rightEdgeSafe: menuRect.left >= 0 && menuRect.right <= window.innerWidth + 1,
                    hittable: Boolean(hit && firstItem.contains(hit)),
                };
            }"""
        )
        assert up_state == {
            "isOpenUp": True,
            "aboveTrigger": True,
            "withinViewport": True,
            "rightEdgeSafe": True,
            "hittable": True,
        }
        snapshots[page_key] = metrics

    assert snapshots["live2d"]["headerHeight"] == snapshots["vrm"]["headerHeight"] == snapshots["mmd"]["headerHeight"]
    assert snapshots["live2d"]["stageWidth"] == snapshots["vrm"]["stageWidth"] == snapshots["mmd"]["stageWidth"]
    assert snapshots["live2d"]["toolbarHeight"] == snapshots["vrm"]["toolbarHeight"] == snapshots["mmd"]["toolbarHeight"]
    assert abs(snapshots["live2d"]["cardWidth"] - snapshots["vrm"]["cardWidth"]) <= 2
    assert abs(snapshots["vrm"]["cardWidth"] - snapshots["mmd"]["cardWidth"]) <= 2
    assert snapshots["live2d"]["toolbarTop"] == snapshots["vrm"]["toolbarTop"] == snapshots["mmd"]["toolbarTop"]
    assert snapshots["live2d"]["gridTop"] == snapshots["vrm"]["gridTop"] == snapshots["mmd"]["gridTop"]


@pytest.mark.frontend
@pytest.mark.parametrize("page_key", ["live2d", "vrm", "mmd"])
def test_emotion_mgrs_dropdown_direction_stacking_and_pawmark_interaction(
    page: Page,
    page_key: str,
) -> None:
    spec = PAGE_SPECS[page_key]
    posts = _mount_emotion_page(page, page_key, theme="light", viewport=(1280, 820))

    # 1. Model single-select opens downward (from negative Y to 0), sits below trigger, and stays hittable above cards.
    page.evaluate(
        """() => {
            const parseTranslateY = (cs) => {
                let y = 0;
                if (cs.translate && cs.translate !== 'none') {
                    const parts = cs.translate.trim().split(/\\s+/);
                    if (parts.length >= 2) y += parseFloat(parts[1]) || 0;
                }
                if (cs.transform && cs.transform !== 'none') {
                    const m = new DOMMatrix(cs.transform);
                    y += m.m42 || 0;
                }
                return y;
            };
            const menu = document.querySelector('#model-singleselect .singleselect-options');
            window.__dropAnimCapture = { animName: '', startY: null };
            menu.addEventListener(
                'animationstart',
                (ev) => {
                    if (!ev.animationName || !ev.animationName.includes('nk-dropdown-in')) return;
                    const dropAnim = (menu.getAnimations ? menu.getAnimations() : []).find(
                        (a) => a.animationName && a.animationName.includes('nk-dropdown-in')
                    );
                    let startY = null;
                    if (dropAnim) {
                        dropAnim.pause();
                        dropAnim.currentTime = 0;
                        startY = parseTranslateY(getComputedStyle(menu));
                        dropAnim.play();
                    } else {
                        startY = parseTranslateY(getComputedStyle(menu));
                    }
                    window.__dropAnimCapture = { animName: ev.animationName, startY };
                },
                { once: true }
            );
        }"""
    )
    page.locator("#model-singleselect .singleselect-header").click()
    model_menu = page.evaluate(
        """async () => {
            const parseTranslateY = (cs) => {
                let y = 0;
                if (cs.translate && cs.translate !== 'none') {
                    const parts = cs.translate.trim().split(/\\s+/);
                    if (parts.length >= 2) y += parseFloat(parts[1]) || 0;
                }
                if (cs.transform && cs.transform !== 'none') {
                    const m = new DOMMatrix(cs.transform);
                    y += m.m42 || 0;
                }
                return y;
            };
            const trigger = document.querySelector('#model-singleselect .singleselect-header');
            const menu = document.querySelector('#model-singleselect .singleselect-options');
            const anims = menu.getAnimations ? menu.getAnimations({ subtree: true }) : [];
            await Promise.allSettled(anims.map((a) => a.finished));
            await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
            const capture = window.__dropAnimCapture || { animName: '', startY: null };
            const animName = capture.animName || getComputedStyle(menu).animationName;
            const startY = capture.startY;
            const endY = parseTranslateY(getComputedStyle(menu));
            const selected = menu.querySelector('.singleselect-item.selected');
            const items = menu.querySelectorAll('.singleselect-item');
            const last = items[items.length - 1];
            const triggerRect = trigger.getBoundingClientRect();
            const menuRect = menu.getBoundingClientRect();
            const lastRect = last.getBoundingClientRect();
            const hit = document.elementFromPoint(lastRect.left + lastRect.width / 2, lastRect.top + lastRect.height / 2);
            const starAfter = selected ? getComputedStyle(selected, '::after') : null;
            return {
                animName,
                animatesDownward: startY !== null && startY < 0 && Math.abs(endY) < 0.5,
                belowTrigger: menuRect.top >= triggerRect.bottom - 1,
                hittable: Boolean(hit && last.contains(hit)),
                selectedHasStarMask: Boolean(
                    starAfter && ((starAfter.maskImage && starAfter.maskImage !== 'none')
                        || (starAfter.webkitMaskImage && starAfter.webkitMaskImage !== 'none'))
                ),
            };
        }"""
    )
    assert "nk-dropdown-in" in model_menu["animName"]
    assert model_menu["animatesDownward"] is True
    assert model_menu["belowTrigger"] is True
    assert model_menu["hittable"] is True
    assert model_menu["selectedHasStarMask"] is True

    # Close model dropdown by clicking header again.
    page.locator("#model-singleselect .singleselect-header").click()

    # 2. First emotion card's multi-select opens downward above row-2 cards and uses .nk-pawmark checkboxes.
    ms_sel = spec["first_multiselect_selector"]
    page.locator(f"{ms_sel} .multiselect-header").click()
    multi_state = page.evaluate(
        """async (sel) => {
            const root = document.querySelector(sel);
            const trigger = root.querySelector('.multiselect-header');
            const menu = root.querySelector('.multiselect-options');
            const animName = getComputedStyle(menu).animationName;
            const anims = menu.getAnimations ? menu.getAnimations({ subtree: true }) : [];
            await Promise.allSettled(anims.map((a) => a.finished));
            await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
            const items = Array.from(menu.querySelectorAll('.multiselect-item'));
            const last = items[items.length - 1];
            last.scrollIntoView({ block: 'nearest' });
            const triggerRect = trigger.getBoundingClientRect();
            const menuRect = menu.getBoundingClientRect();
            const lastRect = last.getBoundingClientRect();
            const hit = document.elementFromPoint(lastRect.left + lastRect.width / 2, lastRect.top + lastRect.height / 2);
            return {
                animName,
                belowTrigger: menuRect.top >= triggerRect.bottom - 1,
                hittableOverSiblingCards: Boolean(hit && last.contains(hit)),
                allHavePawmark: items.length > 0 && items.every((el) => Boolean(el.querySelector('i.nk-pawmark'))),
            };
        }""",
        ms_sel,
    )
    assert "nk-dropdown-in" in multi_state["animName"]
    assert multi_state["belowTrigger"] is True
    assert multi_state["hittableOverSiblingCards"] is True
    assert multi_state["allHavePawmark"] is True

    # Toggle first checkbox item and confirm header tags update live.
    first_item = page.locator(f"{ms_sel} .multiselect-item").first
    was_checked = first_item.locator("input[type='checkbox']").is_checked()
    first_item.click()
    assert first_item.locator("input[type='checkbox']").is_checked() is (not was_checked)

    # Close dropdown and test Save + Reset actions.
    page.locator(".nk-page-header__title").click()
    # Clear initial config-load status so we await the real save POST completion.
    page.evaluate(
        "() => { const s = document.getElementById('status-message'); s.className = 'status-message'; s.style.display = 'none'; }"
    )
    page.locator("#save-btn").click()
    page.wait_for_function("() => document.getElementById('status-message').classList.contains('status-success')", timeout=5000)
    assert len(posts) == 1

    page.locator("#reset-btn").click()
    page.wait_for_function("() => document.getElementById('status-message').classList.contains('status-info')", timeout=5000)


@pytest.mark.frontend
@pytest.mark.parametrize("page_key", ["vrm", "mmd"])
def test_vrm_and_mmd_preview_buttons_use_tonal_and_lit_states(page: Page, page_key: str) -> None:
    _mount_emotion_page(page, page_key, theme="dark", viewport=(1280, 820))
    btn = page.locator(".preview-btn").first
    classes_before = btn.evaluate("el => Array.from(el.classList)")
    assert "nk-btn" in classes_before
    assert "nk-btn--tonal" in classes_before
    assert "nk-btn--sm" in classes_before

    btn.click()
    playing = btn.evaluate(
        """el => ({
            hasPlaying: el.classList.contains('playing'),
            ariaPressed: el.getAttribute('aria-pressed'),
            bgImage: getComputedStyle(el).backgroundImage,
        })"""
    )
    assert playing["hasPlaying"] is True
    assert playing["ariaPressed"] == "true"
    assert "linear-gradient" in playing["bgImage"]


@pytest.mark.frontend
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_vrm_failed_load_and_retained_bindings_follow_stellar_tokens(page: Page, theme: str) -> None:
    # 1. Failed load state shows #emotion-load-state and #retry-load-btn cleanly styled.
    _mount_emotion_page(page, "vrm", theme=theme, vrm_source_state="failed")
    load_state = page.evaluate(
        """() => {
            const panel = document.getElementById('emotion-load-state');
            const retry = document.getElementById('retry-load-btn');
            return {
                visible: !panel.hidden,
                hasErrorClass: panel.classList.contains('status-error'),
                retryVisible: !retry.hidden,
                retrySecondary: retry.classList.contains('nk-btn') && retry.classList.contains('nk-btn--secondary'),
            };
        }"""
    )
    assert load_state == {
        "visible": True,
        "hasErrorClass": True,
        "retryVisible": True,
        "retrySecondary": True,
    }
    audit_failed = _audit_typography_and_theme(page, theme=theme)
    assert audit_failed["maxWeight"] <= 500
    assert audit_failed["fontIssues"] == []
    assert audit_failed["colorIssues"] == []

    # 2. Retained unavailable bindings notice uses an isolated browser context so init scripts never overlap.
    retained_ctx = page.context.browser.new_context(viewport={"width": 1280, "height": 820})
    try:
        retained_page = retained_ctx.new_page()
        _mount_emotion_page(
            retained_page,
            "vrm",
            theme=theme,
            vrm_source_state="ready",
            vrm_mapping_override={"success": True, "config": {"happy": ["happy", "legacy_missing_expr"]}},
        )
        assert retained_page.locator("#unavailable-bindings").is_visible()
        audit_retained = _audit_typography_and_theme(retained_page, theme=theme)
        assert audit_retained["maxWeight"] <= 500
        assert audit_retained["fontIssues"] == []
        assert audit_retained["colorIssues"] == []
    finally:
        retained_ctx.close()


@pytest.mark.frontend
@pytest.mark.parametrize("page_key", ["live2d", "vrm", "mmd"])
def test_emotion_mgrs_narrow_420px_layout_stays_clean(page: Page, page_key: str) -> None:
    _mount_emotion_page(page, page_key, theme="light", viewport=(420, 820))
    narrow = page.evaluate(
        """() => {
            const cards = Array.from(document.querySelectorAll('.emotion-section'));
            const c0 = cards[0].getBoundingClientRect();
            const c1 = cards[1].getBoundingClientRect();
            const save = document.getElementById('save-btn').getBoundingClientRect();
            const reset = document.getElementById('reset-btn').getBoundingClientRect();
            return {
                singleColumn: c1.top >= c0.bottom - 1 && Math.abs(c1.left - c0.left) < 2,
                buttonsStacked: reset.top >= save.bottom - 1,
                fitsViewport: save.right <= 420.5 && reset.right <= 420.5,
                noHorizontalOverflow: document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1,
            };
        }"""
    )
    assert narrow == {
        "singleColumn": True,
        "buttonsStacked": True,
        "fitsViewport": True,
        "noHorizontalOverflow": True,
    }


def test_emotion_mgrs_all_8_locales_ban_morph_jargon_and_parenthetical_english() -> None:
    locales_dir = ROOT / "static" / "locales"
    langs = ("zh-CN", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")
    jargon_tokens = ("morph", "モーフ", "모프", "морф", "morfo", "metamorfose", "morfolog")
    cjk_parenthetical_english = ("(Happy)", "(Sad)", "(Angry)", "(Neutral)", "(Surprised)", "(Idle)", "(Relaxed)", "(Fear)")

    section_key_shapes: dict[str, set[str]] = {}
    for lang in langs:
        data = json.loads((locales_dir / f"{lang}.json").read_text(encoding="utf-8"))
        for section_name in ("emotionManager", "vrmEmotionManager", "mmdEmotionManager"):
            sec = data[section_name]
            flat_keys: set[str] = set()
            flat_values: list[str] = []

            def _walk(node, prefix: str = "") -> None:
                for k, v in node.items():
                    path = f"{prefix}.{k}" if prefix else k
                    if isinstance(v, dict):
                        _walk(v, path)
                    else:
                        flat_keys.add(path)
                        flat_values.append(str(v))

            _walk(sec)
            if section_name not in section_key_shapes:
                section_key_shapes[section_name] = flat_keys
            else:
                assert flat_keys == section_key_shapes[section_name], f"{lang}.{section_name} keys mismatch"

            joined = "\n".join(flat_values)
            for token in jargon_tokens:
                assert token not in joined.lower(), f"{lang}.{section_name} still contains jargon {token!r}"
            if lang in ("zh-CN", "zh-TW", "ja", "ko"):
                for paren in cjk_parenthetical_english:
                    assert paren not in joined, f"{lang}.{section_name} still contains {paren!r}"
            assert "VRM 0.x" not in joined and "VRM 1.0" not in joined, f"{lang}.{section_name} leaks VRM version jargon"

        assert data["vrmEmotionManager"]["close"] != "Cerca"
        assert data["mmdEmotionManager"]["close"] != "Cerca"
        assert data["mmdEmotionManager"]["emotions"]["fear"] != "Temer"


@pytest.mark.frontend
@pytest.mark.parametrize("page_key", ["live2d", "vrm", "mmd"])
def test_emotion_mgrs_zh_ui_localizes_labels_and_preserves_raw_backend_keys(page: Page, page_key: str) -> None:
    posts = _mount_emotion_page(page, page_key, theme="light", locale="zh-CN", viewport=(1280, 820))
    visible_text = page.evaluate("() => document.body.innerText")
    for forbidden in ("Morph", "MorphTarget", "(Happy)", "(Neutral)", "(Sad)", "(Angry)", "(Surprised)", "(Idle)", "(Relaxed)", "(Fear)"):
        assert forbidden not in visible_text, f"{page_key} zh-CN UI still contains {forbidden!r}"

    if page_key == "vrm":
        preview_labels = page.locator(".preview-btn").all_inner_texts()
        assert "平静" in preview_labels and "开心" in preview_labels and "喜悦" in preview_labels and "眨眼" in preview_labels
        for raw_en in ("neutral", "happy", "joy", "relaxed", "sad", "angry", "surprised", "blink", "fun"):
            assert raw_en not in preview_labels
        # Clicking localized preview button still dispatches exact raw VRM key.
        page.locator('.preview-btn[data-expression="happy"]').click()
        assert page.evaluate("() => window.__vrmPreviewCalls") == ["happy"]
        # Saving still submits exact raw VRM expression keys.
        page.evaluate("() => { const s = document.getElementById('status-message'); s.className = 'status-message'; s.style.display = 'none'; }")
        page.locator("#save-btn").click()
        page.wait_for_function("() => document.getElementById('status-message').classList.contains('status-success')", timeout=5000)
        assert posts[-1]["body"]["happy"] == ["happy", "joy"]
        assert posts[-1]["body"]["neutral"] == ["neutral"]

    elif page_key == "mmd":
        preview_labels = page.locator(".preview-btn").all_inner_texts()
        assert "默认" in preview_labels and "大笑" in preview_labels and "甜甜笑" in preview_labels and "恐惧" in preview_labels
        assert "default" not in preview_labels
        # Clicking localized preview button still dispatches exact raw PMX morph key.
        page.locator('.preview-btn[data-morph="笑い"]').click()
        assert page.evaluate("() => window.__mmdPreviewCalls") == [{"name": "笑い", "weight": 1}]
        # Saving still submits exact raw PMX morph keys.
        page.evaluate("() => { const s = document.getElementById('status-message'); s.className = 'status-message'; s.style.display = 'none'; }")
        page.locator("#save-btn").click()
        page.wait_for_function("() => document.getElementById('status-message').classList.contains('status-success')", timeout=5000)
        assert posts[-1]["body"]["mapping"]["neutral"] == ["default"]
        assert posts[-1]["body"]["mapping"]["happy"] == ["笑い", "にこり"]


@pytest.mark.frontend
@pytest.mark.parametrize("page_key", ["live2d", "vrm", "mmd"])
def test_emotion_mgrs_all_8_locales_have_zero_overflow_in_narrow_workbench(
    browser: Browser,
    page_key: str,
) -> None:
    langs = ("zh-CN", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")
    spec = PAGE_SPECS[page_key]
    viewport_cases = [((760, 520), lang) for lang in langs] + [
        ((900, 800), lang) for lang in ("zh-CN", "ru", "es")
    ]
    for viewport, lang in viewport_cases:
        ctx = browser.new_context(viewport={"width": viewport[0], "height": viewport[1]}, locale=lang)
        try:
            page = ctx.new_page()
            _mount_emotion_page(page, page_key, theme="light", locale=lang, viewport=viewport)
            audit = page.evaluate(
                """async () => {
                    const st = document.getElementById('status-message');
                    if (st) st.style.display = 'none';
                    await Promise.allSettled(
                        document.getAnimations({ subtree: true })
                            .filter((a) => Number.isFinite(a.effect?.getComputedTiming?.()?.endTime))
                            .map((a) => a.finished)
                    );
                    const issues = [];
                    const docHOverflow = document.documentElement.scrollWidth - document.documentElement.clientWidth;
                    const docVOverflow = document.documentElement.scrollHeight - document.documentElement.clientHeight;
                    const pageBody = document.querySelector('.nk-page-body');
                    const bodyHOverflow = pageBody ? (pageBody.scrollWidth - pageBody.clientWidth) : 0;
                    const bodyVOverflow = pageBody ? (pageBody.scrollHeight - pageBody.clientHeight) : 0;
                    if (docHOverflow > 1) issues.push(`doc_h_overflow=${docHOverflow}`);
                    if (docVOverflow > 1) issues.push(`doc_v_overflow=${docVOverflow}`);
                    if (bodyHOverflow > 1) issues.push(`body_h_overflow=${bodyHOverflow}`);
                    if (bodyVOverflow > 1) issues.push(`body_v_overflow=${bodyVOverflow}`);

                    const toolbar = document.querySelector('.emotion-toolbar');
                    const grid = document.querySelector('.emotion-grid');
                    const tbRect = toolbar.getBoundingClientRect();
                    const gRect = grid.getBoundingClientRect();
                    if (gRect.top < tbRect.bottom + 6) {
                        issues.push(`toolbar_overlaps_grid gap=${Math.round(gRect.top - tbRect.bottom)}`);
                    }
                    if (toolbar.scrollWidth > toolbar.clientWidth + 1) {
                        issues.push(`toolbar_overflow=${toolbar.scrollWidth - toolbar.clientWidth}`);
                    }

                    const checkTextFits = (el, label) => {
                        const er = el.getBoundingClientRect();
                        const range = document.createRange();
                        range.selectNodeContents(el);
                        const tr = range.getBoundingClientRect();
                        if (tr.right > er.right + 1 || tr.left < er.left - 1) {
                            issues.push(`${label}_text_overflow=${Math.round(tr.width)}>${Math.round(er.width)}`);
                        }
                    };

                    const saveBtn = document.getElementById('save-btn');
                    const resetBtn = document.getElementById('reset-btn');
                    const modelHeader = document.querySelector('#model-singleselect .singleselect-header');
                    const sRect = saveBtn.getBoundingClientRect();
                    const rRect = resetBtn.getBoundingClientRect();
                    const mRect = modelHeader ? modelHeader.getBoundingClientRect() : null;
                    const sameRow = Math.abs(rRect.top - sRect.top) < 2;
                    checkTextFits(saveBtn, 'save');
                    checkTextFits(resetBtn, 'reset');
                    if (resetBtn.scrollWidth > resetBtn.clientWidth + 1) {
                        issues.push(`reset_clip=${resetBtn.scrollWidth}>${resetBtn.clientWidth}`);
                    }
                    if (sRect.left < tbRect.left - 1 || sRect.right > tbRect.right + 1) {
                        issues.push('save_outside_toolbar');
                    }
                    if (rRect.left < tbRect.left - 1 || rRect.right > tbRect.right + 1) {
                        issues.push('reset_outside_toolbar');
                    }
                    if (sRect.right + 8 > tbRect.right) {
                        issues.push(`save_star_edge=${Math.round(tbRect.right - sRect.right)}`);
                    }
                    if (sameRow && (rRect.left - sRect.right) < 12) {
                        issues.push(`save_reset_star_crowd=${Math.round(rRect.left - sRect.right)}`);
                    }
                    if (mRect && sRect.top >= mRect.bottom - 1 && (sRect.top - mRect.bottom) < 9) {
                        issues.push(`save_star_top_crowd=${Math.round(sRect.top - mRect.bottom)}`);
                    }

                    for (const metric of document.querySelectorAll('.emotion-asset-metric')) {
                        const mr = metric.getBoundingClientRect();
                        if (metric.scrollWidth > metric.clientWidth + 1 || mr.right > tbRect.right + 1) {
                            issues.push(`metric_overflow=${metric.innerText.trim()}`);
                        }
                        const lbl = metric.querySelector('.emotion-asset-metric__label');
                        if (lbl && lbl.getBoundingClientRect().height > 28) {
                            issues.push(`metric_label_wrap=${lbl.innerText.trim()}`);
                        }
                    }

                    const preview = document.querySelector('.preview-section');
                    const previewRect = preview && !preview.hidden ? preview.getBoundingClientRect() : null;
                    const previewBox = document.querySelector('.preview-buttons');
                    if (previewBox && previewRect) {
                        if (previewBox.scrollWidth > previewBox.clientWidth + 1) {
                            issues.push(`preview_box_overflow=${previewBox.scrollWidth - previewBox.clientWidth}`);
                        }
                        for (const btn of previewBox.querySelectorAll('.preview-btn')) {
                            const br = btn.getBoundingClientRect();
                            checkTextFits(btn, 'preview');
                            if (br.right > previewRect.right + 1) {
                                issues.push(`preview_btn_outside=${btn.innerText.trim()}`);
                            }
                        }
                    }

                    const cards = Array.from(document.querySelectorAll('.emotion-section'));
                    const c0 = cards[0].getBoundingClientRect();
                    const c1 = cards[1].getBoundingClientRect();
                    const c2 = cards[2].getBoundingClientRect();
                    const contentBottom = Math.max(
                        ...cards.map((c) => c.getBoundingClientRect().bottom),
                        previewRect ? previewRect.bottom : 0
                    );
                    if (contentBottom > window.innerHeight + 1) {
                        issues.push(`content_below_fold=${Math.round(contentBottom)}>${window.innerHeight}`);
                    }
                    for (const card of cards) {
                        const cr = card.getBoundingClientRect();
                        if (card.scrollWidth > card.clientWidth + 1) {
                            issues.push(`card_overflow=${card.scrollWidth - card.clientWidth}`);
                        }
                        for (const ms of card.querySelectorAll('.multiselect-header')) {
                            const msr = ms.getBoundingClientRect();
                            if (msr.right > cr.right + 1 || ms.scrollWidth > ms.clientWidth + 1) {
                                issues.push(`multiselect_overflow=${ms.innerText.trim()}`);
                            }
                        }
                        for (const tag of card.querySelectorAll('.selected-tag')) {
                            if (tag.getBoundingClientRect().right > cr.right + 1) {
                                issues.push(`tag_overflow=${tag.innerText.trim()}`);
                            }
                        }
                    }

                    return {
                        cardCount: cards.length,
                        cardWidth: Math.round(c0.width),
                        threeColumnMatrix: (
                            c1.left > c0.right
                            && c2.left > c1.right
                            && Math.abs(c1.top - c0.top) < 4
                            && Math.abs(c2.top - c0.top) < 4
                        ),
                        allContentAboveFold: contentBottom <= window.innerHeight + 1,
                        issues,
                    };
                }"""
            )
            assert audit["issues"] == [], f"{page_key}/{lang}@{viewport} overflow issues: {audit['issues']}"
            assert audit["cardCount"] == spec["emotion_count"]
            assert audit["threeColumnMatrix"] is True
            if viewport == (760, 520):
                assert 224 <= audit["cardWidth"] <= 244
            else:
                assert 250 <= audit["cardWidth"] <= 286
            assert audit["allContentAboveFold"] is True
        finally:
            ctx.close()


@pytest.mark.frontend
def test_mmd_preview_resets_previous_custom_morph_before_canceling_timer(page: Page) -> None:
    """Rapidly previewing custom MMD morphs must reset the previous morph to 0 and cancel its earlier timer."""
    _mount_emotion_page(page, "mmd", theme="light", viewport=(760, 520), select_first_model=False, settle_ms=80)

    page.evaluate(
        """() => {
            const weights = { custom_alpha: 0, custom_beta: 0, smile: 0 };
            const morphCalls = [];
            const mockExpression = {
                _clearEmotionMorphs() {
                    // Only clears mapped emotion morphs (moodMap), NOT unbound custom morphs.
                    weights.smile = 0;
                },
                setMorphWeight(name, val) {
                    weights[name] = val;
                    morphCalls.push([name, val]);
                    return true;
                },
                getMorphNames() {
                    return ['smile', 'custom_alpha', 'custom_beta'];
                },
            };
            Object.defineProperty(window, 'opener', {
                configurable: true,
                value: {
                    closed: false,
                    mmdManager: {
                        currentModel: { configName: '花火 3.0' },
                        expression: mockExpression,
                    },
                },
            });
            window.__testMorphWeights = weights;
            window.__testMorphCalls = morphCalls;
            const origSetTimeout = window.setTimeout.bind(window);
            const origClearTimeout = window.clearTimeout.bind(window);
            let now = 0;
            let nextFakeId = 900000;
            const scheduled = new Map();
            window.setTimeout = (fn, delay, ...args) => {
                if (delay === 3000) {
                    const id = ++nextFakeId;
                    scheduled.set(id, { at: now + delay, fn: () => fn(...args) });
                    return id;
                }
                return origSetTimeout(fn, delay, ...args);
            };
            window.clearTimeout = (id) => {
                if (scheduled.delete(id)) return;
                return origClearTimeout(id);
            };
            window.__advancePreviewClock = (ms) => {
                now += ms;
                for (const [id, entry] of [...scheduled.entries()].sort((a, b) => a[1].at - b[1].at)) {
                    if (entry.at <= now) {
                        scheduled.delete(id);
                        entry.fn();
                    }
                }
            };
        }"""
    )

    page.locator("#model-singleselect .singleselect-header").click()
    page.locator('.singleselect-item[data-value="花火 3.0"]').click()
    page.wait_for_selector('.preview-btn[data-morph="custom_alpha"]', timeout=10000)

    # t=0: preview alpha -> alpha=1
    page.locator('.preview-btn[data-morph="custom_alpha"]').click()
    after_first = page.evaluate("() => ({ ...window.__testMorphWeights })")
    assert after_first["custom_alpha"] == 1.0
    assert after_first["custom_beta"] == 0

    # t=1000: preview beta -> alpha immediately resets to 0, beta=1
    page.evaluate("() => window.__advancePreviewClock(1000)")
    page.locator('.preview-btn[data-morph="custom_beta"]').click()
    after_second = page.evaluate("() => ({ ...window.__testMorphWeights })")
    assert after_second["custom_alpha"] == 0, after_second
    assert after_second["custom_beta"] == 1.0, after_second

    # t=2000: preview alpha again -> beta resets to 0, alpha=1 (new deadline at t=5000)
    page.evaluate("() => window.__advancePreviewClock(1000)")
    page.locator('.preview-btn[data-morph="custom_alpha"]').click()
    after_third = page.evaluate("() => ({ ...window.__testMorphWeights })")
    assert after_third["custom_alpha"] == 1.0, after_third
    assert after_third["custom_beta"] == 0, after_third

    # t=3000 (first alpha's old deadline): alpha must STILL be 1.0, proving old timer was canceled.
    page.evaluate("() => window.__advancePreviewClock(1000)")
    at_old_deadline = page.evaluate("() => ({ ...window.__testMorphWeights })")
    assert at_old_deadline["custom_alpha"] == 1.0, at_old_deadline

    # t=5000 (latest alpha's own deadline): alpha resets cleanly to 0.
    page.evaluate("() => window.__advancePreviewClock(2000)")
    after_timeout = page.evaluate("() => ({ ...window.__testMorphWeights })")
    assert after_timeout["custom_alpha"] == 0, after_timeout
    assert after_timeout["custom_beta"] == 0, after_timeout


@pytest.mark.frontend
@pytest.mark.parametrize("page_key", ["vrm", "mmd"])
@pytest.mark.parametrize("lang,viewport", [("zh-CN", (420, 760)), ("ru", (420, 760)), ("ru", (650, 760))])
def test_vrm_and_mmd_help_bubble_stays_within_narrow_viewport(
    page: Page,
    page_key: str,
    lang: str,
    viewport: tuple[int, int],
) -> None:
    """Opening the toolbar help popover on narrow VRM/MMD windows must keep the bubble inside the viewport without blocking save."""
    ctx = page.context.browser.new_context(viewport={"width": viewport[0], "height": viewport[1]})
    p = ctx.new_page()
    try:
        posts = _mount_emotion_page(
            p,
            page_key,
            theme="light",
            viewport=viewport,
            locale=lang,
            select_first_model=True,
            settle_ms=100,
        )
        trigger_before = p.evaluate(
            """async () => {
                await Promise.allSettled(
                    document.getAnimations({ subtree: true })
                        .filter((a) => Number.isFinite(a.effect?.getComputedTiming?.()?.endTime))
                        .map((a) => a.finished)
                );
                const r = document.querySelector('.emotion-tip-trigger').getBoundingClientRect();
                return { left: r.left, top: r.top, width: r.width, height: r.height };
            }"""
        )
        cx = trigger_before["left"] + trigger_before["width"] / 2
        cy = trigger_before["top"] + trigger_before["height"] / 2
        p.mouse.click(cx, cy)
        p.wait_for_selector(".emotion-tip-popover[open] .emotion-tip-bubble", state="visible", timeout=5000)
        metrics = p.evaluate(
            """() => {
                const trig = document.querySelector('.emotion-tip-trigger');
                const bubble = document.querySelector('.emotion-tip-bubble');
                const saveBtn = document.getElementById('save-btn');
                const trigRect = trig.getBoundingClientRect();
                const rect = bubble.getBoundingClientRect();
                const saveRect = saveBtn.getBoundingClientRect();
                const container = document.querySelector('.container');
                const closeRect = document.querySelector('.close-btn').getBoundingClientRect();
                const hit = document.elementFromPoint(saveRect.left + saveRect.width / 2, saveRect.top + saveRect.height / 2);
                return {
                    viewportW: window.innerWidth,
                    scrollW: document.documentElement.scrollWidth,
                    containerScrollW: container.scrollWidth,
                    closeRight: closeRect.right,
                    trigLeft: trigRect.left,
                    trigTop: trigRect.top,
                    left: rect.left,
                    right: rect.right,
                    width: rect.width,
                    bubbleAboveSave: rect.bottom <= saveRect.top + 1,
                    saveHittable: Boolean(hit && saveBtn.contains(hit)),
                };
            }"""
        )
        assert abs(metrics["trigLeft"] - trigger_before["left"]) <= 1.5, (trigger_before, metrics)
        assert abs(metrics["trigTop"] - trigger_before["top"]) <= 1.5, (trigger_before, metrics)
        assert metrics["width"] >= 160, metrics
        assert metrics["left"] >= 0, metrics
        assert metrics["right"] <= metrics["viewportW"] + 1, metrics
        assert metrics["scrollW"] <= metrics["viewportW"] + 1, metrics
        assert metrics["containerScrollW"] <= metrics["viewportW"] + 1, metrics
        assert metrics["closeRight"] <= metrics["viewportW"] + 1, metrics
        assert metrics["bubbleAboveSave"] is True, metrics
        assert metrics["saveHittable"] is True, metrics

        p.evaluate("() => { const s = document.getElementById('status-message'); s.className = 'status-message'; s.style.display = 'none'; }")
        p.locator("#save-btn").click()
        p.wait_for_function("() => document.getElementById('status-message').classList.contains('status-success')", timeout=5000)
        assert len(posts) == 1

        # Clicking the original '?' coordinates must close the popover because the trigger stayed put on row 1.
        p.mouse.click(cx, cy)
        assert p.evaluate("() => document.querySelector('.emotion-tip-popover').open") is False
    finally:
        ctx.close()


@pytest.mark.frontend
def test_mmd_preview_card_stretches_flush_with_tall_fear_card(page: Page) -> None:
    """When the 7th MMD Fear card grows taller with many selected tags, the adjacent preview card must stretch flush to its bottom."""
    _mount_emotion_page(page, "mmd", theme="light", viewport=(760, 520), select_first_model=True, settle_ms=80)
    # Check every available morph on the Fear card so tags wrap across multiple rows (> 112px tall).
    page.evaluate(
        """() => {
            const fearMs = document.querySelector('.emotion-morph-select[data-emotion="fear"]');
            const items = Array.from(fearMs.querySelectorAll('.multiselect-item'));
            for (const item of items) {
                const cb = item.querySelector('input[type="checkbox"]');
                if (!cb.checked) item.click();
            }
        }"""
    )
    metrics = page.evaluate(
        """() => {
            const cards = Array.from(document.querySelectorAll('.emotion-section'));
            const fearRect = cards[cards.length - 1].getBoundingClientRect();
            const previewRect = document.querySelector('.preview-section').getBoundingClientRect();
            return {
                fearHeight: Math.round(fearRect.height),
                previewHeight: Math.round(previewRect.height),
                topDiff: Math.abs(previewRect.top - fearRect.top),
                bottomDiff: Math.abs(previewRect.bottom - fearRect.bottom),
            };
        }"""
    )
    assert metrics["fearHeight"] > 112, metrics
    assert metrics["topDiff"] <= 2, metrics
    assert metrics["bottomDiff"] <= 2, metrics


@pytest.mark.frontend
def test_vrm_preview_buttons_fit_wrapped_long_label_without_clipping(page: Page) -> None:
    """In the 760x520 VRM companion window, a wrapped two-line preview button must render all label lines unclipped inside .preview-buttons."""
    _mount_emotion_page(page, "vrm", theme="light", viewport=(760, 520), select_first_model=True, settle_ms=80)
    metrics = page.evaluate(
        """() => {
            const box = document.querySelector('.preview-buttons');
            const btn = box.querySelector('.preview-btn');
            btn.textContent = 'Custom Expression';
            btn.style.maxWidth = '100px';
            const boxRect = box.getBoundingClientRect();
            const btnRect = btn.getBoundingClientRect();
            const range = document.createRange();
            range.selectNodeContents(btn);
            const lineRects = Array.from(range.getClientRects()).filter((r) => r.width > 0 && r.height > 0);
            const lineTops = [];
            for (const r of lineRects) {
                if (!lineTops.some((t) => Math.abs(t - r.top) < 2)) lineTops.push(r.top);
            }
            const linesWithinBtnAndBox = lineRects.length > 0 && lineRects.every(
                (r) => r.top >= btnRect.top - 1
                    && r.bottom <= btnRect.bottom + 1
                    && r.top >= boxRect.top - 1
                    && r.bottom <= boxRect.bottom + 1
            );
            return {
                btnHeight: Math.round(btnRect.height),
                boxClientH: box.clientHeight,
                fitsTop: btnRect.top >= boxRect.top - 1,
                fitsBottom: btnRect.bottom <= boxRect.bottom + 1,
                lineCount: lineTops.length,
                linesWithinBtnAndBox,
            };
        }"""
    )
    assert 36 <= metrics["btnHeight"] <= 46, metrics
    assert metrics["fitsTop"] is True, metrics
    assert metrics["fitsBottom"] is True, metrics
    assert metrics["lineCount"] >= 2, metrics
    assert metrics["linesWithinBtnAndBox"] is True, metrics


@pytest.mark.frontend
def test_mmd_preview_does_not_mark_playing_without_active_preview_target(page: Page) -> None:
    """MMD preview buttons must not enter playing/aria-pressed=true when no opener exists or setMorphWeight returns false."""
    _mount_emotion_page(page, "mmd", theme="light", viewport=(760, 520), select_first_model=False, settle_ms=80)

    # Case 1: opener is null (standalone open). Default morph list renders, mapping stays editable, click must NOT mark playing.
    page.evaluate(
        """() => {
            Object.defineProperty(window, 'opener', { configurable: true, value: null });
        }"""
    )
    page.locator("#model-singleselect .singleselect-header").click()
    page.locator('.singleselect-item[data-value="花火 3.0"]').click()
    page.wait_for_selector('.preview-btn[data-morph="笑い"]', timeout=10000)
    btn = page.locator('.preview-btn[data-morph="笑い"]')
    btn.click()
    state_no_opener = btn.evaluate("el => ({ playing: el.classList.contains('playing'), pressed: el.getAttribute('aria-pressed') })")
    assert state_no_opener == {"playing": False, "pressed": "false"}
    assert page.locator("#save-btn").is_enabled()

    # Case 2: opener exists with postMessage only (no mmdManager.expression) -> message is unconfirmed, must NOT mark playing.
    page.evaluate(
        """() => {
            window.__postedPreview = [];
            Object.defineProperty(window, 'opener', {
                configurable: true,
                value: {
                    closed: false,
                    postMessage(payload) {
                        window.__postedPreview.push(payload);
                    },
                },
            });
        }"""
    )
    btn.click()
    state_postmsg_only = btn.evaluate("el => ({ playing: el.classList.contains('playing'), pressed: el.getAttribute('aria-pressed') })")
    assert state_postmsg_only == {"playing": False, "pressed": "false"}
    assert page.locator("#save-btn").is_enabled()

    # Case 3: opener exposes mmdManager.expression, but setMorphWeight returns false for an unavailable morph name.
    page.evaluate(
        """() => {
            Object.defineProperty(window, 'opener', {
                configurable: true,
                value: {
                    closed: false,
                    mmdManager: {
                        expression: {
                            _clearEmotionMorphs() {},
                            setMorphWeight(name, weight) {
                                return name === 'にこり';
                            },
                        },
                    },
                },
            });
        }"""
    )
    btn.click()
    state_rejected = btn.evaluate("el => ({ playing: el.classList.contains('playing'), pressed: el.getAttribute('aria-pressed') })")
    assert state_rejected == {"playing": False, "pressed": "false"}

    # When setMorphWeight returns true, the button enters playing/aria-pressed=true.
    valid_btn = page.locator('.preview-btn[data-morph="にこり"]')
    valid_btn.click()
    state_started = valid_btn.evaluate("el => ({ playing: el.classList.contains('playing'), pressed: el.getAttribute('aria-pressed') })")
    assert state_started == {"playing": True, "pressed": "true"}

    # Case 4: model with only excluded morphs renders .preview-empty, which updates on localechange.
    en_locale = json.loads((ROOT / "static" / "locales" / "en.json").read_text(encoding="utf-8"))
    page.wait_for_function(
        "() => Boolean(window.i18next && window.i18next.isInitialized && typeof window.changeLanguage === 'function')",
        timeout=10000,
    )
    page.evaluate(
        """() => {
            Object.defineProperty(window, 'opener', {
                configurable: true,
                value: {
                    closed: false,
                    mmdManager: {
                        expression: {
                            getMorphNames: () => ['blink', 'まばたき'],
                            _clearEmotionMorphs() {},
                            setMorphWeight: () => false,
                        },
                    },
                },
            });
        }"""
    )
    page.locator("#model-singleselect .singleselect-header").click()
    page.locator('.singleselect-item[data-value="星光歌姬"]').click()
    page.wait_for_selector(".preview-empty", timeout=10000)
    page.evaluate("async () => { await window.changeLanguage('en'); }")
    page.wait_for_function(
        "(expected) => document.querySelector('.preview-empty')?.textContent === expected",
        arg=en_locale["mmdEmotionManager"]["noMorphsFound"],
        timeout=10000,
    )


@pytest.mark.frontend
@pytest.mark.parametrize("page_key", ["live2d", "vrm", "mmd"])
def test_emotion_mgrs_empty_model_list_survives_localechange(page: Page, page_key: str) -> None:
    """Refreshing locale via window.changeLanguage when the model list is empty must keep localized noModelsFound across all three managers."""
    spec = PAGE_SPECS[page_key]
    i18n_section = (
        "emotionManager"
        if page_key == "live2d"
        else ("vrmEmotionManager" if page_key == "vrm" else "mmdEmotionManager")
    )
    empty_api = (
        "/api/live2d/models"
        if page_key == "live2d"
        else ("/api/model/vrm/models" if page_key == "vrm" else "/api/model/mmd/models")
    )
    empty_payload = [] if page_key == "live2d" else {"success": True, "models": []}
    rendered_html = TEMPLATES.get_template(spec["template"]).render(static_asset_version="test")

    def route_handler(route) -> None:
        url = route.request.url
        parsed = urlparse(url)
        path = parsed.path
        if path == spec["path"]:
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=rendered_html)
            return
        if path == empty_api:
            route.fulfill(status=200, content_type="application/json", body=json.dumps(empty_payload))
            return
        if path.startswith("/static/"):
            file_path = ROOT / path.lstrip("/")
            if file_path.is_file():
                ctype, _ = mimetypes.guess_type(str(file_path))
                route.fulfill(status=200, content_type=ctype or "application/octet-stream", body=file_path.read_bytes())
                return
            route.fulfill(status=404, body="not found")
            return
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"success": True}))

    page.add_init_script(
        """
        localStorage.setItem('neko-dark-mode', 'false');
        localStorage.setItem('i18nextLng', 'zh-CN');
        localStorage.setItem('neko_tutorial_emotion_manager', 'true');
        """
    )
    page.route("**/*", route_handler)
    page.goto(f"http://neko.test{spec['path']}", wait_until="domcontentloaded")
    page.wait_for_function(
        "() => Boolean(window.i18next && window.i18next.isInitialized && typeof window.changeLanguage === 'function')",
        timeout=10000,
    )

    zh_locale = json.loads((ROOT / "static" / "locales" / "zh-CN.json").read_text(encoding="utf-8"))
    en_locale = json.loads((ROOT / "static" / "locales" / "en.json").read_text(encoding="utf-8"))
    expected_zh_no_models = zh_locale[i18n_section]["noModelsFound"]
    expected_no_models = en_locale[i18n_section]["noModelsFound"]
    forbidden_select = en_locale[i18n_section]["pleaseSelectModel"]

    page.wait_for_function(
        """(expected) => (
            document.querySelector('#model-singleselect .selected-text')?.textContent === expected
            && document.querySelector('.emotion-empty-hint')?.textContent === expected
        )""",
        arg=expected_zh_no_models,
        timeout=10000,
    )

    # Switch language via production window.changeLanguage so i18n-i18next.js itself emits localechange.
    page.evaluate("async () => { await window.changeLanguage('en'); }")
    page.wait_for_function(
        """(expected) => (
            document.querySelector('#model-select option')?.textContent === expected
            && document.querySelector('#model-singleselect .selected-text')?.textContent === expected
            && document.querySelector('.emotion-empty-hint')?.textContent === expected
        )""",
        arg=expected_no_models,
        timeout=10000,
    )
    texts = page.evaluate(
        """() => ({
            selectOpt: document.querySelector('#model-select option')?.textContent || '',
            singleselect: document.querySelector('#model-singleselect .selected-text')?.textContent || '',
            emptyHint: document.querySelector('.emotion-empty-hint')?.textContent || '',
            statusDisplay: document.getElementById('status-message')?.style.display || '',
            statusText: document.getElementById('status-message')?.textContent || '',
        })"""
    )
    assert texts["selectOpt"] == expected_no_models, texts
    assert texts["singleselect"] == expected_no_models, texts
    assert texts["emptyHint"] == expected_no_models, texts
    assert texts["singleselect"] != forbidden_select
    if texts["statusDisplay"] != "none":
        assert texts["statusText"] == expected_no_models, texts


@pytest.mark.frontend
@pytest.mark.parametrize("page_key", ["live2d", "vrm", "mmd"])
def test_emotion_mgrs_dropdown_clamps_top_bound_when_scrolled_in_short_viewport(page: Page, page_key: str) -> None:
    """When the page header scrolls above y=0 in a short viewport, dropdown placement must clamp topBound to 0 instead of opening off-screen above."""
    _mount_emotion_page(page, page_key, theme="light", viewport=(760, 240), select_first_model=True, settle_ms=80)
    # Allow document scrolling so the page header scrolls well above y=0 while the last card trigger sits near y=25px.
    last_trigger = page.locator(".emotion-section").last.locator(".multiselect-header").last
    scroll_info = page.evaluate(
        """() => {
            document.documentElement.style.overflow = 'auto';
            document.body.style.overflow = 'auto';
            document.body.style.height = 'auto';
            const container = document.querySelector('.container');
            container.style.overflow = 'visible';
            container.style.height = 'auto';
            const content = document.querySelector('.container-content');
            content.style.overflow = 'visible';
            content.style.paddingBottom = '260px';
            const header = document.querySelector('.nk-page-header');
            const sections = document.querySelectorAll('.emotion-section');
            const lastMsList = sections[sections.length - 1].querySelectorAll('.custom-multiselect');
            const trigger = lastMsList[lastMsList.length - 1].querySelector('.multiselect-header');
            const scrollTarget = Math.max(0, window.scrollY + trigger.getBoundingClientRect().top - 25);
            window.scrollTo(0, scrollTarget);
            const hRect = header.getBoundingClientRect();
            const tRect = trigger.getBoundingClientRect();
            return {
                headerBottom: Math.round(hRect.bottom),
                triggerTop: Math.round(tRect.top),
                triggerBottom: Math.round(tRect.bottom),
            };
        }"""
    )
    assert scroll_info["headerBottom"] < 0, scroll_info
    assert 0 <= scroll_info["triggerTop"] <= 80, scroll_info
    last_trigger.click()
    placement = page.evaluate(
        """() => {
            const active = document.querySelector('.custom-multiselect.active');
            const menu = active.querySelector('.multiselect-options');
            const header = document.querySelector('.nk-page-header');
            const menuRect = menu.getBoundingClientRect();
            return {
                headerBottom: Math.round(header.getBoundingClientRect().bottom),
                isOpenDown: active.classList.contains('open-down'),
                menuTop: Math.round(menuRect.top),
                menuBottom: Math.round(menuRect.bottom),
            };
        }"""
    )
    assert placement["headerBottom"] < 0, placement
    assert placement["isOpenDown"] is True, placement
    assert placement["menuTop"] >= 0, placement


@pytest.mark.frontend
@pytest.mark.parametrize("page_key", ["live2d", "vrm", "mmd"])
def test_emotion_mgrs_keyboard_space_on_checkbox_fires_feedback_once(page: Page, page_key: str) -> None:
    """Pressing Space on a multiselect checkbox must trigger NekoUI flash/flashOff exactly once (no double fire from click + change)."""
    spec = PAGE_SPECS[page_key]
    _mount_emotion_page(page, page_key, theme="light", viewport=(1280, 820), select_first_model=True, settle_ms=80)
    ms_sel = spec["first_multiselect_selector"]
    page.locator(f"{ms_sel} .multiselect-header").click()
    page.evaluate(
        """() => {
            window.__flashCalls = 0;
            const origFlash = window.NekoUI.flash.bind(window.NekoUI);
            const origFlashOff = window.NekoUI.flashOff.bind(window.NekoUI);
            window.NekoUI.flash = (el) => { window.__flashCalls += 1; return origFlash(el); };
            window.NekoUI.flashOff = (el) => { window.__flashCalls += 1; return origFlashOff(el); };
        }"""
    )
    cb = page.locator(f"{ms_sel} .multiselect-item input[type='checkbox']").first
    was_checked = cb.is_checked()
    cb.focus()
    page.keyboard.press("Space")
    assert cb.is_checked() is (not was_checked)
    assert page.evaluate("() => window.__flashCalls") == 1

    # Clicking the row text (outside the checkbox) also toggles once and fires feedback once.
    page.evaluate("() => { window.__flashCalls = 0; }")
    page.locator(f"{ms_sel} .multiselect-item span").first.click()
    assert cb.is_checked() is was_checked
    assert page.evaluate("() => window.__flashCalls") == 1


@pytest.mark.frontend
def test_mmd_default_and_bilingual_morph_labels_are_strictly_unique(page: Page) -> None:
    """Default and bilingual MMD morph lists must render strictly unique labels across preview buttons, options, tags, and locale switches."""
    posts = _mount_emotion_page(page, "mmd", theme="light", locale="zh-CN", viewport=(1280, 820), select_first_model=False, settle_ms=80)
    page.wait_for_function(
        "() => Boolean(window.i18next && window.i18next.isInitialized && typeof window.changeLanguage === 'function')",
        timeout=10000,
    )
    # Remove opener so loadModelMorphs falls back to the built-in default morph list containing Japanese+English pairs.
    page.evaluate("() => { Object.defineProperty(window, 'opener', { configurable: true, value: null }); }")

    page.locator("#model-singleselect .singleselect-header").click()
    page.locator('.singleselect-item[data-value="花火 3.0"]').click()
    page.wait_for_selector('.preview-btn[data-morph="angry"]', timeout=10000)

    def collect_labels() -> dict:
        return page.evaluate(
            """() => {
                const preview = Array.from(document.querySelectorAll('.preview-btn')).map((btn) => ({
                    raw: btn.dataset.morph,
                    label: btn.textContent.trim(),
                }));
                const options = Array.from(
                    document.querySelectorAll('.emotion-morph-select[data-emotion="angry"] .multiselect-item')
                ).map((item) => ({
                    raw: item.querySelector('input').value,
                    label: item.querySelector('span').textContent.trim(),
                }));
                return { preview, options };
            }"""
        )

    zh_data = collect_labels()
    zh_preview_labels = [x["label"] for x in zh_data["preview"]]
    zh_option_labels = [x["label"] for x in zh_data["options"]]
    assert len(zh_preview_labels) == len(set(zh_preview_labels)), zh_data["preview"]
    assert len(zh_option_labels) == len(set(zh_option_labels)), zh_data["options"]

    by_raw = {x["raw"]: x["label"] for x in zh_data["options"]}
    assert by_raw["怒り"] != by_raw["angry"]
    assert "怒り" in by_raw["怒り"] and "angry" in by_raw["angry"]
    assert by_raw["悲しい"] != by_raw["sad"]
    assert by_raw["驚き"] != by_raw["surprised"]
    assert by_raw["恐怖"] != by_raw["fear"]
    assert by_raw["まばたき"] != by_raw["blink"]
    # Non-colliding morphs stay concise without redundant raw suffix.
    assert by_raw["笑い"] == "大笑"

    # Select both Japanese and English angry morphs: tags stay distinct while POST sends exact raw names.
    page.evaluate(
        """() => {
            const ms = document.querySelector('.emotion-morph-select[data-emotion="angry"]');
            ms.querySelectorAll('input').forEach((cb) => {
                const want = cb.value === '怒り' || cb.value === 'angry';
                if (cb.checked !== want) cb.click();
            });
        }"""
    )
    angry_tags = page.locator('.emotion-morph-select[data-emotion="angry"] .selected-tag').all_inner_texts()
    assert len(angry_tags) == 2 and len(set(angry_tags)) == 2, angry_tags
    page.evaluate("() => { const s = document.getElementById('status-message'); s.className = 'status-message'; s.style.display = 'none'; }")
    page.locator("#save-btn").click()
    page.wait_for_function("() => document.getElementById('status-message').classList.contains('status-success')", timeout=5000)
    assert set(posts[-1]["body"]["mapping"]["angry"]) == {"怒り", "angry"}

    # Switching locale to en and ja preserves strict uniqueness and re-localizes labels.
    for lang in ("en", "ja"):
        page.evaluate("(lng) => window.changeLanguage(lng)", lang)
        page.wait_for_function("(lng) => window.i18next.language === lng", arg=lang, timeout=10000)
        loc_data = collect_labels()
        p_labels = [x["label"] for x in loc_data["preview"]]
        o_labels = [x["label"] for x in loc_data["options"]]
        assert len(p_labels) == len(set(p_labels)), (lang, loc_data["preview"])
        assert len(o_labels) == len(set(o_labels)), (lang, loc_data["options"])

    # Real opener exposing neutral + katakana neutral also disambiguates cleanly.
    page.evaluate(
        """() => {
            Object.defineProperty(window, 'opener', {
                configurable: true,
                value: {
                    closed: false,
                    mmdManager: {
                        expression: {
                            getMorphNames: () => ['neutral', 'ニュートラル', '怒り', 'angry'],
                            _clearEmotionMorphs() {},
                            setMorphWeight: () => true,
                        },
                    },
                },
            });
        }"""
    )
    page.evaluate("() => window.changeLanguage('zh-CN')")
    page.wait_for_function("() => window.i18next.language === 'zh-CN'", timeout=10000)
    page.locator("#model-singleselect .singleselect-header").click()
    page.locator('.singleselect-item[data-value="星光歌姬"]').click()
    page.wait_for_selector('.preview-btn[data-morph="ニュートラル"]', timeout=10000)
    bilingual = collect_labels()["preview"]
    bilingual_labels = [x["label"] for x in bilingual]
    assert len(bilingual_labels) == len(set(bilingual_labels)), bilingual


@pytest.mark.frontend
def test_vrm_colliding_expression_labels_are_disambiguated(page: Page) -> None:
    """VRM expression candidates that map to the same localized label must disambiguate symmetrically with MMD."""
    posts = _mount_emotion_page(page, "vrm", theme="light", locale="zh-CN", viewport=(1280, 820), select_first_model=False, settle_ms=80)
    page.evaluate(
        """() => {
            window.__vrmPreviewCalls = [];
            const exprs = ['happy', 'Happy', 'sad'];
            const src = {
                request: (info) => ({ state: 'ready', modelUrl: info.url, loadToken: 9, expressions: exprs }),
                isCurrent: (cap) => Boolean(cap && cap.loadToken === 9),
                preview: (cap, name) => { window.__vrmPreviewCalls.push(name); return true; },
            };
            Object.defineProperty(window, 'opener', {
                configurable: true,
                value: { closed: false, VRMEmotionSource: src },
            });
        }"""
    )
    page.locator("#model-singleselect .singleselect-header").click()
    page.locator('.singleselect-item[data-value="星辉小猫"]').click()
    page.wait_for_selector('.preview-btn[data-expression="Happy"]', timeout=10000)

    preview = page.evaluate(
        """() => Array.from(document.querySelectorAll('.preview-btn')).map((b) => ({
            raw: b.dataset.expression,
            label: b.textContent.trim(),
        }))"""
    )
    labels = [x["label"] for x in preview]
    assert len(labels) == len(set(labels)), preview
    by_raw = {x["raw"]: x["label"] for x in preview}
    assert by_raw["happy"] != by_raw["Happy"]
    assert by_raw["sad"] == "悲伤"

    page.locator('.preview-btn[data-expression="Happy"]').click()
    assert page.evaluate("() => window.__vrmPreviewCalls") == ["Happy"]
    page.evaluate("() => { const s = document.getElementById('status-message'); s.className = 'status-message'; s.style.display = 'none'; }")
    page.locator("#save-btn").click()
    page.wait_for_function("() => document.getElementById('status-message').classList.contains('status-success')", timeout=5000)
    assert len(posts) == 1


@pytest.mark.frontend
def test_mmd_reset_waits_for_mapping_load_and_pagehide_resets_active_preview(page: Page) -> None:
    """MMD reset button must stay disabled until mapping load completes, and pagehide must reset any active preview morph."""
    _mount_emotion_page(page, "mmd", theme="light", viewport=(760, 520), select_first_model=False, settle_ms=80)
    page.evaluate(
        """() => {
            const weights = { custom_alpha: 0, smile: 0 };
            Object.defineProperty(window, 'opener', {
                configurable: true,
                value: {
                    closed: false,
                    mmdManager: {
                        expression: {
                            _clearEmotionMorphs() { weights.smile = 0; },
                            setMorphWeight(name, val) { weights[name] = val; return true; },
                            getMorphNames() { return ['smile', 'custom_alpha']; },
                        },
                    },
                },
            });
            window.__testMorphWeights = weights;
            const origFetch = window.fetch.bind(window);
            window.__mappingDeferred = null;
            window.__mappingMode = 'defer';
            window.fetch = (url, init) => {
                if (String(url).includes('/api/model/mmd/emotion_mapping')) {
                    if (window.__mappingMode === 'fail') {
                        return Promise.resolve({ ok: false, status: 500, json: async () => ({ success: false }) });
                    }
                    return new Promise((resolve) => {
                        window.__mappingDeferred = () => resolve({
                            ok: true,
                            status: 200,
                            json: async () => ({ success: true, mapping: { happy: ['custom_alpha'] } }),
                        });
                    });
                }
                return origFetch(url, init);
            };
        }"""
    )

    page.locator("#model-singleselect .singleselect-header").click()
    page.locator('.singleselect-item[data-value="花火 3.0"]').click()
    page.wait_for_selector('.preview-btn[data-morph="custom_alpha"]', timeout=10000)

    # While mapping request is still pending, BOTH save and reset buttons must stay disabled.
    assert page.locator("#save-btn").is_disabled()
    assert page.locator("#reset-btn").is_disabled()

    # Resolve mapping load -> both save and reset unlock together.
    page.evaluate("() => window.__mappingDeferred()")
    page.wait_for_function("() => !document.getElementById('save-btn').disabled && !document.getElementById('reset-btn').disabled", timeout=5000)

    # Failed mapping load keeps BOTH save and reset disabled.
    page.evaluate("() => { window.__mappingMode = 'fail'; }")
    page.locator("#model-singleselect .singleselect-header").click()
    page.locator('.singleselect-item[data-value="星光歌姬"]').click()
    page.wait_for_function("() => document.getElementById('status-message').classList.contains('status-error')", timeout=5000)
    assert page.locator("#save-btn").is_disabled()
    assert page.locator("#reset-btn").is_disabled()

    # Start previewing custom_alpha and fire pagehide before the 3s timer expires -> morph resets to 0 immediately.
    btn = page.locator('.preview-btn[data-morph="custom_alpha"]')
    btn.click()
    assert page.evaluate("() => window.__testMorphWeights.custom_alpha") == 1.0
    assert btn.evaluate("el => el.classList.contains('playing')") is True

    page.evaluate("() => window.dispatchEvent(new Event('pagehide'))")
    assert page.evaluate("() => window.__testMorphWeights.custom_alpha") == 0
    assert btn.evaluate("el => ({ playing: el.classList.contains('playing'), pressed: el.getAttribute('aria-pressed') })") == {
        "playing": False,
        "pressed": "false",
    }


@pytest.mark.frontend
def test_live2d_asset_summary_waits_for_mapping_and_selection_survives_localechange(page: Page) -> None:
    """Live2D asset summary must stay hidden when mapping fails, and selected model/tags/status must survive localechange."""
    _mount_emotion_page(page, "live2d", theme="light", locale="zh-CN", viewport=(1280, 820), select_first_model=False, settle_ms=80)
    page.wait_for_function(
        "() => Boolean(window.i18next && window.i18next.isInitialized && typeof window.changeLanguage === 'function')",
        timeout=10000,
    )

    # 1. When model_files succeeds but emotion_mapping fails, asset summary must remain hidden.
    page.evaluate(
        """() => {
            window.__origFetch = window.fetch.bind(window);
            window.fetch = (url, init) => {
                if (String(url).includes('/api/live2d/emotion_mapping/')) {
                    return Promise.resolve({
                        ok: false,
                        status: 500,
                        statusText: 'Internal Server Error',
                        json: async () => ({ success: false }),
                    });
                }
                return window.__origFetch(url, init);
            };
        }"""
    )
    page.locator("#model-singleselect .singleselect-header").click()
    page.locator('.singleselect-item[data-value="桃子猫"]').click()
    page.wait_for_function("() => document.getElementById('status-message').classList.contains('status-error')", timeout=5000)
    zh_locale = json.loads((ROOT / "static" / "locales" / "zh-CN.json").read_text(encoding="utf-8"))
    en_locale = json.loads((ROOT / "static" / "locales" / "en.json").read_text(encoding="utf-8"))
    assert page.evaluate("() => document.getElementById('live2d-asset-summary').hidden") is True
    assert page.evaluate("() => getComputedStyle(document.getElementById('emotion-config')).display") == "none"
    assert page.evaluate("() => document.querySelector('.emotion-empty-hint')?.textContent") == zh_locale["emotionManager"]["loadModelFilesFailed"]
    assert page.locator("#save-btn").is_disabled()
    assert page.locator("#reset-btn").is_disabled()

    # 2. Restore fetch, select model normally, then switch language -> selected model, selected tags, empty headers, and status update cleanly.
    page.evaluate("() => { window.fetch = window.__origFetch; }")
    page.locator("#model-singleselect .singleselect-header").click()
    page.locator('.singleselect-item[data-value="晴空少女"]').click()
    page.wait_for_function("() => getComputedStyle(document.getElementById('emotion-config')).display !== 'none'", timeout=5000)
    assert page.evaluate("() => document.getElementById('live2d-asset-summary').hidden") is False

    page.evaluate("async () => { await window.changeLanguage('en'); }")
    page.wait_for_function(
        "(expected) => document.querySelector('.emotion-motion-select[data-emotion=\"neutral\"] .selected-text')?.textContent === expected",
        arg=en_locale["emotionManager"]["selectMotion"],
        timeout=10000,
    )
    after = page.evaluate(
        """() => ({
            modelLabel: document.querySelector('#model-singleselect .selected-text')?.textContent || '',
            happyMotionTags: Array.from(
                document.querySelectorAll('.emotion-motion-select[data-emotion="happy"] .selected-tag')
            ).map((el) => el.textContent),
            neutralMotionPlaceholder: document.querySelector('.emotion-motion-select[data-emotion="neutral"] .selected-text')?.textContent || '',
            idleExprPlaceholder: document.querySelector('.emotion-expression-select[data-emotion="Idle"] .selected-text')?.textContent || '',
            statusDisplay: document.getElementById('status-message')?.style.display || '',
            statusText: document.getElementById('status-message')?.textContent || '',
        })"""
    )
    assert after["modelLabel"] == "晴空少女", after
    assert after["happyMotionTags"] == ["开心挥手", "欢呼跳跃"], after
    assert after["neutralMotionPlaceholder"] == en_locale["emotionManager"]["selectMotion"], after
    assert after["idleExprPlaceholder"] == en_locale["emotionManager"]["selectExpression"], after
    if after["statusDisplay"] != "none":
        assert after["statusText"] == en_locale["emotionManager"]["configLoadSuccess"], after


@pytest.mark.frontend
def test_vrm_localechange_updates_load_state_panel_and_status_message(page: Page) -> None:
    """Switching locale on VRM emotion manager must re-translate both #emotion-load-state message and visible #status-message."""
    en_locale = json.loads((ROOT / "static" / "locales" / "en.json").read_text(encoding="utf-8"))

    # 1. Loading state panel updates its localized message on localechange.
    _mount_emotion_page(page, "vrm", theme="light", locale="zh-CN", viewport=(1280, 820), vrm_source_state="loading", settle_ms=80)
    page.wait_for_function(
        "() => Boolean(window.i18next && window.i18next.isInitialized && typeof window.changeLanguage === 'function')",
        timeout=10000,
    )
    page.evaluate("async () => { await window.changeLanguage('en'); }")
    page.wait_for_function(
        "(expected) => document.getElementById('emotion-load-message')?.textContent === expected",
        arg=en_locale["vrmEmotionManager"]["waitingForModel"],
        timeout=10000,
    )

    # 2. Ready state status bar updates its localized message on localechange (isolated browser context).
    ready_ctx = page.context.browser.new_context(viewport={"width": 1280, "height": 820})
    try:
        ready_page = ready_ctx.new_page()
        _mount_emotion_page(ready_page, "vrm", theme="light", locale="zh-CN", viewport=(1280, 820), vrm_source_state="ready", settle_ms=40)
        ready_page.wait_for_function(
            "() => Boolean(window.i18next && window.i18next.isInitialized && typeof window.changeLanguage === 'function')",
            timeout=10000,
        )
        ready_page.evaluate("async () => { await window.changeLanguage('en'); }")
        ready_page.wait_for_function(
            "(expected) => document.getElementById('status-message')?.textContent === expected",
            arg=en_locale["vrmEmotionManager"]["expressionsLoadedFromModel"],
            timeout=10000,
        )
    finally:
        ready_ctx.close()


@pytest.mark.frontend
def test_emotion_mgrs_forced_colors_preserves_multiselect_plus_glyph(page: Page) -> None:
    """In forced-colors mode, selected multiselect headers must render a visible '+' glyph without relying on stripped CSS gradients."""
    page.emulate_media(forced_colors="active")
    _mount_emotion_page(page, "mmd", theme="light", viewport=(1280, 820), select_first_model=True, settle_ms=80)
    after_styles = page.evaluate(
        """() => {
            const selectedHeader = document.querySelector('.multiselect-header:has(.selected-tag)');
            const plus = selectedHeader.querySelector('.multiselect-plus');
            const cs = getComputedStyle(plus);
            const icon = plus.querySelector('svg[data-nk-icon="plus"]');
            const iconRect = icon ? icon.getBoundingClientRect() : null;
            const iconCs = icon ? getComputedStyle(icon) : null;
            return {
                hasIcon: Boolean(icon && icon.querySelector('path')),
                iconWidth: iconRect ? iconRect.width : 0,
                iconStroke: iconCs ? iconCs.stroke : '',
                borderWidth: cs.borderTopWidth,
                bgImage: cs.backgroundImage,
            };
        }"""
    )
    # The '+' is a currentColor-stroked registry svg, which survives forced-colors (no stripped gradients).
    assert after_styles["hasIcon"], after_styles
    assert after_styles["iconWidth"] >= 12, after_styles
    assert after_styles["iconStroke"] not in ("", "none"), after_styles
    assert after_styles["borderWidth"] == "1px", after_styles
    assert after_styles["bgImage"] == "none", after_styles


@pytest.mark.frontend
@pytest.mark.parametrize("page_key", ["live2d", "vrm", "mmd"])
def test_emotion_mgrs_empty_hint_shows_loading_until_model_list_resolves_and_survives_localechange(
    page: Page, page_key: str
) -> None:
    """While the model-list request is pending, the empty hint must display common.loading across init and localechange, then switch to pleaseSelectModel once resolved."""
    spec = PAGE_SPECS[page_key]
    models_url = {
        "live2d": "/api/live2d/models",
        "vrm": "/api/model/vrm/models",
        "mmd": "/api/model/mmd/models",
    }[page_key]
    i18n_section = {
        "live2d": "emotionManager",
        "vrm": "vrmEmotionManager",
        "mmd": "mmdEmotionManager",
    }[page_key]
    models_payload = {
        "live2d": [{"name": "mao_pro", "source": "builtin"}],
        "vrm": {"success": True, "models": [{"name": "vrm_stellar", "path": "/static/vrm/vrm_stellar.vrm"}]},
        "mmd": {"success": True, "models": [{"name": "mmd_stellar", "path": "/static/mmd/mmd_stellar.pmx"}]},
    }[page_key]
    html = TEMPLATES.get_template(spec["template"]).render(static_asset_version="stellar-loading-hint")

    def route_handler(route) -> None:
        path = urlparse(route.request.url).path
        if path == spec["path"]:
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
            return
        if path == models_url:
            route.fulfill(status=200, content_type="application/json", body=json.dumps(models_payload))
            return
        if path.startswith("/static/"):
            file_path = ROOT / path.lstrip("/")
            if file_path.is_file():
                ctype, _ = mimetypes.guess_type(str(file_path))
                route.fulfill(status=200, content_type=ctype or "application/octet-stream", body=file_path.read_bytes())
                return
            route.fulfill(status=404, body="not found")
            return
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"success": True}))

    page.add_init_script(
        f"""
        localStorage.setItem('neko-dark-mode', 'false');
        localStorage.setItem('i18nextLng', 'zh-CN');
        localStorage.setItem('neko_tutorial_emotion_manager', 'true');
        (() => {{
            const origFetch = window.fetch.bind(window);
            window.__modelsFetchStarted = false;
            window.__resolveModelsFetch = null;
            window.fetch = (input, init) => {{
                const url = typeof input === 'string' ? input : (input && input.url) || '';
                if (url.endsWith({json.dumps(models_url)})) {{
                    window.__modelsFetchStarted = true;
                    return new Promise((resolve, reject) => {{
                        window.__resolveModelsFetch = () => origFetch(input, init).then(resolve, reject);
                    }});
                }}
                return origFetch(input, init);
            }};
        }})();
        """
    )
    page.route("**/*", route_handler)
    page.goto(f"http://neko.test{spec['path']}", wait_until="domcontentloaded")
    page.wait_for_function(
        "() => Boolean(window.__modelsFetchStarted && window.i18next && window.i18next.isInitialized && typeof window.changeLanguage === 'function')",
        timeout=10000,
    )

    zh_locale = json.loads((ROOT / "static" / "locales" / "zh-CN.json").read_text(encoding="utf-8"))
    en_locale = json.loads((ROOT / "static" / "locales" / "en.json").read_text(encoding="utf-8"))
    zh_loading = zh_locale["common"]["loading"]
    en_loading = en_locale["common"]["loading"]
    en_select = en_locale[i18n_section]["pleaseSelectModel"]

    page.wait_for_function(
        """(expected) => (
            document.querySelector('.emotion-empty-hint')?.textContent === expected
            && document.querySelector('#model-singleselect .selected-text')?.textContent === expected
        )""",
        arg=zh_loading,
        timeout=5000,
    )
    assert page.evaluate("() => document.querySelector('.emotion-empty-hint')?.getAttribute('data-i18n')") == "common.loading"

    # Switch language while model-list fetch is still pending -> must re-translate as common.loading.
    page.evaluate("async () => { await window.changeLanguage('en'); }")
    page.wait_for_function(
        """(expected) => (
            document.querySelector('.emotion-empty-hint')?.textContent === expected
            && document.querySelector('#model-singleselect .selected-text')?.textContent === expected
        )""",
        arg=en_loading,
        timeout=5000,
    )

    # Release model-list fetch -> must transition to pleaseSelectModel in English and sync data-i18n attributes.
    page.evaluate("() => window.__resolveModelsFetch()")
    page.wait_for_function(
        """(expected) => (
            document.querySelector('.emotion-empty-hint')?.textContent === expected
            && document.querySelector('#model-singleselect .selected-text')?.textContent === expected
        )""",
        arg=en_select,
        timeout=5000,
    )
    expected_select_key = f"{i18n_section}.pleaseSelectModel"
    i18n_attrs = page.evaluate(
        """() => ({
            hintKey: document.querySelector('.emotion-empty-hint')?.getAttribute('data-i18n'),
            singleKey: document.querySelector('#model-singleselect .selected-text')?.getAttribute('data-i18n'),
            optionKey: document.querySelector('#model-select option')?.getAttribute('data-i18n'),
        })"""
    )
    assert i18n_attrs == {
        "hintKey": expected_select_key,
        "singleKey": expected_select_key,
        "optionKey": expected_select_key,
    }, i18n_attrs

    # A late DOMContentLoaded updatePageTranslations() pass without localechange must NOT revert to common.loading.
    after_late_translate = page.evaluate(
        """() => {
            if (typeof window.updatePageTranslations === 'function') {
                window.updatePageTranslations();
            }
            return {
                hint: document.querySelector('.emotion-empty-hint')?.textContent,
                single: document.querySelector('#model-singleselect .selected-text')?.textContent,
                option: document.querySelector('#model-select option')?.textContent,
            };
        }"""
    )
    assert after_late_translate == {"hint": en_select, "single": en_select, "option": en_select}, after_late_translate

    # Selecting a model must strip data-i18n from the selector label so late translation passes keep the model name.
    expected_model_name = {"live2d": "mao_pro", "vrm": "vrm_stellar", "mmd": "mmd_stellar"}[page_key]
    page.locator("#model-singleselect .singleselect-header").click()
    page.locator("#model-singleselect-options .singleselect-item").first.click()
    after_select_translate = page.evaluate(
        """() => {
            const label = document.querySelector('#model-singleselect .selected-text');
            if (typeof window.updatePageTranslations === 'function') {
                window.updatePageTranslations();
            }
            return {
                hasDataI18n: label ? label.hasAttribute('data-i18n') : null,
                text: label ? label.textContent : null,
            };
        }"""
    )
    assert after_select_translate == {"hasDataI18n": False, "text": expected_model_name}, after_select_translate

