"""Stellar Window (Qingchuang & Xinghui + Anti-Flat) contract tests for:
  - /character_card_manager (templates/character_card_manager.html + personality onboarding overlay)

Zero-backend Playwright tests mounting the real Jinja template + real static assets
with mocked API responses. Verifies:
  1. Qingchuang (light), Xinghui (dark), and Blackgold three-state theme fidelity
  2. Typography within the 7-step scale (12/13/15/17/22/30/42px), allowed fonts, maxWeight <= 500
  3. Zero cross-theme warm-amber/legacy-purple palette bleed across visible elements and pseudo-elements (semantic tokens such as --nk-danger/--nk-dot-ok/--nk-pink remain allowed)
  4. Compact gallery grid density, relocated API Key shortcut, simplified toolbar copy,
     grouped anti-flat edit panel with collapsible advanced settings, and streamlined onboarding header
"""

from __future__ import annotations

import base64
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

# 1x1 transparent PNG for mocked card-face / preview images without 404 noise.
TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)

MOCK_CHARACTERS = {
    "主人": {
        "档案名": "旅人",
        "昵称": "阿明",
        "爱好": "摄影、咖啡与深夜散步",
    },
    "猫娘": {
        "小葵": {
            "档案名": "小葵",
            "昵称": "小葵",
            "性别": "女",
            "性格": "温柔明快、好奇心强，喜欢晴天窗边的微风与热茶。",
            "voice_id": "voice-stellar-1",
            "model_type": "live2d",
            "live2d": "mao_pro",
            "_reserved": {
                "persona_prompt_version": "v2",
            },
        },
        "星野": {
            "档案名": "星野",
            "昵称": "星野",
            "性别": "女",
            "性格": "沉静克制、观察入微，擅长夜间观星与记录琐碎小事。",
            "voice_id": "voice-stellar-2",
            "model_type": "vrm",
        },
        "清夏": {
            "档案名": "清夏",
            "昵称": "清夏",
            "性别": "女",
            "性格": "爽朗利落、行动力十足，擅长在雨后带你逛旧书店。",
            "voice_id": "voice-stellar-1",
            "model_type": "live2d",
        },
        "铃兰": {
            "档案名": "铃兰",
            "昵称": "铃兰",
            "性别": "女",
            "性格": "安静细腻、记性很好，总在桌面留一张温柔小纸条。",
            "voice_id": "voice-stellar-2",
            "model_type": "live2d",
        },
        "月见": {
            "档案名": "月见",
            "昵称": "月见",
            "性别": "女",
            "性格": "略带慵懒的小傲娇，嘴上嫌弃却总默默帮着整理桌面。",
            "voice_id": "",
            "model_type": "vrm",
        },
        "白露": {
            "档案名": "白露",
            "昵称": "白露",
            "性别": "女",
            "性格": "说话轻柔慢半拍，喜欢折纸和雨后的青草味。",
            "voice_id": "",
            "model_type": "live2d",
        },
    },
    "current_lanlan": "小葵",
}

MOCK_VOICES = {
    "voices": {
        "voice-stellar-1": {
            "prefix": "xiaokui",
            "provider": "cosyvoice",
            "source": "clone",
            "voice_id": "voice-stellar-1",
        },
        "voice-stellar-2": {
            "prefix": "xingye",
            "provider": "minimax",
            "source": "design",
            "voice_id": "voice-stellar-2",
        },
    },
    "free_voices": {},
    "native_voices": {},
}

MOCK_PERSONA_PRESETS = {
    "success": True,
    "presets": [
        {
            "preset_id": "natural_chat",
            "display_tier": "featured",
            "display_name": "自然随性",
            "summary_fallback": "轻松自然的日常口吻，不端架子。",
            "preview_line": "今天外头风挺舒服的，要不要一起歇会儿？",
            "profile": {
                "性格原型": "自然随性",
                "性格": "松弛自然、接话利落。",
                "口癖": "嗯哼、说起来",
                "爱好": "散步、听雨",
                "雷点": "说教、敷衍",
            },
        },
        {
            "preset_id": "caring_assistant",
            "display_tier": "featured",
            "display_name": "沉稳贴心",
            "summary_fallback": "话不多但句句稳妥，记挂你的节奏。",
            "preview_line": "手头忙完这一段就喝口水吧，剩下的我帮你看着。",
            "profile": {
                "性格原型": "沉稳贴心",
                "性格": "温和克制、靠谱稳重。",
                "口癖": "先不急、交给我",
                "爱好": "整理清单、泡茶",
                "雷点": "熬夜硬撑",
            },
        },
        {
            "preset_id": "empathetic_older_sister",
            "display_tier": "standard",
            "display_name": "温柔大姐姐",
            "summary_fallback": "从容接住情绪，稳稳陪在你身边。",
            "preview_line": "累了就靠过来歇一会儿，天塌下来也有我在呢。",
            "profile": {
                "性格原型": "温柔大姐姐",
                "性格": "从容温柔、包容坚定。",
                "口癖": "乖啦、别急",
                "爱好": "烘焙、听黑胶",
                "雷点": "委屈自己",
            },
        },
        {
            "preset_id": "classic_genki",
            "display_tier": "standard",
            "display_name": "元气直球",
            "summary_fallback": "阳光直率，像晴天午后照进窗里的光。",
            "preview_line": "哇你终于回来啦喵！快来看看我新发现的好玩意儿！",
            "profile": {
                "性格原型": "元气直球",
                "性格": "明朗欢快、直来直去。",
                "口癖": "超棒、快看快看",
                "爱好": "晒太阳、逛市集",
                "雷点": "冷场太久",
            },
        },
        {
            "preset_id": "elegant_butler",
            "display_tier": "collapsed",
            "display_name": "优雅执事",
            "summary_fallback": "礼数周全、言辞优雅，暗藏专属纵容。",
            "preview_line": "红茶已为您温好，接下来的行程随时听候吩咐。",
            "profile": {
                "性格原型": "优雅执事",
                "性格": "从容优雅、细致周到。",
                "口癖": "乐意效劳",
                "爱好": "礼仪、古典乐",
                "雷点": "粗鲁失礼",
            },
        },
    ],
}

MOCK_SUBSCRIPTIONS = {
    "success": True,
    "items": [
        {
            "publishedFileId": "3300112233",
            "title": "晴空小葵 · Live2D 礼服版",
            "author": "StarlightCraft",
            "timeAdded": 1733500000,
            "timeUpdated": 1733600000,
            "fileSize": 18432000,
            "previewUrl": "/static/icons/default_character_card.png",
            "state": {"installed": True, "subscribed": True},
            "voiceReferenceAvailable": True,
            "voiceReferenceDisplayName": "小葵柔和中文",
        },
        {
            "publishedFileId": "3300445566",
            "title": "星辉天文台 · VRM 造型包",
            "author": "NightOwlLab",
            "timeAdded": 1733400000,
            "timeUpdated": 1733550000,
            "fileSize": 25600000,
            "previewUrl": "/static/icons/default_character_card.png",
            "state": {"needsUpdate": True, "subscribed": True},
            "voiceReferenceAvailable": False,
        },
    ],
}


def _fulfill_static(route, path: str) -> bool:
    if not path.startswith("/static/"):
        return False
    rel = path.removeprefix("/static/")
    file_path = (ROOT / "static" / rel).resolve()
    static_root = (ROOT / "static").resolve()
    if static_root not in file_path.parents and file_path != static_root:
        route.fulfill(status=403, body="forbidden")
        return True
    if not file_path.is_file():
        route.fulfill(status=404, body="not found")
        return True
    mime, _ = mimetypes.guess_type(str(file_path))
    if file_path.suffix == ".js":
        mime = "application/javascript; charset=utf-8"
    elif file_path.suffix == ".css":
        mime = "text/css; charset=utf-8"
    elif file_path.suffix == ".json":
        mime = "application/json; charset=utf-8"
    route.fulfill(status=200, content_type=mime or "application/octet-stream", body=file_path.read_bytes())
    return True


def _mount_character_card_manager(
    page: Page,
    *,
    theme: str = "light",
    palette: str | None = None,
    viewport: tuple[int, int] = (1280, 820),
    settle_ms: int = 200,
    api_handler=None,
) -> None:
    html = TEMPLATES.get_template("character_card_manager.html").render(static_asset_version="stellar-test")

    def route_handler(route):
        url = urlparse(route.request.url)
        path = url.path
        if path == "/character_card_manager":
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
            return
        if _fulfill_static(route, path):
            return
        if api_handler and path.startswith("/api/characters") and api_handler(route):
            return
        if path == "/api/characters":
            payload = MOCK_CHARACTERS
        elif path == "/api/characters/current_lanlan":
            payload = {"current_lanlan": "小葵"}
        elif path == "/api/characters/current_catgirl":
            payload = {"current_catgirl": "小葵", "switch_revision": 1}
        elif path == "/api/characters/character-card/list":
            payload = {"success": True, "character_cards": []}
        elif path == "/api/characters/card-faces":
            payload = {"success": True, "names": ["小葵", "星野", "清夏", "铃兰", "月见"]}
        elif path.endswith("/card-face"):
            route.fulfill(status=200, content_type="image/png", body=TINY_PNG)
            return
        elif path == "/api/characters/card-metas":
            payload = {
                "metas": {
                    "小葵": {"origin": "self", "author": "旅人"},
                    "星野": {"origin": "workshop", "author": "NightOwlLab"},
                    "清夏": {"origin": "self", "author": "旅人"},
                    "铃兰": {"origin": "import", "author": "星落"},
                    "月见": {"origin": "workshop", "author": "MoonCraft"},
                    "白露": {"origin": "import", "author": "星落"},
                }
            }
        elif path == "/api/characters/voices":
            payload = MOCK_VOICES
        elif path == "/api/characters/custom_tts_voices":
            payload = {"success": True, "voices": []}
        elif path == "/api/characters/persona-presets":
            payload = MOCK_PERSONA_PRESETS
        elif path == "/api/characters/persona-onboarding-state":
            payload = {"success": True, "status": "completed", "pending": False}
        elif path == "/api/characters/persona-reselect-current":
            payload = {"success": True, "pending": False}
        elif path.endswith("/language-preference"):
            payload = {"success": True, "language": "zh-CN"}
        elif path.endswith("/persona-prompt-version") or path.endswith("/persona-selection"):
            payload = {
                "success": True,
                "selection": {
                    "mode": "default",
                    "prompt_version": "v2",
                    "supports_v1_fallback": True,
                    "has_custom_system_prompt": False,
                },
            }
        elif path == "/api/steam/workshop/subscribed-items":
            payload = MOCK_SUBSCRIPTIONS
        elif path == "/api/config/page_config":
            payload = {"autostart_csrf_token": "stellar-csrf", "success": True}
        elif path == "/api/cloudsave/status":
            payload = {"provider_available": True, "enabled": True}
        elif path.startswith("/api/chat_sync/") or path.startswith("/api/profile_sync/"):
            payload = {"success": True, "enabled": False, "configured": False}
        elif url.hostname and url.hostname != "neko.test":
            route.abort()
            return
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
        localStorage.setItem('neko_tutorial_chara_manager', 'true');
        localStorage.setItem('neko_tutorial_steam_workshop', 'true');
        localStorage.setItem('charaCardsViewMode', 'card');
        """
    )
    page.route("**/*", route_handler)
    page.goto("http://neko.test/character_card_manager", wait_until="domcontentloaded")
    page.wait_for_function("() => !window.i18next || window.i18next.isInitialized", timeout=10000)
    page.wait_for_selector(".chara-card-item", timeout=10000)
    if palette:
        page.evaluate("(id) => window.nekoTheme && window.nekoTheme.palettes && window.nekoTheme.palettes.set(id)", palette)
    elif theme == "dark":
        page.evaluate("() => document.documentElement.setAttribute('data-theme', 'dark')")
    else:
        page.evaluate("() => document.documentElement.removeAttribute('data-theme')")
    if settle_ms > 0:
        page.wait_for_timeout(settle_ms)


def _audit_typography_and_theme(page: Page, *, theme: str, title_selector: str) -> dict:
    """Audit Stellar typography rules and guard against Qingchuang day / Xinghui dark cross-theme palette bleed.

    Semantic tokens (--nk-danger red, --nk-dot-ok green, --nk-pink accents) remain allowed; colorIssues
    specifically flags star-gold hues (30-58 deg) bleeding into day theme and sky-cyan hues (183-215 deg)
    bleeding into dark theme.
    """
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
            // Only the 3px semantic left-stripe pseudo-element on explicit warning notices may carry --nk-warn in Qingchuang day theme.
            const dayGoldExempt = (key, prop) => (
                prop === 'bg'
                && key.endsWith('::before')
                && ['character-personality-warning', 'ccm-alert--warn', 'ccm-snapshot-diff'].some((cls) => key.includes(cls))
            );

            const bodyFont = first(getComputedStyle(document.body).fontFamily);
            const titleNode = document.querySelector(titleSel);
            const titleFont = titleNode ? first(getComputedStyle(titleNode).fontFamily) : null;
            const fontIssues = [];
            const colorIssues = [];
            let maxWeight = 0;

            for (const node of [document.body, ...Array.from(document.body.querySelectorAll('*'))]) {
                if (node.tagName === 'SCRIPT' || node.tagName === 'STYLE' || node.tagName === 'LINK' || node.tagName === 'IMG' || node.tagName === 'CANVAS') continue;
                const closedDetails = node.closest('details:not([open])');
                if (closedDetails && node !== closedDetails && !node.closest('summary')) continue;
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
                            if (!isDark && dayGoldExempt(key, prop)) continue;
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
            };
        }""",
        [theme == "dark", title_selector],
    )


@pytest.mark.frontend
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_character_card_manager_stellar_tokens_and_typography(page: Page, theme: str):
    _mount_character_card_manager(page, theme=theme)
    assert page.evaluate("() => document.body.classList.contains('nk') && document.body.classList.contains('nk-standalone-page')")
    audit = _audit_typography_and_theme(page, theme=theme, title_selector=".nk-page-header__title")
    assert audit["bodyFontMatches"], audit
    assert audit["titleFontMatches"], audit
    assert audit["maxWeight"] <= 500, audit
    assert not audit["fontIssues"], audit["fontIssues"]
    assert not audit["colorIssues"], audit["colorIssues"]


@pytest.mark.frontend
def test_character_card_manager_switches_cleanly_to_blackgold_palette(page: Page):
    _mount_character_card_manager(page, theme="dark")
    xinghui_tokens = page.evaluate(
        "() => ({ sky: getComputedStyle(document.documentElement).getPropertyValue('--nk-sky-a').trim(), lit: getComputedStyle(document.documentElement).getPropertyValue('--nk-lit-a').trim() })"
    )
    page.evaluate("() => window.nekoTheme.palettes.set('blackgold')")
    page.wait_for_timeout(80)
    blackgold_tokens = page.evaluate(
        "() => ({ sky: getComputedStyle(document.documentElement).getPropertyValue('--nk-sky-a').trim(), lit: getComputedStyle(document.documentElement).getPropertyValue('--nk-lit-a').trim(), palette: document.documentElement.getAttribute('data-nk-palette') })"
    )
    assert blackgold_tokens["palette"] == "blackgold"
    assert blackgold_tokens["sky"] != xinghui_tokens["sky"]


@pytest.mark.frontend
def test_character_card_manager_compact_gallery_and_redesigned_panel(page: Page):
    _mount_character_card_manager(page, theme="light", viewport=(1280, 820))

    geom = page.evaluate(
        """() => {
            const sidebar = document.getElementById('sidebar').getBoundingClientRect();
            const main = document.querySelector('main.main-content').getBoundingClientRect();
            const guide = document.querySelector('details.sidebar-guide-note');
            const apiKeyBtn = document.getElementById('api-key-settings-btn');
            const apiKeyInToolbar = Boolean(document.querySelector('.chara-cards-toggle-bar #api-key-settings-btn'));
            const apiKeyInGuide = Boolean(guide && apiKeyBtn && guide.contains(apiKeyBtn));
            const primaryBtns = Array.from(document.querySelectorAll('#character-cards-content .chara-cards-toggle-bar .nk-btn--primary'));
            const toolbarTexts = Array.from(document.querySelectorAll('.chara-cards-toolbar-left > button')).map((el) => el.textContent.trim());
            const titleRect = document.querySelector('#character-cards-content .card-info-title-area').getBoundingClientRect();
            const toggleBarRect = document.querySelector('#character-cards-content .chara-cards-toggle-bar').getBoundingClientRect();
            const toolbarControls = Array.from(document.querySelectorAll(
                '#character-cards-content .chara-search-wrapper, '
                + '#character-cards-content .chara-cards-view-toggle, '
                + '#character-cards-content .chara-cards-toolbar-left > button'
            )).map((el) => el.getBoundingClientRect()).filter((r) => r.width > 0 && r.height > 0);
            let maxAdjacentGap = 0;
            for (let i = 1; i < toolbarControls.length; i += 1) {
                const prev = toolbarControls[i - 1];
                const next = toolbarControls[i];
                if (Math.abs(prev.top - next.top) <= 12) {
                    maxAdjacentGap = Math.max(maxAdjacentGap, next.left - prev.right);
                }
            }
            const headerSingleRow = Math.abs((titleRect.top + titleRect.height / 2) - (toggleBarRect.top + toggleBarRect.height / 2)) <= 12;
            const cards = Array.from(document.querySelectorAll('.chara-card-item'));
            const rects = cards.map((el) => el.getBoundingClientRect());
            const firstRowTop = rects.length ? rects[0].top : 0;
            const firstRowCount = rects.filter((r) => Math.abs(r.top - firstRowTop) < 4).length;
            // The current character leads the grid on a 2x2 card; the rest keep one compact size
            const leadRect = rects[0];
            const others = rects.slice(1);
            const maxCardWidth = Math.max(...others.map((r) => r.width));
            const heightSpread = Math.max(...others.map((r) => r.height)) - Math.min(...others.map((r) => r.height));
            const switchBtn = cards[1].querySelector('.switch-btn').getBoundingClientRect();
            const deleteBtn = cards[1].querySelector('.delete-btn').getBoundingClientRect();
            const toolbarBtnHeights = Array.from(
                document.querySelectorAll('#character-cards-content .chara-cards-toggle-bar .nk-btn')
            ).map((el) => el.getBoundingClientRect().height);
            const profilePhoto = document.getElementById('master-profile-photo').getBoundingClientRect();
            const profileBox = document.getElementById('master-profile-section').getBoundingClientRect();
            return {
                sidebarRight: sidebar.right,
                mainLeft: main.left,
                profilePhoto: [profilePhoto.width, profilePhoto.height],
                profileInSidebar: profileBox.left >= sidebar.left && profileBox.right <= sidebar.right && profileBox.height < 260,
                emptyPhotosInSidebar: document.querySelectorAll('#sidebar .empty-photo').length,
                guideOpen: guide ? guide.open : null,
                apiKeyInToolbar,
                apiKeyInGuide,
                primaryCount: primaryBtns.length,
                toolbarTexts,
                toolbarBtnMaxHeight: toolbarBtnHeights.length ? Math.max(...toolbarBtnHeights) : 0,
                headerSingleRow,
                maxAdjacentGap,
                cardCount: cards.length,
                leadName: cards[0].querySelector('.card-name').textContent,
                leadIsCurrent: cards[0].classList.contains('active'),
                leadButtons: cards[0].querySelectorAll('button').length,
                leadWidthDelta: leadRect.width - (maxCardWidth * 2 + 14),
                leadBottomDelta: leadRect.bottom - Math.max(...others.map((r) => r.bottom)),
                firstRowCount,
                maxCardWidth,
                heightSpread,
                firstCardTop: firstRowTop,
                switchBtnHeight: switchBtn.height,
                deleteBtnHeight: deleteBtn.height,
                dangerTrailing: Boolean(deleteBtn.left >= switchBtn.right - 2),
                overflowX: document.documentElement.scrollWidth > window.innerWidth + 1,
            };
        }"""
    )
    assert geom["sidebarRight"] <= geom["mainLeft"] + 2
    # The user's own profile rests folded in the sidebar: a round avatar, nothing left of the empty cover frame
    assert geom["profilePhoto"] == [92, 92], geom
    assert geom["profileInSidebar"] is True, geom
    assert geom["emptyPhotosInSidebar"] == 0, geom
    assert geom["guideOpen"] is False
    assert geom["apiKeyInToolbar"] is False
    assert geom["apiKeyInGuide"] is True
    assert geom["primaryCount"] == 1
    assert geom["toolbarTexts"] == ["导入角色", "从云端新建", "新增角色"]
    assert 28 <= geom["toolbarBtnMaxHeight"] <= 34, geom
    assert geom["headerSingleRow"] is True, geom
    assert geom["maxAdjacentGap"] <= 32, geom
    assert geom["cardCount"] == 6
    assert geom["leadName"] == "小葵" and geom["leadIsCurrent"] is True, geom
    assert geom["leadButtons"] == 0, geom
    assert abs(geom["leadWidthDelta"]) <= 2, geom
    assert abs(geom["leadBottomDelta"]) <= 2, geom
    assert geom["firstRowCount"] >= 4, geom
    assert geom["maxCardWidth"] <= 220, geom
    assert geom["heightSpread"] <= 2, geom
    assert geom["firstCardTop"] < 220, geom
    assert geom["switchBtnHeight"] <= 30 and geom["deleteBtnHeight"] <= 30, geom
    assert abs(geom["switchBtnHeight"] - geom["deleteBtnHeight"]) <= 1, geom
    assert geom["dangerTrailing"] is True
    assert geom["overflowX"] is False

    # Switch card -> list view and back
    page.click("#chara-view-list-btn")
    page.wait_for_selector(".chara-list-item", timeout=5000)
    assert page.locator(".chara-list-item").count() == 6
    page.click("#chara-view-card-btn")
    page.wait_for_selector(".chara-card-item", timeout=5000)

    # Open character detail edit panel and verify grouped anti-flat architecture
    page.locator(".chara-card-item").first.click()
    page.wait_for_selector(".catgirl-panel-wrapper.phase-expand", timeout=5000)
    page.wait_for_timeout(150)

    panel_audit = _audit_typography_and_theme(page, theme="light", title_selector=".nk-page-header__title")
    assert panel_audit["maxWeight"] <= 500, panel_audit
    assert not panel_audit["fontIssues"], panel_audit["fontIssues"]
    assert not panel_audit["colorIssues"], panel_audit["colorIssues"]

    panel_structure = page.evaluate(
        """() => {
            const wrapper = document.querySelector('.catgirl-panel-wrapper');
            const wrapperRect = wrapper.getBoundingClientRect();
            const left = document.querySelector('.catgirl-panel-left');
            const leftRect = left.getBoundingClientRect();
            const right = document.querySelector('.catgirl-panel-right');
            const rightRect = right.getBoundingClientRect();
            const tabContent = document.querySelector('.catgirl-panel-wrapper .panel-tab-settings');
            const tabRect = tabContent.getBoundingClientRect();
            const nameplate = document.querySelector('.catgirl-panel-left #card-nameplate');
            const nameplateTitle = nameplate ? nameplate.querySelector('.card-nameplate-title') : null;
            const nameplateRenameBtn = nameplate ? nameplate.querySelector('#rename-catgirl-btn') : null;
            const titleRect = nameplateTitle ? nameplateTitle.getBoundingClientRect() : null;
            const renameRect = nameplateRenameBtn ? nameplateRenameBtn.getBoundingClientRect() : null;
            const formNameInput = document.querySelector('.catgirl-panel-wrapper form input[name="档案名"]');
            const dockedProfileRow = document.querySelector('.catgirl-panel-wrapper form .profile-row.is-docked-to-nameplate');
            const aiIcon = document.querySelector('#panel-ai-assist-catgirl-btn .ai-assist-icon');
            const aiMask = aiIcon ? (getComputedStyle(aiIcon).webkitMaskImage || getComputedStyle(aiIcon).maskImage || '') : '';
            const dossierCard = document.querySelector('.catgirl-panel-wrapper .panel-dossier-card.nk-card');
            const runtimeCard = document.querySelector('.catgirl-panel-wrapper .panel-runtime-card.nk-card');
            const advDetails = runtimeCard ? runtimeCard.querySelector('details.panel-advanced-disclosure') : null;
            const advRect = advDetails ? advDetails.getBoundingClientRect() : null;
            const styleLabel = runtimeCard ? runtimeCard.querySelector('.personality-row label') : null;
            const clearBtn = runtimeCard ? runtimeCard.querySelector('[data-testid="character-personality-clear"]') : null;
            const fieldRows = Array.from(document.querySelectorAll('.catgirl-panel-wrapper .panel-profile-fields-list .setting-field-row'));
            const fieldMetrics = fieldRows.map((row) => {
                const ta = row.querySelector('textarea');
                const editBtn = row.querySelector('.setting-field-edit-btn');
                const del = row.querySelector('.setting-field-delete');
                const r = row.getBoundingClientRect();
                const taStyle = ta ? getComputedStyle(ta) : null;
                return {
                    name: ta ? ta.name : '',
                    paired: row.classList.contains('is-paired-half'),
                    rowTop: r.top,
                    rowLeft: r.left,
                    rowWidth: r.width,
                    taBg: taStyle ? taStyle.backgroundColor : '',
                    taBorder: taStyle ? taStyle.borderTopColor : '',
                    editOpacityRest: editBtn ? Number.parseFloat(getComputedStyle(editBtn).opacity) : -1,
                    delOpacityRest: del ? Number.parseFloat(getComputedStyle(del).opacity) : -1,
                };
            });
            const titleStyle = nameplateTitle ? getComputedStyle(nameplateTitle) : null;
            const headerBar = document.querySelector('.catgirl-panel-wrapper .panel-header-bar');
            const headerRect = headerBar ? headerBar.getBoundingClientRect() : null;
            const tabsEl = headerBar ? headerBar.querySelector('.panel-tabs') : null;
            const tabsStyle = tabsEl ? getComputedStyle(tabsEl) : null;
            const publishTabEl = tabsEl ? tabsEl.querySelector('.panel-tab[data-tab="steam"]') : null;
            const indicatorEl = tabsEl ? tabsEl.querySelector('.panel-tabs-indicator') : null;
            const indicatorRect = indicatorEl ? indicatorEl.getBoundingClientRect() : null;
            const closeBtnEl = headerBar ? headerBar.querySelector('.panel-close-btn') : null;
            const actionBar = dossierCard ? dossierCard.querySelector('.panel-field-actions-bar') : null;
            const addBtnEl = actionBar ? actionBar.querySelector('#panel-add-catgirl-field-btn') : null;
            const aiBtnEl = actionBar ? actionBar.querySelector('#panel-ai-assist-catgirl-btn') : null;
            const addRect = addBtnEl ? addBtnEl.getBoundingClientRect() : null;
            const aiRect = aiBtnEl ? aiBtnEl.getBoundingClientRect() : null;
            const runtimeCardRect = runtimeCard ? runtimeCard.getBoundingClientRect() : null;
            const lastFieldRow = fieldRows.length ? fieldRows[fieldRows.length - 1].getBoundingClientRect() : null;
            const addBtnStyle = addBtnEl ? getComputedStyle(addBtnEl) : null;
            const headerActionBtnCount = headerBar ? headerBar.querySelectorAll('.nk-btn').length : -1;
            const voiceLabelRect = runtimeCard?.querySelector('.voice-row label')?.getBoundingClientRect() || null;
            const voiceSelectRect = runtimeCard?.querySelector('.voice-select-header')?.getBoundingClientRect() || null;
            const voiceRegRect = runtimeCard?.querySelector('.voice-register-action')?.getBoundingClientRect() || null;
            const styleSelectRect = runtimeCard?.querySelector('[data-testid="character-personality-select"]')?.getBoundingClientRect() || null;
            const actionBarRect = actionBar ? actionBar.getBoundingClientRect() : null;
            // The right-hand short field here is the gender row: its two buttons sit after the textarea.
            const pairedRightTaRect = dossierCard?.querySelector('.setting-field-row.is-paired-right > .field-row')?.getBoundingClientRect() || null;
            const fullWidthTaRect = dossierCard?.querySelector('.setting-field-row:not(.is-paired-half) textarea')?.getBoundingClientRect() || null;
            const card1RightAligned = Boolean(
                actionBarRect && pairedRightTaRect && fullWidthTaRect && styleSelectRect && voiceRegRect
                && Math.abs(fullWidthTaRect.right - actionBarRect.right) <= 2
                && Math.abs(pairedRightTaRect.right - actionBarRect.right) <= 2
                && Math.abs(fullWidthTaRect.right - styleSelectRect.right) <= 2
                && Math.abs(fullWidthTaRect.right - voiceRegRect.right) <= 2
            );
            const runtimeButtonsEqualAligned = Boolean(
                styleSelectRect && voiceRegRect
                && Math.abs(styleSelectRect.left - voiceRegRect.left) <= 1
                && Math.abs(styleSelectRect.right - voiceRegRect.right) <= 1
                && Math.abs(styleSelectRect.width - voiceRegRect.width) <= 1
            );
            const voicePillStackedCompact = Boolean(
                voiceLabelRect && voiceSelectRect && voiceRegRect
                && voiceSelectRect.top >= voiceLabelRect.bottom - 1
                && voiceSelectRect.right < voiceRegRect.left
                && voiceSelectRect.width <= 150
            );
            const metaBlock = left.querySelector('#card-meta-block');
            const metaBorderTop = metaBlock ? getComputedStyle(metaBlock).borderTopWidth : '';
            const rightBeforeBg = getComputedStyle(right, '::before').backgroundImage || '';
            return {
                wrapperWidth: wrapperRect.width,
                wrapperHeight: wrapperRect.height,
                leftRightHeightDelta: Math.abs(leftRect.height - rightRect.height),
                tabOverflowY: tabContent.scrollHeight > tabContent.clientHeight + 2,
                rightHasRefractBefore: rightBeforeBg.includes('gradient') || rightBeforeBg.includes('url('),
                headerHeight: headerRect ? headerRect.height : 0,
                headerActionBtnCount,
                publishTabText: publishTabEl ? publishTabEl.textContent.trim() : '',
                tabsBorderlessUnderline: Boolean(
                    tabsStyle && indicatorRect
                    && tabsStyle.borderTopWidth === '0px'
                    && tabsStyle.backgroundColor === 'rgba(0, 0, 0, 0)'
                    && indicatorRect.height > 0 && indicatorRect.height <= 3
                ),
                headerHasCloseBtn: Boolean(closeBtnEl),
                hasTwoGroupingCards: Boolean(dossierCard && runtimeCard),
                legacyFeatureCardCount: document.querySelectorAll('.catgirl-panel-wrapper .panel-feature-card').length,
                duplicateSettingsHeadCount: document.querySelectorAll('.catgirl-panel-wrapper .panel-dossier-head').length,
                fieldActionBarInsideDossierCard: Boolean(
                    dossierCard && actionBar && lastFieldRow && addRect && aiRect && runtimeCardRect
                    && addRect.top >= lastFieldRow.bottom - 1
                    && addRect.bottom <= runtimeCardRect.top
                ),
                fieldActionBarOrderAndGap: Boolean(
                    addRect && aiRect && lastFieldRow
                    && Math.abs(addRect.left - lastFieldRow.left) <= 4
                    && Math.abs((addRect.top + addRect.height / 2) - (aiRect.top + aiRect.height / 2)) <= 4
                    && addRect.height >= 26 && addRect.height <= 30
                    && aiRect.height >= 26 && aiRect.height <= 30
                    && (aiRect.left - addRect.right) >= 6
                    && (aiRect.left - addRect.right) <= 18
                ),
                runtimeButtonsCompactHeight: Boolean(
                    styleSelectRect && voiceRegRect
                    && styleSelectRect.height >= 26 && styleSelectRect.height <= 30
                    && voiceRegRect.height >= 26 && voiceRegRect.height <= 30
                ),
                exportBtnText: left.querySelector('.export-btn')?.textContent?.trim() || '',
                voiceRegText: runtimeCard?.querySelector('.voice-register-action')?.textContent?.trim() || '',
                addBtnClearSecondary: Boolean(
                    addBtnEl
                    && addBtnEl.classList.contains('nk-btn--secondary')
                    && addBtnEl.querySelector('svg.add-icon')
                    && addBtnStyle
                    && addBtnStyle.borderTopColor !== 'rgba(0, 0, 0, 0)'
                ),
                aiBtnIsTonal: Boolean(aiBtnEl && aiBtnEl.classList.contains('nk-btn--tonal')),
                card1RightAligned,
                runtimeButtonsEqualAligned,
                voicePillStackedCompact,
                voicePillWidth: voiceSelectRect ? voiceSelectRect.width : 9999,
                advancedInsideRuntimeCard: Boolean(advDetails),
                nameplateText: nameplateTitle ? nameplateTitle.textContent.trim() : '',
                nameplateFontSize: titleStyle ? Number.parseFloat(titleStyle.fontSize) : 0,
                renameDockedInNameplate: Boolean(nameplateRenameBtn),
                pencilSnugGap: (titleRect && renameRect) ? (renameRect.left - titleRect.right) : 9999,
                metaNoTopBorder: metaBorderTop === '0px',
                formNameValue: formNameInput ? formNameInput.value : '',
                profileRowDocked: Boolean(dockedProfileRow),
                advancedDefaultClosed: Boolean(advDetails && advDetails.open === false),
                advancedFullyVisible: Boolean(advRect && advRect.bottom <= tabRect.bottom + 1),
                styleLabelText: styleLabel ? styleLabel.textContent.trim() : '',
                clearBtnHiddenByDefault: Boolean(clearBtn && clearBtn.hidden === true),
                fieldMetrics,
                aiIconText: aiIcon ? aiIcon.textContent.trim() : null,
                aiHasMask: aiMask !== 'none' && aiMask.includes('url('),
            };
        }"""
    )
    assert 820 <= panel_structure["wrapperWidth"] <= 880, panel_structure
    assert 400 <= panel_structure["wrapperHeight"] <= 580, panel_structure
    assert panel_structure["leftRightHeightDelta"] <= 2, panel_structure
    assert panel_structure["tabOverflowY"] is False, panel_structure
    assert panel_structure["rightHasRefractBefore"] is True, panel_structure
    assert 48 <= panel_structure["headerHeight"] <= 56, panel_structure
    assert panel_structure["headerActionBtnCount"] == 0, panel_structure
    assert panel_structure["publishTabText"] == "发布", panel_structure
    assert panel_structure["tabsBorderlessUnderline"] is True, panel_structure
    assert panel_structure["headerHasCloseBtn"] is True, panel_structure
    assert panel_structure["hasTwoGroupingCards"] is True, panel_structure
    assert panel_structure["legacyFeatureCardCount"] == 0, panel_structure
    assert panel_structure["duplicateSettingsHeadCount"] == 0, panel_structure
    assert panel_structure["fieldActionBarInsideDossierCard"] is True, panel_structure
    assert panel_structure["fieldActionBarOrderAndGap"] is True, panel_structure
    assert panel_structure["runtimeButtonsCompactHeight"] is True, panel_structure
    assert panel_structure["exportBtnText"] == "导出角色卡", panel_structure
    assert panel_structure["voiceRegText"] == "注册音色", panel_structure
    assert panel_structure["addBtnClearSecondary"] is True, panel_structure
    assert panel_structure["aiBtnIsTonal"] is True, panel_structure
    assert panel_structure["card1RightAligned"] is True, panel_structure
    assert panel_structure["runtimeButtonsEqualAligned"] is True, panel_structure
    assert panel_structure["voicePillStackedCompact"] is True, panel_structure
    assert panel_structure["advancedInsideRuntimeCard"] is True, panel_structure
    assert panel_structure["nameplateText"] == "小葵", panel_structure
    assert panel_structure["nameplateFontSize"] == 22.0, panel_structure
    assert panel_structure["renameDockedInNameplate"] is True, panel_structure
    assert 0 <= panel_structure["pencilSnugGap"] <= 16, panel_structure
    assert panel_structure["metaNoTopBorder"] is True, panel_structure
    assert panel_structure["formNameValue"] == "小葵", panel_structure
    assert panel_structure["profileRowDocked"] is True, panel_structure
    assert panel_structure["advancedDefaultClosed"] is True, panel_structure
    assert panel_structure["advancedFullyVisible"] is True, panel_structure
    assert panel_structure["styleLabelText"] == "风格设定", panel_structure
    assert panel_structure["clearBtnHiddenByDefault"] is True, panel_structure
    assert panel_structure["aiIconText"] == "", panel_structure
    assert panel_structure["aiHasMask"] is True, panel_structure

    metrics = panel_structure["fieldMetrics"]
    assert len(metrics) == 3, metrics
    assert metrics[0]["paired"] is True and metrics[1]["paired"] is True and metrics[2]["paired"] is False, metrics
    assert abs(metrics[0]["rowTop"] - metrics[1]["rowTop"]) <= 4, metrics
    assert metrics[1]["rowLeft"] > metrics[0]["rowLeft"] + 120, metrics
    assert metrics[2]["rowTop"] > metrics[0]["rowTop"] + 24, metrics
    assert metrics[2]["rowWidth"] > metrics[0]["rowWidth"] * 1.5, metrics
    assert all(m["taBg"] == "rgba(0, 0, 0, 0)" and m["taBorder"] == "rgba(0, 0, 0, 0)" for m in metrics), metrics
    assert all(m["editOpacityRest"] == 0 and m["delOpacityRest"] == 0 for m in metrics), metrics

    # Verify switching to Publish tab keeps pure underline header motionless and naturally hides settings field action bar
    header_before_steam = page.evaluate(
        "() => document.querySelector('.catgirl-panel-wrapper .panel-header-bar').getBoundingClientRect().height"
    )
    page.locator(".catgirl-panel-wrapper .panel-tab[data-tab='steam']").click()
    page.wait_for_timeout(850)
    steam_tab_state = page.evaluate(
        """() => ({
            headerHeight: document.querySelector('.catgirl-panel-wrapper .panel-header-bar').getBoundingClientRect().height,
            fieldActionsVisible: Boolean(document.querySelector('.catgirl-panel-wrapper .panel-field-actions-bar')?.offsetParent),
        })"""
    )
    assert abs(steam_tab_state["headerHeight"] - header_before_steam) <= 1, steam_tab_state
    assert steam_tab_state["fieldActionsVisible"] is False, steam_tab_state
    page.locator(".catgirl-panel-wrapper .panel-tab[data-tab='settings']").click()
    page.wait_for_timeout(850)
    restored_tab_state = page.evaluate(
        """() => ({
            headerHeight: document.querySelector('.catgirl-panel-wrapper .panel-header-bar').getBoundingClientRect().height,
            fieldActionsVisible: Boolean(document.querySelector('.catgirl-panel-wrapper .panel-field-actions-bar')?.offsetParent),
        })"""
    )
    assert abs(restored_tab_state["headerHeight"] - header_before_steam) <= 1, restored_tab_state
    assert restored_tab_state["fieldActionsVisible"] is True, restored_tab_state

    # Verify Card 1 3-state editorial micro-interaction: hover reveals tint + pencil, click pencil focuses input and hides pencil, Escape returns to borderless reading
    first_custom_row = page.locator(".catgirl-panel-wrapper .panel-profile-fields-list .setting-field-row").first
    first_custom_row.hover()
    page.wait_for_function(
        "() => Number.parseFloat(getComputedStyle(document.querySelector('.catgirl-panel-wrapper .panel-profile-fields-list .setting-field-row .setting-field-edit-btn')).opacity) > 0.7",
        timeout=2000,
    )
    hover_state = first_custom_row.evaluate(
        """(row) => {
            const taStyle = getComputedStyle(row.querySelector('textarea'));
            const editOpacity = Number.parseFloat(getComputedStyle(row.querySelector('.setting-field-edit-btn')).opacity);
            const delOpacity = Number.parseFloat(getComputedStyle(row.querySelector('.setting-field-delete')).opacity);
            return {
                taBg: taStyle.backgroundColor,
                taBorder: taStyle.borderTopColor,
                editOpacity,
                delOpacity,
            };
        }"""
    )
    assert hover_state["taBg"] != "rgba(0, 0, 0, 0)", hover_state
    assert hover_state["taBorder"] == "rgba(0, 0, 0, 0)", hover_state
    assert hover_state["editOpacity"] > 0.7, hover_state
    assert 0.3 <= hover_state["delOpacity"] <= 0.6, hover_state

    first_custom_row.locator(".setting-field-edit-btn").click()
    page.wait_for_function(
        "() => Number.parseFloat(getComputedStyle(document.querySelector('.catgirl-panel-wrapper .panel-profile-fields-list .setting-field-row .setting-field-edit-btn')).opacity) === 0",
        timeout=2000,
    )
    focus_state = first_custom_row.evaluate(
        """(row) => {
            const ta = row.querySelector('textarea');
            const taStyle = getComputedStyle(ta);
            const editOpacity = Number.parseFloat(getComputedStyle(row.querySelector('.setting-field-edit-btn')).opacity);
            const delOpacity = Number.parseFloat(getComputedStyle(row.querySelector('.setting-field-delete')).opacity);
            return {
                isActive: document.activeElement === ta,
                taBorder: taStyle.borderTopColor,
                editOpacity,
                delOpacity,
            };
        }"""
    )
    assert focus_state["isActive"] is True, focus_state
    assert focus_state["taBorder"] != "rgba(0, 0, 0, 0)", focus_state
    assert focus_state["editOpacity"] == 0.0, focus_state
    assert focus_state["delOpacity"] >= 0.55, focus_state

    page.keyboard.press("Escape")
    page.mouse.move(8, 8)
    page.wait_for_function(
        "() => document.activeElement !== document.querySelector('.catgirl-panel-wrapper .panel-profile-fields-list .setting-field-row textarea')",
        timeout=2000,
    )

    # Expand advanced settings disclosure and verify pink-paw v2 switch + meta hides cleanly + clean typography/colors
    page.locator(".catgirl-panel-wrapper summary.panel-advanced-summary").click()
    page.wait_for_function(
        "() => Number.parseFloat(getComputedStyle(document.querySelector('.catgirl-panel-wrapper .panel-advanced-meta')).opacity) === 0",
        timeout=2000,
    )
    expanded_audit = _audit_typography_and_theme(page, theme="light", title_selector=".nk-page-header__title")
    assert expanded_audit["maxWeight"] <= 500, expanded_audit
    assert not expanded_audit["fontIssues"], expanded_audit["fontIssues"]
    assert not expanded_audit["colorIssues"], expanded_audit["colorIssues"]

    paw_check = page.evaluate(
        """() => {
            const v2Track = document.querySelector('.persona-prompt-version-choice .character-chat-sync-track');
            const pawStyle = v2Track ? getComputedStyle(v2Track, '::before') : null;
            const pawMask = pawStyle ? (pawStyle.webkitMaskImage || pawStyle.maskImage || '') : '';
            return {
                pawHasMask: pawMask !== 'none' && pawMask.includes('url('),
                pawOpacity: pawStyle ? Number.parseFloat(pawStyle.opacity) : 0,
            };
        }"""
    )
    assert paw_check == {"pawHasMask": True, "pawOpacity": 1.0}

    # Open personality onboarding from inside detail panel: verify streamlined header (no fluff lines)
    page.locator("[data-testid='character-personality-select']").click()
    page.wait_for_selector("[data-testid='character-personality-overlay']:not([hidden])", timeout=5000)
    page.wait_for_timeout(120)
    onboarding_header = page.evaluate(
        """() => ({
            hintCount: document.querySelectorAll("[data-role='hint']").length,
            introCount: document.querySelectorAll('.character-personality-intro').length,
            warningText: (document.querySelector("[data-testid='character-personality-warning']") || {}).textContent || '',
        })"""
    )
    assert onboarding_header["hintCount"] == 0
    assert onboarding_header["introCount"] == 0
    assert "原本设定" in onboarding_header["warningText"] and "当前角色" in onboarding_header["warningText"]

    stage1_audit = _audit_typography_and_theme(page, theme="light", title_selector=".nk-page-header__title")
    assert stage1_audit["maxWeight"] <= 500, stage1_audit
    assert not stage1_audit["fontIssues"], stage1_audit["fontIssues"]
    assert not stage1_audit["colorIssues"], stage1_audit["colorIssues"]

    # Click a preset -> stage 2 preview with .nk-voice in dark theme
    page.locator("[data-testid='character-personality-preset-natural_chat']").click()
    page.wait_for_selector("[data-testid='character-personality-confirm']", timeout=5000)
    page.evaluate("() => document.documentElement.setAttribute('data-theme', 'dark')")
    # Wait past --nk-t-base (360ms) so color/box-shadow transitions finish settling in dark theme
    page.wait_for_timeout(450)
    stage2_dark_audit = _audit_typography_and_theme(page, theme="dark", title_selector=".nk-page-header__title")
    assert stage2_dark_audit["maxWeight"] <= 500, stage2_dark_audit
    assert not stage2_dark_audit["fontIssues"], stage2_dark_audit["fontIssues"]
    assert not stage2_dark_audit["colorIssues"], stage2_dark_audit["colorIssues"]

    # Return to stage 1 and skip to close onboarding
    page.locator("[data-testid='character-personality-back']").click()
    page.locator("[data-testid='character-personality-skip']").click()
    page.wait_for_selector("[data-testid='character-personality-overlay'][hidden]", state="attached", timeout=5000)

    # Close detail panel, open new-character panel to verify isNew lock + compact voice pill + equal-width right buttons
    page.locator(".panel-close-btn").click()
    page.wait_for_timeout(450)
    page.evaluate("() => document.documentElement.removeAttribute('data-theme')")
    page.locator(".chara-add-btn").click()
    page.wait_for_selector(".catgirl-panel-wrapper.phase-expand", timeout=5000)
    new_panel_state = page.evaluate(
        """async () => {
            const form = document.querySelector('.catgirl-panel-wrapper form');
            if (form && form._voicesLoadPromise) {
                await form._voicesLoadPromise;
            }
            const nameInput = form?.querySelector('input[name="档案名"]');
            const nameStyle = nameInput ? getComputedStyle(nameInput) : null;
            const addBtn = form?.querySelector('#panel-add-catgirl-field-btn');
            const aiBtn = form?.querySelector('#panel-ai-assist-catgirl-btn');
            const styleBtn = form?.querySelector('[data-testid="character-personality-select"]');
            const voiceHeader = form?.querySelector('.voice-select-header');
            const voiceRegBtn = form?.querySelector('.voice-register-action');
            const lockHint = form?.querySelector('.panel-new-lock-hint');
            const styleRect = styleBtn?.getBoundingClientRect() || null;
            const regRect = voiceRegBtn?.getBoundingClientRect() || null;
            const voiceRect = voiceHeader?.getBoundingClientRect() || null;
            return {
                nameInputVisibleBorder: Boolean(nameStyle && nameStyle.borderTopColor !== 'rgba(0, 0, 0, 0)'),
                namePlaceholder: nameInput ? nameInput.placeholder : '',
                addDisabled: Boolean(addBtn && addBtn.disabled),
                aiDisabled: Boolean(aiBtn && aiBtn.disabled),
                styleDisabled: Boolean(styleBtn && styleBtn.disabled),
                voiceHeaderDisabled: Boolean(voiceHeader && voiceHeader.disabled),
                voiceRegDisabled: Boolean(voiceRegBtn && voiceRegBtn.disabled),
                lockHintText: lockHint ? lockHint.textContent.trim() : '',
                voicePillWidth: voiceRect ? voiceRect.width : 9999,
                buttonsEqualAligned: Boolean(
                    styleRect && regRect
                    && Math.abs(styleRect.left - regRect.left) <= 1
                    && Math.abs(styleRect.right - regRect.right) <= 1
                    && Math.abs(styleRect.width - regRect.width) <= 1
                ),
            };
        }"""
    )
    assert new_panel_state["nameInputVisibleBorder"] is True, new_panel_state
    assert bool(new_panel_state["namePlaceholder"]), new_panel_state
    assert new_panel_state["addDisabled"] is True, new_panel_state
    assert new_panel_state["aiDisabled"] is True, new_panel_state
    assert new_panel_state["styleDisabled"] is True, new_panel_state
    assert new_panel_state["voiceHeaderDisabled"] is True, new_panel_state
    assert new_panel_state["voiceRegDisabled"] is True, new_panel_state
    assert bool(new_panel_state["lockHintText"]), new_panel_state
    assert new_panel_state["voicePillWidth"] <= 150, new_panel_state
    assert new_panel_state["buttonsEqualAligned"] is True, new_panel_state

    # Close new-character panel, verify sidebar drawer opens cleanly in dark theme, and switch to Subscriptions tab
    page.locator(".panel-close-btn").click()
    page.wait_for_timeout(450)
    page.evaluate("() => document.documentElement.setAttribute('data-theme', 'dark')")
    page.wait_for_timeout(400)
    page.locator("details.sidebar-guide-note > summary").click()
    page.wait_for_timeout(120)
    page.locator("#workshop-tabs .tab").nth(1).click()
    page.wait_for_selector(".workshop-card", timeout=5000)
    page.wait_for_timeout(150)
    subs_dark_audit = _audit_typography_and_theme(page, theme="dark", title_selector=".nk-page-header__title")
    assert subs_dark_audit["maxWeight"] <= 500, subs_dark_audit
    assert not subs_dark_audit["fontIssues"], subs_dark_audit["fontIssues"]
    assert not subs_dark_audit["colorIssues"], subs_dark_audit["colorIssues"]


_EXPECTED_STYLE_COPY = {
    "zh-CN": {
        "publish_tab": "发布",
        "export_card": "导出角色卡",
        "register_voice": "注册音色",
        "setting": "风格设定",
        "select": "选择风格",
        "eyebrow": "角色风格设置",
        "warning_full": "切换风格不会改动角色卡原本设定，但会清空当前角色近期聊天上下文。",
        "tier2": "特色风格",
    },
    "zh-TW": {
        "publish_tab": "發布",
        "export_card": "匯出角色卡",
        "register_voice": "註冊音色",
        "setting": "風格設定",
        "select": "選擇風格",
        "eyebrow": "角色風格設定",
        "warning_full": "切換風格不會改動角色卡原本設定，但會清空當前角色近期聊天上下文。",
        "tier2": "特色風格",
    },
    "en": {
        "publish_tab": "Publish",
        "export_card": "Export Card",
        "register_voice": "Register Voice",
        "setting": "Style Settings",
        "select": "Choose Style",
        "eyebrow": "Character Style Settings",
        "warning_full": "Switching style keeps the original character card intact, but clears this character's recent chat context.",
        "tier2": "Featured Styles",
    },
    "ja": {
        "publish_tab": "公開",
        "export_card": "カード出力",
        "register_voice": "ボイス登録",
        "setting": "スタイル設定",
        "select": "スタイルを選択",
        "eyebrow": "キャラクタースタイル設定",
        "warning_full": "スタイルを切り替えてもキャラクターカード元の設定は変わらず、このキャラクターの直近チャット文脈のみクリアされます。",
        "tier2": "個性派スタイル",
    },
    "ko": {
        "publish_tab": "게시",
        "export_card": "카드 내보내기",
        "register_voice": "음성 등록",
        "setting": "스타일 설정",
        "select": "스타일 선택",
        "eyebrow": "캐릭터 스타일 설정",
        "warning_full": "스타일을 바꿔도 캐릭터 카드 원래 설정은 유지되며, 이 캐릭터의 최근 대화 문맥만 비워집니다.",
        "tier2": "특색 스타일",
    },
    "ru": {
        "publish_tab": "Публикация",
        "export_card": "Экспорт",
        "register_voice": "Добавить голос",
        "setting": "Настройка стиля",
        "select": "Выбрать стиль",
        "eyebrow": "Настройка стиля персонажа",
        "warning_full": "Смена стиля сохранит исходную карточку персонажа, но очистит недавний контекст чата этого персонажа.",
        "tier2": "Яркие стили",
    },
    "es": {
        "publish_tab": "Publicar",
        "export_card": "Exportar tarjeta",
        "register_voice": "Registrar voz",
        "setting": "Configuración de estilo",
        "select": "Elegir estilo",
        "eyebrow": "Configuración de estilo del personaje",
        "warning_full": "Cambiar de estilo mantiene intacta la tarjeta original, pero borra el contexto reciente del chat de este personaje.",
        "tier2": "Estilos destacados",
    },
    "pt": {
        "publish_tab": "Publicar",
        "export_card": "Exportar cartão",
        "register_voice": "Registrar voz",
        "setting": "Configuração de estilo",
        "select": "Escolher estilo",
        "eyebrow": "Configuração de estilo do personagem",
        "warning_full": "Trocar o estilo mantém o cartão original intacto, mas limpa o contexto recente do chat deste personagem.",
        "tier2": "Estilos em destaque",
    },
}

_FORBIDDEN_LEGACY_TERMS = (
    "选择人格",
    "選擇人格",
    "角色人格",
    "切换人格",
    "切換人格",
    "默认人格",
    "預設人格",
    "Choose Personality",
    "Personality Settings",
    "Character Personality",
    "Switching personality",
    "Выбрать характер",
    "Настройки характера",
    "Смена характера",
    "Elegir personalidad",
    "Ajustes de personalidad",
    "Cambiar de personalidad",
    "Escolher personalidade",
    "Configurações de personalidade",
    "Trocar a personalidade",
)


@pytest.mark.frontend
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_character_card_manager_lead_card_follows_the_current_character(page: Page, theme: str):
    _mount_character_card_manager(page, theme=theme, viewport=(1280, 820))
    page.mouse.move(2, 2)
    page.wait_for_function("() => document.querySelectorAll('.chara-card-item .card-face-img').length === 5")
    # On this page only the cards move: the window background and the title bar stay still
    assert page.evaluate(
        "() => [getComputedStyle(document.body, '::before').animationName, getComputedStyle(document.querySelector('.nk-page-header'), '::after').animationName]"
    ) == ["none", "none"]

    switched = page.evaluate(
        """() => {
            const at0 = (name) => {
                const el = Array.from(document.querySelectorAll('.chara-card-item')).find((card) => card.querySelector('.card-name').textContent === name);
                const r = el.getBoundingClientRect();
                return [r.left, r.top, r.width, r.height].map(Math.round);
            };
            const before = { lead: at0('小葵'), next: at0('清夏'), other: at0('星野') };
            const point = { x: before.next[0] + 20, y: before.next[1] + before.next[3] - 20 };
            performance.now = () => 0;   // the light show is skipped on a slow machine; this runner may be one
            window._workshopCurrentCatgirl = '清夏';
            renderCharaCardsView();
            const lead = document.querySelector('.chara-card-item');
            const frame = lead.querySelector('.card-frame');
            const avatar = lead.querySelector('.card-avatar');
            const old = document.querySelectorAll('.chara-card-item')[1];
            const at = (el) => { const r = el.getBoundingClientRect(); return [r.left, r.top, r.width, r.height].map(Math.round); };
            return {
                names: Array.from(document.querySelectorAll('.chara-card-item .card-name')).map((el) => el.textContent),
                active: lead.classList.contains('active'),
                crowns: document.querySelectorAll('.card-crown').length,
                // The faces already on the page are carried over: nothing falls back to "no card face" while images reload
                flashing: Array.from(document.querySelectorAll('.chara-card-item')).filter((card) => (
                    card.querySelector('.card-name').textContent !== '白露'
                    && getComputedStyle(card.querySelector('.card-avatar-placeholder')).display !== 'none'
                )).length,
                // Every card starts from where it was: the new lead grows from its old cell, the old one shrinks from the lead
                starts: [before.next, before.lead, before.other],
                startsAt: [at(lead), at(old), at0('星野')],
                facesOnLead: lead.querySelectorAll('.card-face-img').length,
                moving: document.querySelectorAll('.chara-card-item.is-moving').length,
                resizing: document.querySelectorAll('.chara-card-item.is-resizing').length,
                // The cards moved under the pointer: a second quick click must not reach another character's switch button
                hitsCard: !!document.elementFromPoint(point.x, point.y).closest('.chara-card-item'),
                frameFits: Math.abs(frame.getBoundingClientRect().width - avatar.clientWidth) < 1
                    && Math.abs(frame.getBoundingClientRect().height - avatar.clientHeight) < 1,
                painted: ['::before', '::after'].every((part) => getComputedStyle(frame, part).maskImage.startsWith('url(')),
            };
        }"""
    )
    assert switched["names"] == ["清夏", "小葵", "星野", "铃兰", "月见", "白露"], switched
    assert switched["active"] is True and switched["crowns"] == 1, switched
    assert switched["flashing"] == 0, switched
    for started, expected in zip(switched["startsAt"], switched["starts"]):
        assert all(abs(a - b) <= 2 for a, b in zip(started, expected)), switched
    assert switched["facesOnLead"] == 1, switched
    assert switched["resizing"] == 2 and switched["moving"] >= 1, switched
    assert switched["hitsCard"] is False, switched
    assert switched["frameFits"] is True and switched["painted"] is True, switched

    page.wait_for_function("() => getComputedStyle(document.querySelector('.chara-cards-grid')).pointerEvents === 'auto'")
    page.wait_for_function("() => !document.querySelector('.card-place, .chara-card-item.is-resizing, .card-actions-row.is-leaving')")
    # The light show sits behind and above the cards, never takes a click, adds no scroll and packs itself up
    show = page.evaluate(
        """() => {
            const scroller = document.querySelector('.main-content');
            const stages = Array.from(document.querySelectorAll('.card-stage'));
            return {
                stages: stages.length,
                hidden: stages.every((el) => el.getAttribute('aria-hidden') === 'true' && getComputedStyle(el).pointerEvents === 'none'),
                sparks: document.querySelectorAll('.card-stage > i').length,
                overflow: scroller.scrollHeight - scroller.clientHeight,
            };
        }"""
    )
    assert show["stages"] == 2 and show["hidden"] is True and show["sparks"] > 20, show
    assert show["overflow"] <= 0, show
    page.wait_for_function("() => !document.querySelector('.card-stage, .is-crowned, .is-crowning')", timeout=6000)
    landed = page.evaluate(
        """() => Array.from(document.querySelectorAll('.chara-card-item')).slice(0, 2).map((el) => {
            const r = el.getBoundingClientRect();
            return { width: r.width, buttons: el.querySelectorAll('button:not(.card-hide-corner)').length, position: getComputedStyle(el).position };
        })"""
    )
    assert landed[0]["width"] > landed[1]["width"] * 2 and landed[1]["position"] == "relative", landed
    assert [card["buttons"] for card in landed] == [0, 2], landed

    animations = """() => {
        const card = document.querySelector('.chara-card-item.active');
        const name = (el, part) => getComputedStyle(el, part).animationName;
        return [name(card.querySelector('.card-avatar'), '::before'), name(card.querySelector('.card-avatar'), '::after'), name(card.querySelector('.card-crown'), '::before')];
    }"""
    assert page.evaluate(animations) == ["none", "none", "none"]
    page.hover(".chara-card-item.active .card-avatar", position={"x": 40, "y": 30})
    page.wait_for_timeout(350)
    tilt = """() => {
        const card = document.querySelector('.chara-card-item.active');
        const avatar = getComputedStyle(card.querySelector('.card-avatar'));
        return [Number(card.style.getPropertyValue('--ccm-px')) < .3, avatar.transform.startsWith('matrix3d'), Number(getComputedStyle(card.querySelector('.card-foil')).opacity) > .5];
    }"""
    assert page.evaluate(tilt) == [True, True, True]
    assert page.evaluate(animations) == (
        ["nk-sheen", "nk-sheen", "nk-twinkle"] if theme == "light" else ["nk-sheen", "nk-edge-ignite", "nk-starburst"]
    )
    page.emulate_media(reduced_motion="reduce")
    assert page.evaluate(animations) == ["none", "none", "none"]
    page.wait_for_timeout(350)
    assert page.evaluate(tilt) == [True, False, False]
    still = page.evaluate(
        """() => {
            window._workshopCurrentCatgirl = '星野';
            renderCharaCardsView();
            const moving = document.querySelectorAll('.is-rearranging, .is-moving, .is-resizing, .card-place, .card-stage').length;
            window._workshopCurrentCatgirl = '清夏';
            renderCharaCardsView();
            return moving;
        }"""
    )
    assert still == 0
    page.emulate_media(reduced_motion="no-preference")

    # On a laptop the window is squeezed to about 650px: the lead card shrinks so that all of it stays in view
    page.set_viewport_size({"width": 1240, "height": 650})
    page.wait_for_timeout(80)
    low = page.evaluate(
        """() => {
            const lead = document.querySelector('.chara-card-item.active').getBoundingClientRect();
            const other = document.querySelector('.chara-card-item:not(.active)').getBoundingClientRect();
            return { bottom: lead.bottom, wide: lead.width > other.width * 2, other: other.height, lead: lead.height };
        }"""
    )
    assert low["bottom"] <= 650 and low["wide"] is True and low["lead"] > low["other"], low
    # Scrolled down, the lead card sticks to the top. Switching scrolls the list back up, so the new lead has to fly to
    # the top of the grid, not to where a stuck card would be at that moment
    scrolled = page.evaluate(
        """() => {
            const scroller = document.querySelector('.main-content');
            scroller.scrollTop = scroller.scrollHeight;
            const offset = () => document.querySelector('.chara-card-item.active').getBoundingClientRect().top
                - document.querySelector('.chara-cards-grid').getBoundingClientRect().top;
            const stuck = offset();
            window._workshopCurrentCatgirl = '星野';
            renderCharaCardsView();
            const to = document.querySelector('.chara-card-item.active').style.getPropertyValue('--ccm-to').split(' ').map(parseFloat);
            return { stuck, to };
        }"""
    )
    page.wait_for_function("() => document.querySelector('.main-content').scrollTop === 0")   # back up, whoever made the switch
    settled = "() => !document.querySelector('.card-stage, .card-place, .is-resizing, .is-crowned')"
    page.wait_for_function(settled, timeout=6000)
    page.evaluate("() => { window._workshopCurrentCatgirl = '清夏'; renderCharaCardsView(); }")
    page.wait_for_function(settled, timeout=6000)
    assert scrolled["stuck"] > 20, scrolled
    assert all(abs(value) <= 1 for value in scrolled["to"]), scrolled
    # Too little room for a big card at all: an ordinary grid
    page.set_viewport_size({"width": 1240, "height": 500})
    page.wait_for_timeout(80)
    assert page.evaluate(
        "() => document.querySelector('.chara-card-item.active').getBoundingClientRect().width"
        " - document.querySelector('.chara-card-item:not(.active)').getBoundingClientRect().width"
    ) < 2
    page.set_viewport_size({"width": 1280, "height": 820})

    # Two columns by two rows as long as three columns fit; below that every card takes one cell
    sizes = """() => Array.from(document.querySelectorAll('.chara-card-item')).slice(0, 2).map((el) => el.getBoundingClientRect())
        .map((r) => ({ width: r.width, height: r.height }))"""
    page.set_viewport_size({"width": 600, "height": 1100})
    page.wait_for_timeout(80)
    lead, other = page.evaluate(sizes)
    assert abs(lead["width"] - (other["width"] * 2 + 14)) <= 2 and lead["height"] > other["height"] * 1.8, (lead, other)
    page.set_viewport_size({"width": 560, "height": 1100})
    page.wait_for_timeout(80)
    lead, other = page.evaluate(sizes)
    assert abs(lead["width"] - other["width"]) <= 1 and abs(lead["height"] - other["height"]) <= 1, (lead, other)

    # Filtering the current character out leaves an ordinary grid
    page.set_viewport_size({"width": 1280, "height": 820})
    page.evaluate("() => filterCharaCards('星')")
    page.wait_for_timeout(50)
    assert page.locator(".chara-card-item").count() == 1
    assert page.locator(".card-crown").count() == 0
    assert page.evaluate(sizes)[0]["width"] <= 220
    assert page.locator(".is-rearranging").count() == 0, "filtering while typing is immediate"


@pytest.mark.frontend
def test_character_card_manager_redraw_keeps_each_card_apart(page: Page):
    _mount_character_card_manager(page, theme="light", viewport=(1280, 820))
    page.mouse.move(2, 2)
    page.wait_for_function("() => document.querySelectorAll('.chara-card-item .card-face-img').length === 5")

    # The light follows the pointer on the picture, not on the whole card; over the name and the buttons it stops at the edge
    card = page.locator(".chara-card-item:not(.active)").first
    face = card.locator(".card-avatar").bounding_box()
    page.mouse.move(face["x"] + face["width"] * 0.3, face["y"] + face["height"] * 0.8)
    light = "el => [el.style.getPropertyValue('--ccm-px'), el.style.getPropertyValue('--ccm-py')].map(Number)"
    px, py = card.evaluate(light)
    assert abs(px - 0.3) < 0.02 and abs(py - 0.8) < 0.02, (px, py)
    page.mouse.move(face["x"] + face["width"] * 0.3, face["y"] + face["height"] + 20)
    assert card.evaluate(light)[1] == 1
    page.mouse.move(2, 2)

    faces = page.evaluate(
        """async () => {
            const cards = (name) => Array.from(document.querySelectorAll('.chara-card-item')).filter((el) => el.querySelector('.card-name').textContent === name);
            const imgs = (el) => Array.from(el.querySelectorAll('.card-face-img'));
            // Two cards may share a name: an old-format card found in a model folder next to a saved character
            window.characterCards = window.characterCards.concat([{ id: 999, name: '星野', tags: [] }]);
            const made = [];
            const create = document.createElement.bind(document);
            const redraw = () => {
                made.length = 0;
                document.createElement = (tag) => { const el = create(tag); if (tag === 'img') made.push(el); return el; };
                renderCharaCardsView();
                document.createElement = create;
            };
            redraw();
            for (let i = 0; i < 100 && cards('星野').some((el) => !imgs(el).length); i += 1) await new Promise((done) => setTimeout(done, 20));
            const own = cards('星野').map((el) => imgs(el)[0]);
            redraw();
            const twins = cards('星野').map((el, i) => imgs(el).length === 1 && imgs(el)[0] === own[i]);

            // A face saved while an older copy is still being fetched must not be replaced by that older copy
            const late = (name) => made.find((img) => img.alt === name);
            applyCardFaceUpdated('铃兰', 4242);
            late('铃兰').onload();
            late('清夏').onload();
            const result = {
                twins, different: own[0] !== own[1],
                saved: imgs(cards('铃兰')[0]).map((img) => img.src.includes('4242')),
                refreshed: imgs(cards('清夏')[0]).map((img) => img === late('清夏')),
            };
            // The saved one is deleted: the other keeps its own face and starts from its own place, not from its twin's
            document.getAnimations().filter((one) => Number.isFinite(one.effect.getComputedTiming().endTime)).forEach((one) => one.finish());
            const place = (el) => { const r = el.getBoundingClientRect(); return [r.left, r.top].map(Math.round).join(); };
            const was = place(cards('星野')[1]);
            const all = window.characterCards;
            window.characterCards = all.filter((card) => card.originalName !== '星野');
            renderCharaCardsView();
            result.left = cards('星野').map((el) => [imgs(el)[0] === own[1], place(el) === was]);
            window.characterCards = all;
            return result;
        }"""
    )
    assert faces == {"twins": [True, True], "different": True, "saved": [True], "refreshed": [True], "left": [[True, True]]}, faces

    # An old-format card may even share the name of the character in use: still one lead card, and since switching, hiding
    # and deleting go by name, the namesake offers none of them
    namesake = page.evaluate(
        """() => {
            const all = window.characterCards;
            window.characterCards = [{ id: 998, name: '小葵', tags: [] }, ...all];
            renderCharaCardsView({ animate: false });
            const twin = Array.from(document.querySelectorAll('.chara-card-item:not(.active)')).find((el) => el.querySelector('.card-name').textContent === '小葵');
            const result = {
                leads: ['.chara-card-item.active', '.card-lead-slot', '.card-crown', '.card-badge'].map((part) => document.querySelectorAll(part).length),
                saved: document.querySelector('.chara-card-item.active').dataset.cardKey.startsWith('saved'),
                usable: twin.querySelectorAll('button:not(:disabled)').length,
                buttons: twin.querySelectorAll('button').length,
            };
            window.characterCards = all;
            return result;
        }"""
    )
    assert namesake == {"leads": [1, 1, 1, 1], "saved": True, "usable": 0, "buttons": 2}, namesake

    # In a narrow window the new lead keeps its size and only slides; the light still waits for the landing,
    # and clicks stay off until the last card has stopped
    page.evaluate("() => { window.characterCards = window.characterCards.filter((card) => card.id !== 999); renderCharaCardsView({ animate: false }); }")
    page.set_viewport_size({"width": 560, "height": 1100})
    page.wait_for_timeout(80)
    timing = page.evaluate(
        """async () => {
            performance.now = () => 0;
            window._workshopCurrentCatgirl = '白露';
            renderCharaCardsView();
            const ms = (value) => parseFloat(value) * 1000;
            const end = (el) => { const s = getComputedStyle(el); return ms(s.animationDelay) + ms(s.animationDuration); };
            const moving = Array.from(document.querySelectorAll('.is-moving'));
            const result = { moving: moving.length, last: Math.max(...moving.map(end)), locked: end(document.querySelector('.chara-cards-grid')) };
            for (let i = 0; i < 60 && !document.querySelector('.card-stage > i'); i += 1) await new Promise(requestAnimationFrame);
            result.ring = ms(getComputedStyle(document.querySelector('.card-ring')).animationDelay);
            result.spark = Math.min(...Array.from(document.querySelectorAll('.card-stage > i')).map((el) => el.getAnimations()[0].effect.getTiming().delay));
            return result;
        }"""
    )
    assert timing["moving"] == 6 and timing["last"] <= timing["locked"], timing
    assert timing["ring"] > 300 and 0 <= timing["spark"] - timing["ring"] < 60, timing
    # Asking for less motion half way through puts the show away at once
    page.emulate_media(reduced_motion="reduce")
    assert page.evaluate("() => Array.from(document.querySelectorAll('.card-stage')).map((el) => getComputedStyle(el).display)") == ["none", "none"]
    page.wait_for_function("() => !document.querySelector('.card-stage, .is-crowned')", timeout=6000)


@pytest.mark.frontend
def test_character_card_manager_lead_card_never_covers_the_rows_below(page: Page):
    _mount_character_card_manager(page, theme="dark", viewport=(1280, 820))
    page.emulate_media(reduced_motion="reduce")
    page.mouse.move(2, 2)
    page.wait_for_function("() => document.querySelectorAll('.chara-card-item .card-face-img').length === 5")

    # Nothing of the sweep of light is left on the picture while nobody points at the card
    corner = page.locator(".chara-card-item:not(.active) .card-avatar").first
    shown = corner.screenshot()
    style = page.add_style_tag(content=".card-avatar::before, .card-shine { display: none !important; }")
    assert corner.screenshot() == shown
    style.evaluate("el => el.remove()")

    page.evaluate(
        """() => {
            for (let i = 0; i < 14; i += 1) window.characterCards.push({ id: 900 + i, name: `多${i}`, tags: [] });
            renderCharaCardsView({ animate: false });
        }"""
    )
    for height in (820, 650):
        page.set_viewport_size({"width": 1280, "height": height})
        page.wait_for_timeout(80)
        covered = page.evaluate(
            """() => {
                const scroller = document.querySelector('.main-content');
                const lead = document.querySelector('.chara-card-item.active');
                const others = Array.from(document.querySelectorAll('.chara-card-item:not(.active)'));
                const result = { big: lead.offsetWidth > others[0].offsetWidth * 2, covered: [], room: scroller.scrollHeight - scroller.clientHeight };
                for (let top = 0; top <= result.room; top += 90) {
                    scroller.scrollTop = top;
                    const a = lead.getBoundingClientRect();
                    others.forEach((el) => {
                        const b = el.getBoundingClientRect();
                        if (b.left < a.right - 1 && b.right > a.left + 1 && b.top < a.bottom - 1 && b.bottom > a.top + 1) result.covered.push([top, el.querySelector('.card-name').textContent]);
                    });
                }
                scroller.scrollTop = 0;
                return result;
            }"""
        )
        assert covered["big"] is True and covered["room"] > 600 and covered["covered"] == [], (height, covered)

    # The card in use is filtered out; the one switched to still flies to the lead spot
    page.set_viewport_size({"width": 1280, "height": 820})
    page.emulate_media(reduced_motion="no-preference")
    page.evaluate("() => filterCharaCards('星')")
    assert page.locator(".chara-card-item").count() == 1
    flying = page.evaluate("() => { window._workshopCurrentCatgirl = '星野'; renderCharaCardsView(); return document.querySelectorAll('.is-resizing.active').length; }")
    assert flying == 1


@pytest.mark.frontend
def test_character_card_manager_redraw_lets_go_of_the_old_cards(page: Page):
    _mount_character_card_manager(page, theme="light", viewport=(1280, 820))
    page.mouse.move(2, 2)
    page.wait_for_function("() => document.querySelectorAll('.chara-card-item .card-face-img').length === 5")
    # Fetch the faces again at once instead of two seconds after each redraw
    page.evaluate("() => { const later = window.setTimeout; window.setTimeout = (run, ms, ...rest) => later(run, ms === CARD_FACE_REFETCH_DELAY ? 0 : ms, ...rest); }")
    page.evaluate("() => { window.oldParts = []; renderCharaCardsView({ animate: false }); }")
    settled = "() => !document.querySelector('.card-stage, .card-place, .is-resizing, .is-crowned')"
    for step in ("filterCharaCards('星')", "filterCharaCards('')", "renderCharaCardsView()",
                 "window._workshopCurrentCatgirl = '铃兰'; renderCharaCardsView()",
                 "window._workshopCurrentCatgirl = '清夏'; renderCharaCardsView()"):
        page.evaluate("() => { document.querySelectorAll('.chara-card-item, .card-face-img').forEach((el) => window.oldParts.push(new WeakRef(el))); " + step + "; }")
        page.wait_for_function(settled, timeout=6000)
        page.wait_for_timeout(150)

    # Nothing on the page may hold on to the cards and pictures it replaced, or every switch and every search adds a page of them
    devtools = page.context.new_cdp_session(page)
    kept = None
    for _ in range(12):
        devtools.send("HeapProfiler.collectGarbage")
        page.wait_for_timeout(150)
        kept = page.evaluate("() => window.oldParts.map((ref) => ref.deref()).filter((el) => el && !el.isConnected).map((el) => el.className)")
        if not kept:
            break
    assert kept == []


@pytest.mark.frontend
def test_character_card_manager_all_eight_locales_zero_overflow(page: Page):
    _mount_character_card_manager(page, theme="light", viewport=(1280, 820))
    for lang, expected_copy in _EXPECTED_STYLE_COPY.items():
        bundle = json.loads((ROOT / "static" / "locales" / f"{lang}.json").read_text(encoding="utf-8"))
        page.evaluate(
            """async ([lang, bundle]) => {
                document.documentElement.lang = lang;
                if (window.i18next && typeof window.i18next.addResourceBundle === 'function') {
                    window.i18next.addResourceBundle(lang, 'translation', bundle, true, true);
                    await window.i18next.changeLanguage(lang);
                }
                if (window.i18n) window.i18n.language = lang;
                if (typeof window.updatePageTexts === 'function') window.updatePageTexts();
                if (typeof window.loadCharacterCards === 'function') await window.loadCharacterCards();
            }""",
            [lang, bundle],
        )
        page.wait_for_timeout(140)

        gallery_issues = page.evaluate(
            """() => {
                const issues = [];
                if (document.documentElement.scrollWidth > window.innerWidth + 1) {
                    issues.push('page overflowX');
                }
                const sidebar = document.getElementById('sidebar');
                if (sidebar && sidebar.scrollWidth > sidebar.clientWidth + 2) {
                    issues.push(`sidebar overflowX ${sidebar.scrollWidth} > ${sidebar.clientWidth}`);
                }
                document.querySelectorAll('.chara-cards-toolbar-left > button, .card-action-btn.switch-btn, #sidebar .nk-btn').forEach((btn) => {
                    const r = btn.getBoundingClientRect();
                    if (r.width === 0 || r.height === 0) return;
                    if (btn.scrollHeight > btn.clientHeight + 2) {
                        issues.push(`btn vertical overflow: ${btn.textContent.trim()}`);
                    }
                    const span = btn.querySelector('span:last-child') || btn.querySelector('span');
                    if (span) {
                        const sr = span.getBoundingClientRect();
                        if (sr.right > r.right + 1 || sr.bottom > r.bottom + 1 || sr.top < r.top - 1 || span.scrollWidth > span.clientWidth + 2) {
                            issues.push(`btn clipped: ${span.textContent.trim()}`);
                        }
                    }
                });
                const toolbarControls = Array.from(document.querySelectorAll(
                    '#character-cards-content .chara-search-wrapper, '
                    + '#character-cards-content .chara-cards-view-toggle, '
                    + '#character-cards-content .chara-cards-toolbar-left > button'
                )).map((el) => el.getBoundingClientRect()).filter((r) => r.width > 0 && r.height > 0);
                for (let i = 1; i < toolbarControls.length; i += 1) {
                    const prev = toolbarControls[i - 1];
                    const next = toolbarControls[i];
                    if (Math.abs(prev.top - next.top) <= 12 && (next.left - prev.right) > 32) {
                        issues.push(`toolbar split gap: ${(next.left - prev.right).toFixed(1)}px`);
                    }
                }
                document.querySelectorAll('#character-cards-content .chara-cards-toggle-bar .nk-btn').forEach((btn) => {
                    const h = btn.getBoundingClientRect().height;
                    if (h > 34) issues.push(`toolbar btn too tall: ${btn.textContent.trim()} (${h.toFixed(1)}px)`);
                });
                const firstCard = document.querySelector('.chara-card-item:not(.active)');
                if (firstCard) {
                    const swH = firstCard.querySelector('.switch-btn')?.getBoundingClientRect().height || 0;
                    const delH = firstCard.querySelector('.delete-btn')?.getBoundingClientRect().height || 0;
                    if (swH > 30 || delH > 30 || Math.abs(swH - delH) > 1) {
                        issues.push(`card footer height mismatch: switch=${swH.toFixed(1)} del=${delH.toFixed(1)}`);
                    }
                }
                if (document.documentElement.lang === 'ru') {
                    const tabs = Array.from(document.querySelectorAll('#workshop-tabs .tab'));
                    tabs.forEach((tab) => {
                        if (tab.scrollWidth > tab.clientWidth + 1) {
                            issues.push(`ru workshop tab clipped: ${tab.textContent.trim()} (${tab.scrollWidth} > ${tab.clientWidth})`);
                        }
                    });
                    if ((tabs[0]?.textContent?.trim() || '') !== 'Карточки') {
                        issues.push(`ru workshop first tab unexpected: ${tabs[0]?.textContent?.trim() || ''}`);
                    }
                }
                return issues;
            }"""
        )
        assert not gallery_issues, f"[{lang}] gallery issues: {gallery_issues}"

        page.locator(".chara-card-item").first.click()
        page.wait_for_selector(".catgirl-panel-wrapper.phase-expand", timeout=5000)
        page.wait_for_timeout(120)

        panel_report = page.evaluate(
            """() => {
                const issues = [];
                const wrapper = document.querySelector('.catgirl-panel-wrapper');
                const left = document.querySelector('.catgirl-panel-left');
                const tabContent = document.querySelector('.catgirl-panel-wrapper .panel-tab-settings');
                const wRect = wrapper.getBoundingClientRect();
                const lRect = left.getBoundingClientRect();
                const tcRect = tabContent.getBoundingClientRect();
                if (left.scrollWidth > left.clientWidth + 2) issues.push('left rail overflowX');
                if (tabContent.scrollWidth > tabContent.clientWidth + 2) issues.push('right dossier overflowX');
                const exportBtn = left.querySelector('.export-btn');
                const exportSpan = left.querySelector('.export-btn > span');
                if (exportSpan && exportSpan.scrollWidth > exportSpan.clientWidth + 1) issues.push('export clipped');
                if (exportBtn && exportBtn.getBoundingClientRect().height > 32) {
                    issues.push(`export btn wrapped/tall: ${exportBtn.getBoundingClientRect().height.toFixed(1)}px`);
                }
                const meta = left.querySelector('#card-meta-block');
                if (meta && meta.getBoundingClientRect().right > lRect.right + 1) issues.push('meta overflow');
                const authorInput = left.querySelector('.card-meta-author-input');
                if (authorInput && authorInput.getBoundingClientRect().width < 90) {
                    issues.push(`author input too narrow: ${authorInput.getBoundingClientRect().width.toFixed(1)}px`);
                }
                const titleRect = left.querySelector('.card-nameplate-title')?.getBoundingClientRect();
                const renameRect = left.querySelector('#rename-catgirl-btn')?.getBoundingClientRect();
                if (titleRect && renameRect && (renameRect.left - titleRect.right) > 16) {
                    issues.push(`rename pencil drifted: ${(renameRect.left - titleRect.right).toFixed(1)}px`);
                }
                document.querySelectorAll('.catgirl-panel-wrapper .panel-field-actions-bar button:not([hidden]), .catgirl-panel-wrapper .panel-runtime-card button:not([hidden])').forEach((btn) => {
                    const r = btn.getBoundingClientRect();
                    if (r.width === 0 || r.height === 0) return;
                    if (btn.scrollWidth > btn.clientWidth + 2) issues.push(`panel btn clipped: ${btn.textContent.trim()}`);
                    if (btn.scrollHeight > btn.clientHeight + 2) issues.push(`panel btn vertical overflow: ${btn.textContent.trim()}`);
                    if (r.right > wRect.right + 1) issues.push(`panel btn outside modal: ${btn.textContent.trim()}`);
                });
                const headerBar = document.querySelector('.catgirl-panel-wrapper .panel-header-bar');
                const tabsEl = headerBar ? headerBar.querySelector('.panel-tabs') : null;
                const closeBtnEl = headerBar ? headerBar.querySelector('.panel-close-btn') : null;
                const actionBar = document.querySelector('.catgirl-panel-wrapper .panel-field-actions-bar');
                const addBtnEl = actionBar ? actionBar.querySelector('#panel-add-catgirl-field-btn') : null;
                const aiBtnEl = actionBar ? actionBar.querySelector('#panel-ai-assist-catgirl-btn') : null;
                if (!tabsEl || !closeBtnEl || !addBtnEl || !aiBtnEl) {
                    issues.push('missing underline tabs or field action bar controls');
                } else {
                    const tR = tabsEl.getBoundingClientRect();
                    const cR = closeBtnEl.getBoundingClientRect();
                    const fR = addBtnEl.getBoundingClientRect();
                    const aR = aiBtnEl.getBoundingClientRect();
                    const cy = (r) => r.top + r.height / 2;
                    if (tR.right > cR.left - 12) {
                        issues.push('header tabs collide with close button');
                    }
                    if (Math.abs(cy(fR) - cy(aR)) > 4) {
                        issues.push('field action bar wrapped to multiple rows');
                    }
                    if (fR.height < 26 || fR.height > 30 || aR.height < 26 || aR.height > 30) {
                        issues.push(`field action button height off: ${fR.height.toFixed(1)} / ${aR.height.toFixed(1)}`);
                    }
                    if (aR.left <= fR.right || (aR.left - fR.right) > 20) {
                        issues.push(`field action bar order/gap bad: ${(aR.left - fR.right).toFixed(1)}`);
                    }
                }
                const voiceLabelEl = document.querySelector('.catgirl-panel-wrapper .panel-runtime-card .voice-row label');
                const voiceSelectEl = document.querySelector('.catgirl-panel-wrapper .panel-runtime-card .voice-select-header');
                const styleSelectEl = document.querySelector('.catgirl-panel-wrapper .panel-runtime-card [data-testid="character-personality-select"]');
                const voiceRegEl = document.querySelector('.catgirl-panel-wrapper .panel-runtime-card .voice-register-action');
                if (!voiceLabelEl || !voiceSelectEl || !styleSelectEl || !voiceRegEl) {
                    issues.push('missing runtime card controls');
                } else {
                    const vlR = voiceLabelEl.getBoundingClientRect();
                    const vsR = voiceSelectEl.getBoundingClientRect();
                    const ssR = styleSelectEl.getBoundingClientRect();
                    const vrR = voiceRegEl.getBoundingClientRect();
                    if (
                        Math.abs(ssR.left - vrR.left) > 1
                        || Math.abs(ssR.right - vrR.right) > 1
                        || Math.abs(ssR.width - vrR.width) > 1
                    ) {
                        issues.push(`card2 buttons misaligned: style(${ssR.left.toFixed(1)},${ssR.width.toFixed(1)}) vs voice(${vrR.left.toFixed(1)},${vrR.width.toFixed(1)})`);
                    }
                    if (ssR.height > 30 || vrR.height > 30) {
                        issues.push(`card2 buttons too tall: style=${ssR.height.toFixed(1)} voice=${vrR.height.toFixed(1)}`);
                    }
                    if (document.documentElement.lang === 'ru' && (ssR.width > 160 || vrR.width > 160)) {
                        issues.push(`ru card2 buttons too wide: style=${ssR.width.toFixed(1)} voice=${vrR.width.toFixed(1)}`);
                    }
                    if (vsR.top < vlR.bottom - 1 || vsR.right >= vrR.left) {
                        issues.push('voice pill geometry broken relative to label or register button');
                    }
                    if (vsR.width > 150) {
                        issues.push(`voice pill too wide: ${vsR.width.toFixed(1)}px`);
                    }
                }
                if (tabContent.scrollHeight > tabContent.clientHeight + 2) {
                    issues.push(`right dossier vertical overflow: ${tabContent.scrollHeight} > ${tabContent.clientHeight}`);
                }
                if (document.querySelectorAll('.catgirl-panel-wrapper .panel-dossier-head').length > 0) {
                    issues.push('duplicate settings head still rendered');
                }
                const dossierCard = document.querySelector('.catgirl-panel-wrapper .panel-dossier-card.nk-card');
                const runtimeCard = document.querySelector('.catgirl-panel-wrapper .panel-runtime-card.nk-card');
                if (!dossierCard || !runtimeCard) {
                    issues.push('missing dual grouping nk-cards');
                }
                const adv = runtimeCard ? runtimeCard.querySelector('details.panel-advanced-disclosure') : null;
                if (!adv || adv.getBoundingClientRect().bottom > tcRect.bottom + 1) {
                    issues.push('advanced disclosure missing from runtime card or clipped');
                }
                const publishTabText = document.querySelector('.catgirl-panel-wrapper .panel-tab[data-tab="steam"]')?.textContent?.trim() || '';
                const exportBtnText = left.querySelector('.export-btn')?.textContent?.trim() || '';
                const registerVoiceText = document.querySelector('.catgirl-panel-wrapper .voice-register-action')?.textContent?.trim() || '';
                const styleLabel = document.querySelector('.catgirl-panel-wrapper .personality-row label')?.textContent?.trim() || '';
                const selectBtnText = document.querySelector('.catgirl-panel-wrapper [data-testid="character-personality-select"]')?.textContent?.trim() || '';
                const panelText = wrapper.textContent || '';
                return { issues, publishTabText, exportBtnText, registerVoiceText, styleLabel, selectBtnText, panelText };
            }"""
        )
        assert not panel_report["issues"], f"[{lang}] panel issues: {panel_report['issues']}"
        assert panel_report["publishTabText"] == expected_copy["publish_tab"], f"[{lang}] {panel_report}"
        assert panel_report["exportBtnText"] == expected_copy["export_card"], f"[{lang}] {panel_report}"
        assert panel_report["registerVoiceText"] == expected_copy["register_voice"], f"[{lang}] {panel_report}"
        assert panel_report["styleLabel"] == expected_copy["setting"], f"[{lang}] {panel_report}"
        assert panel_report["selectBtnText"] == expected_copy["select"], f"[{lang}] {panel_report}"
        for forbidden in _FORBIDDEN_LEGACY_TERMS:
            assert forbidden not in panel_report["panelText"], f"[{lang}] legacy term {forbidden!r} in edit panel"

        page.locator("[data-testid='character-personality-select']").click()
        page.wait_for_selector("[data-testid='character-personality-overlay']:not([hidden])", timeout=5000)
        page.wait_for_timeout(100)
        onboarding_report = page.evaluate(
            """() => {
                const issues = [];
                const modal = document.querySelector('.character-personality-shell');
                if (!modal) {
                    issues.push('missing onboarding shell');
                } else if (modal.scrollWidth > modal.clientWidth + 2) {
                    issues.push('onboarding overflowX');
                }
                document.querySelectorAll('.character-personality-shell button:not([hidden])').forEach((btn) => {
                    const r = btn.getBoundingClientRect();
                    if (r.width === 0 || r.height === 0) return;
                    if (btn.scrollWidth > btn.clientWidth + 2) issues.push(`onboarding btn clipped: ${btn.textContent.trim()}`);
                });
                const eyebrowText = document.querySelector('.character-personality-shell [data-role="eyebrow"]')?.textContent?.trim() || '';
                const warningText = document.querySelector('.character-personality-shell [data-testid="character-personality-warning"]')?.textContent?.trim() || '';
                const tierLabels = Array.from(document.querySelectorAll('.character-personality-shell .character-personality-tier-label')).map((el) => el.textContent.trim());
                const modalText = modal ? (modal.textContent || '') : '';
                return { issues, eyebrowText, warningText, tierLabels, modalText };
            }"""
        )
        assert not onboarding_report["issues"], f"[{lang}] onboarding issues: {onboarding_report['issues']}"
        assert onboarding_report["eyebrowText"] == expected_copy["eyebrow"], f"[{lang}] {onboarding_report}"
        assert onboarding_report["warningText"] == expected_copy["warning_full"], f"[{lang}] {onboarding_report}"
        assert expected_copy["tier2"] in onboarding_report["tierLabels"], f"[{lang}] {onboarding_report}"
        for forbidden in _FORBIDDEN_LEGACY_TERMS:
            assert forbidden not in onboarding_report["modalText"], f"[{lang}] legacy term {forbidden!r} in onboarding"

        page.locator("[data-testid='character-personality-skip']").click()
        page.wait_for_selector("[data-testid='character-personality-overlay'][hidden]", state="attached", timeout=5000)
        page.locator(".panel-close-btn").click()
        page.wait_for_timeout(420)


@pytest.mark.frontend
@pytest.mark.parametrize("width", [1360, 1150, 800])
def test_character_card_panel_tab_switch_keeps_content_in_layout(page: Page, width: int):
    page.emulate_media(reduced_motion="no-preference")
    _mount_character_card_manager(page, viewport=(width, 720))
    page.locator(".chara-card-item").first.click()
    panel = page.locator(".catgirl-panel-wrapper.phase-expand")
    panel.wait_for()
    panel.locator("#character-card-layout").wait_for(state="attached")

    for tab in ("steam", "settings"):
        result = panel.evaluate(
            """async (panel, tab) => {
                const heights = [panel.offsetHeight];
                const deadline = performance.now() + 5000;
                const card = panel.querySelector('.catgirl-panel-left');
                const header = panel.querySelector('.panel-header-bar');
                const settingsTab = panel.querySelector('.panel-tab-settings');
                const publishTab = panel.querySelector('.panel-tab-steam');
                const target = panel.querySelector('.panel-tab-' + tab);
                panel.querySelector('.panel-tab[data-tab="' + tab + '"]').click();
                let slide = null;
                // Inspect a deterministic intermediate frame, even when the panel height stays constant.
                if (innerWidth < 1280) {
                    for (const animation of panel.getAnimations({subtree: true})) {
                        if (animation.effect.getTiming().iterations === Infinity) continue;
                        animation.currentTime = animation.effect.getTiming().duration * 0.4;
                    }
                    const face = card.getBoundingClientRect();
                    const bar = header.getBoundingClientRect();
                    const bounds = panel.getBoundingClientRect();
                    const stacked = innerWidth <= 960;
                    const edge = stacked ? face.bottom : face.right;
                    slide = {
                        visible: edge - (stacked ? bounds.top + panel.clientTop : bounds.left + panel.clientLeft),
                        size: stacked ? face.height : face.width,
                        gap: (stacked ? bar.top : bar.left) - edge,
                        headerOpacity: Number(getComputedStyle(header).opacity),
                        cardOpacity: Number(getComputedStyle(card).opacity),
                        pageGap: publishTab.getBoundingClientRect().left - settingsTab.getBoundingClientRect().right,
                    };
                }
                do {
                    const active = panel.querySelectorAll('.panel-tab-content.active');
                    if (active.length !== 1 || !active[0].offsetHeight) throw Error('Missing tab content: ' + tab);
                    if (performance.now() > deadline) throw Error('Tab switch did not finish: ' + tab);
                    heights.push(panel.offsetHeight);
                    await new Promise(requestAnimationFrame);
                } while (!target.classList.contains('active') || panel.getAnimations().length || card.getAnimations().length);
                return {
                    slide,
                    minHeight: Math.min(...heights),
                    smallerEndpoint: Math.min(heights[0], panel.offsetHeight),
                    cardVisible: card.offsetWidth > 0,
                };
            }""",
            tab,
        )
        assert result["minHeight"] >= result["smallerEndpoint"] - 1, (width, tab, result)
        assert result["cardVisible"] == (tab == "settings" or width >= 1280)
        if width < 1280:
            slide = result["slide"]
            assert 1 < slide["visible"] < slide["size"] - 1, slide
            assert abs(slide["gap"]) < 1 and abs(slide["pageGap"]) < 1, slide
            assert slide["headerOpacity"] == slide["cardOpacity"] == 1, slide


@pytest.mark.frontend
@pytest.mark.parametrize("width", [1360, 1150, 800])
def test_character_card_panel_can_reverse_a_pending_tab_switch(page: Page, width: int):
    page.emulate_media(reduced_motion="no-preference")
    _mount_character_card_manager(page, theme="dark", viewport=(width, 720))
    page.locator(".chara-card-item").first.click()
    panel = page.locator(".catgirl-panel-wrapper.phase-expand")
    panel.wait_for()
    panel.locator("#character-card-layout").wait_for(state="attached")
    jump = panel.evaluate(
        """panel => {
            const header = panel.querySelector('.panel-header-bar');
            const axis = innerWidth <= 960 ? 'top' : 'left';
            const start = header.getBoundingClientRect()[axis];
            panel.querySelector('[data-tab="steam"]').click();
            for (const animation of panel.getAnimations({subtree: true})) {
                if (animation.effect.getTiming().iterations !== Infinity) animation.currentTime = 45;
            }
            const before = header.getBoundingClientRect()[axis];
            if (!panel.querySelector('[data-tab="steam"].active')) throw Error('Publish not selected');
            if (innerWidth >= 1280) {
                if (!panel.querySelector('.panel-tab-settings.active.nk-swap-leaving')) throw Error('Not fading');
            } else if (!panel.querySelector('.catgirl-panel-left').getAnimations().length || before >= start) {
                throw Error('Slide not in progress');
            }
            panel.querySelector('[data-tab="settings"]').click();
            return Math.abs(header.getBoundingClientRect()[axis] - before);
        }"""
    )
    assert jump < 1
    page.wait_for_timeout(400)
    assert panel.locator('[data-tab="settings"].active').is_visible()
    assert panel.locator(".panel-tab-settings.active:not([inert])").is_visible()
    assert panel.locator(".catgirl-panel-left").is_visible()


@pytest.mark.frontend
@pytest.mark.parametrize(("change", "width"), [("resize", 1150), ("resize-preview", 800), ("reduce-motion", 1150)])
def test_character_card_panel_mid_slide_layout_change(page: Page, change: str, width: int):
    page.emulate_media(reduced_motion="no-preference")
    _mount_character_card_manager(page, viewport=(width, 720))
    page.locator(".chara-card-item").first.click()
    panel = page.locator(".catgirl-panel-wrapper.phase-expand")
    panel.locator("#character-card-layout").wait_for(state="attached")
    panel.evaluate(
        """panel => {
            panel.querySelector('[data-tab="steam"]').click();
            for (const animation of panel.getAnimations({subtree: true})) {
                if (animation.constructor !== Animation) continue;
                animation.pause();
                animation.currentTime = animation.effect.getTiming().duration * 0.4;
            }
        }"""
    )
    card = panel.locator(".catgirl-panel-left")
    assert card.evaluate("el => el.getAnimations().length") == 1
    if change == "resize":
        page.set_viewport_size({"width": 1149, "height": 720})
        page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        assert card.evaluate("el => el.getAnimations().length") == 1
        page.set_viewport_size({"width": 1280, "height": 720})
        page.wait_for_selector(".catgirl-panel-wrapper:not(.steam-compact-card-hidden)")
        assert panel.locator(".panel-tab-steam.active").is_visible()
    elif change == "resize-preview":
        # Keep the real resize listener and record the dimensions passed to the renderer.
        page.evaluate(
            """async () => {
                window.Live2DManager ??= class {};
                live2dPreviewManager = { pixi_app: { renderer: {
                    resize(w, h) { window.previewSize = [w, h]; }
                } } };
                await initLive2DPreview();
                if (!live2dPreviewManager?._previewResizeHandlerBound) throw Error('Missing resize listener');
            }"""
        )
        page.set_viewport_size({"width": 720, "height": 720})
        card.wait_for(state="hidden")
        page.evaluate("() => new Promise(requestAnimationFrame)")
        preview = panel.locator("#live2d-preview-content")
        assert preview.is_visible()
        assert page.evaluate("window.previewSize") == preview.evaluate("el => [el.clientWidth, el.clientHeight]")
    else:
        page.emulate_media(reduced_motion="reduce")
        panel.locator('[data-tab="settings"]').dispatch_event("click")
        assert panel.locator(".panel-tab-settings.active").is_visible()
        assert panel.locator(".panel-tab-steam").is_hidden()
    assert card.evaluate("el => el.getAnimations().length") == 0
    assert card.is_visible() == (change != "resize-preview")


@pytest.mark.frontend
def test_character_card_panel_early_publish_with_reduced_motion(page: Page):
    page.emulate_media(reduced_motion="reduce")
    _mount_character_card_manager(page, viewport=(1150, 720))
    page.clock.install()
    page.clock.pause_at(page.evaluate("Date.now() + 1000"))
    page.evaluate(
        """() => {
            window.loadLive2DModelByName = (_, model) => { window.previewModel = model?.name; };
            openCatgirlPanel({name: 'Test', rawData: {
                '性格': '长文本'.repeat(100), '描述': 'Original', live2d: 'TestModel'
            }});
        }"""
    )
    page.clock.run_for(600)
    panel = page.locator(".catgirl-panel-wrapper.phase-expand")
    assert panel.is_visible()
    assert panel.locator("#character-card-layout").count() == 0
    panel.locator('[data-tab="steam"]').dispatch_event("click")
    description = panel.locator(".panel-tab-steam.active #character-card-description")
    assert description.is_visible()
    assert description.input_value() == "Original"
    description.fill("Draft")
    # Let the deferred panel initialization and textarea measurement run while Settings is hidden.
    page.clock.run_for(550)
    page.clock.resume()
    assert description.input_value() == "Draft"
    upload = panel.locator("#upload-to-workshop-btn")
    assert upload.is_disabled()
    page.evaluate(
        """() => {
            const card = window.characterCards.find(c => c.id === currentCharacterCardId);
            card.rawData = {...card.rawData, '性格': 'Updated setting'};
            availableModels = [{name: 'TestModel'}];
            refreshExpandedCardAfterScan(characterCardLoadSequence);
        }"""
    )
    assert upload.is_enabled()
    assert page.evaluate("window.previewModel") == "TestModel"
    assert "Updated setting" in panel.locator("#card-info-dynamic-content").inner_text()
    assert description.input_value() == "Draft"
    panel.locator('[data-tab="settings"]').click()
    field = panel.locator('.panel-tab-settings.active textarea[name="性格"]')
    assert field.is_visible()
    assert field.evaluate("(field) => getComputedStyle(field).overflowY") == "auto"


@pytest.mark.frontend
def test_character_card_short_fields_keep_the_panel_scrollbar(page: Page):
    _mount_character_card_manager(page)
    page.evaluate("""() => openCatgirlPanel({
        name: 'Test',
        rawData: Object.fromEntries(Array.from({length: 24}, (_, i) => ['设定' + i, '短文本']))
    })""")
    panel = page.locator(".catgirl-panel-wrapper.phase-expand .panel-tab-settings.active")
    row = panel.locator(".panel-profile-fields-list .setting-field-row").first
    field = row.locator("textarea")
    field.wait_for()
    assert panel.evaluate("el => el.scrollHeight > el.clientHeight")
    assert field.evaluate("el => el.scrollHeight <= el.clientHeight + 1")
    bar = page.locator(".nk-floatbar--y.is-on")
    for target in (field, row.locator("label")):
        page.mouse.move(5, 5)
        bar.wait_for(state="detached", timeout=2000)
        target.hover()
        bar.wait_for(timeout=2000)
        assert bar.bounding_box()["height"] == pytest.approx(panel.bounding_box()["height"] - 6, abs=1)


@pytest.mark.frontend
def test_character_card_field_gaps_do_not_show_the_panel_scrollbar(page: Page):
    _mount_character_card_manager(page)
    page.evaluate("""() => openCatgirlPanel({
        name: 'Test',
        rawData: Object.fromEntries(Array.from({length: 10}, (_, i) => ['设定' + i, '长文本'.repeat(120)]))
    })""")
    panel = page.locator(".catgirl-panel-wrapper.phase-expand .panel-tab-settings.active")
    fields = panel.locator(".panel-profile-fields-list textarea")
    bar = page.locator(".nk-floatbar--y.is-on")
    fields.first.hover()
    bar.wait_for()
    first = fields.first.bounding_box()
    second = fields.nth(1).bounding_box()
    gap_x = first["x"] + first["width"] / 2
    gap_y = (first["y"] + first["height"] + second["y"]) / 2
    assert panel.evaluate("el => el.scrollHeight > el.clientHeight")

    for field in (fields.nth(1), fields.first):
        page.mouse.move(gap_x, gap_y)
        bar.wait_for(state="detached", timeout=1500)
        field.hover()
        bar.wait_for()
        track = bar.bounding_box()
        box = field.bounding_box()
        assert box["y"] <= track["y"] < track["y"] + track["height"] <= box["y"] + box["height"]

    # A wheel gesture in that same gap still scrolls the panel and shows its thumb.
    page.mouse.move(gap_x, gap_y)
    bar.wait_for(state="detached", timeout=1500)
    row_height = second["y"] - first["y"]
    page.mouse.wheel(0, row_height)
    page.wait_for_function(
        "dy => Math.abs(document.querySelector('.panel-tab-settings.active').scrollTop - dy) < 1", arg=row_height
    )
    page.locator(".nk-floatbar--y.is-active").wait_for()
    assert bar.bounding_box()["height"] > first["height"]

    # Jump straight to the panel thumb. Expiring wheel activity must not hide and re-show it.
    thumb = bar.locator(".nk-floatbar__thumb").bounding_box()
    page.mouse.move(thumb["x"] + thumb["width"] / 2, thumb["y"] + thumb["height"] / 2)
    assert bar.locator(".nk-floatbar__thumb:hover").count() == 1
    bar.evaluate("""el => {
        window.panelBarHidden = false;
        new MutationObserver(() => {
            if (!el.classList.contains('is-on')) window.panelBarHidden = true;
        }).observe(el, {attributes: true, attributeFilter: ['class']});
    }""")
    page.locator(".nk-floatbar--y.is-active").wait_for(state="detached", timeout=2500)
    assert page.evaluate("window.panelBarHidden") is False
    assert bar.bounding_box()["height"] > first["height"]


@pytest.mark.frontend
def test_character_card_panel_saved_settings_refresh_publish_preview_before_model_scan(page: Page):
    page.emulate_media(reduced_motion="reduce")
    _mount_character_card_manager(page, viewport=(1150, 720))
    page.evaluate("""() => openCatgirlPanel(window.characterCards.find(c => c.name === '星野'))""")
    panel = page.locator(".catgirl-panel-wrapper.phase-expand")
    publish = panel.locator('[data-tab="steam"]')
    publish.click()
    preview = panel.locator("#card-info-dynamic-content")
    assert MOCK_CHARACTERS["猫娘"]["星野"]["性格"] in preview.inner_text()
    description = panel.locator("#character-card-description")
    description.fill("Draft")
    panel.locator('[data-tab="settings"]').click()
    page.evaluate("() => { window.scanModels = () => new Promise(() => {}); }")
    assert panel.locator(".panel-tab-settings form").evaluate(
        """form => {
            form.querySelector('textarea[name="性格"]').value = 'Saved setting';
            return saveCatgirlFromPanel(form, '星野', false);
        }"""
    )
    publish.click()
    assert "Saved setting" in preview.inner_text()
    assert description.input_value() == "Draft"


@pytest.mark.frontend
def test_character_card_manager_review_regressions_compact_publish_a11y_and_onboarding(page: Page):
    """Verify PR 4747 review fixes: compact API key access, Publish tab vertical stacking, a11y attributes, docked tabindex, and onboarding z-index."""
    _mount_character_card_manager(page, theme="light", viewport=(800, 720))

    # 1. At 800px compact width, .workshop-integration-info must stay reachable so #api-key-settings-btn can be opened.
    page.locator(".sidebar-guide-summary").click()
    compact_api_rect = page.evaluate(
        """() => {
            const btn = document.getElementById('api-key-settings-btn');
            if (!btn) return null;
            const r = btn.getBoundingClientRect();
            return { width: r.width, height: r.height, visible: getComputedStyle(btn).display !== 'none' };
        }"""
    )
    assert compact_api_rect and compact_api_rect["visible"] and compact_api_rect["width"] > 20 and compact_api_rect["height"] > 16, compact_api_rect

    # 2. Open a saved card at 800px to verify docked name input tabIndex=-1 and paired button alignment.
    page.locator(".chara-card-item").first.click()
    page.wait_for_selector(".catgirl-panel-wrapper.phase-expand", timeout=5000)
    panel_compact_state = page.evaluate(
        """() => {
            const nameInput = document.querySelector('.catgirl-panel-wrapper .profile-row.is-docked-to-nameplate input[name="档案名"]');
            const pairedEdit = document.querySelector('.catgirl-panel-wrapper .setting-field-row.is-paired-half .setting-field-edit-btn');
            const pairedDel = document.querySelector('.catgirl-panel-wrapper .setting-field-row.is-paired-half .setting-field-delete.nk-btn');
            return {
                dockedTabIndex: nameInput ? nameInput.tabIndex : null,
                dockedDisabled: nameInput ? nameInput.disabled : null,
                pairedEditTransform: pairedEdit ? getComputedStyle(pairedEdit).transform : null,
                pairedDelTransform: pairedDel ? getComputedStyle(pairedDel).transform : null,
            };
        }"""
    )
    assert panel_compact_state["dockedTabIndex"] == -1, panel_compact_state
    assert panel_compact_state["dockedDisabled"] is False, panel_compact_state
    assert panel_compact_state["pairedEditTransform"] == "none", panel_compact_state
    assert panel_compact_state["pairedDelTransform"] == "none", panel_compact_state

    # 3. Switch to desktop 1280x820 while still on Settings tab: verify onboarding overlay z-index > 100000 and single static stylesheet link.
    page.set_viewport_size({"width": 1280, "height": 820})
    page.wait_for_timeout(80)
    page.locator("[data-testid='character-personality-select']").click()
    page.wait_for_selector("[data-testid='character-personality-overlay']:not([hidden])", timeout=5000)
    onboarding_check = page.evaluate(
        """() => ({
            zIndex: Number(getComputedStyle(document.querySelector('[data-testid="character-personality-overlay"]')).zIndex),
            onboardingStyleLinks: document.querySelectorAll('link[href*="character_personality_onboarding.css"]').length,
            staticStyleId: Boolean(document.getElementById('character-personality-onboarding-style')),
        })"""
    )
    assert onboarding_check["zIndex"] > 100000, onboarding_check
    assert onboarding_check["onboardingStyleLinks"] == 1, onboarding_check
    assert onboarding_check["staticStyleId"] is True, onboarding_check
    page.locator("[data-testid='character-personality-skip']").click()
    page.wait_for_selector("[data-testid='character-personality-overlay'][hidden]", state="attached", timeout=5000)

    # 4. Editing a paired short field past 14 chars must not jump mid-typing, and must reflow cleanly on blur/change.
    first_paired = page.locator(".catgirl-panel-wrapper .panel-profile-fields-list .setting-field-row.is-paired-half").first
    first_paired_ta = first_paired.locator("textarea")
    first_paired_ta.focus()
    first_paired_ta.fill("超过十四个字符的长昵称内容测试避免输入跳动")
    paired_while_typing = first_paired.evaluate("(row) => row.classList.contains('is-paired-half')")
    assert paired_while_typing is True
    first_paired_ta.blur()
    paired_after_blur = page.evaluate(
        """() => {
            const ta = document.querySelector('.catgirl-panel-wrapper .panel-profile-fields-list .setting-field-row textarea');
            const row = ta ? ta.closest('.setting-field-row') : null;
            return row ? row.classList.contains('is-paired-half') : null;
        }"""
    )
    assert paired_after_blur is False

    # 5. Open the Publish tab: .character-card-layout must stack vertically (column), not row.
    page.locator('.catgirl-panel-wrapper .panel-tab[data-tab="steam"]').click()
    page.wait_for_selector(".catgirl-panel-wrapper .panel-tab-steam.active #character-card-layout", timeout=5000)
    publish_state = page.evaluate(
        """() => {
            const layout = document.getElementById('character-card-layout');
            const topRow = layout?.querySelector('.character-card-top-row');
            const bottomRow = layout?.querySelector('.character-card-bottom-row');
            const topRect = topRow ? topRow.getBoundingClientRect() : null;
            const bottomRect = bottomRow ? bottomRow.getBoundingClientRect() : null;
            return {
                flexDirection: layout ? getComputedStyle(layout).flexDirection : null,
                stackedVertically: Boolean(topRect && bottomRect && bottomRect.top >= topRect.bottom - 1),
                overflowX: layout ? (layout.scrollWidth > layout.clientWidth + 2) : null,
            };
        }"""
    )
    assert publish_state == {"flexDirection": "column", "stackedVertically": True, "overflowX": False}, publish_state
    page.locator(".panel-close-btn").click()
    page.wait_for_timeout(420)

    # 6. New-role nameplate placeholder carries data-i18n, refreshes on localechange, and drops data-i18n when typed; particle shadow color keeps 35% alpha.
    page.locator(".chara-add-btn").click()
    page.wait_for_selector(".catgirl-panel-wrapper.phase-expand", timeout=5000)
    new_panel_check = page.evaluate(
        """() => {
            const title = document.querySelector('.catgirl-panel-wrapper #card-nameplate .card-nameplate-title');
            const initialAttr = title ? title.getAttribute('data-i18n') : null;
            const prevT = window.t;
            const prevLang = window.i18n ? window.i18n.language : '';
            window.t = (key, fallback) => (key === 'character.profileName' ? 'Profile Name EN' : (prevT ? prevT(key, fallback) : fallback));
            if (window.i18n) window.i18n.language = 'en';
            window.dispatchEvent(new Event('localechange'));
            const afterLocaleText = title ? title.textContent.trim() : '';
            const afterLocaleAttr = title ? title.getAttribute('data-i18n') : null;
            const nameInput = document.querySelector('.catgirl-panel-wrapper input[name="档案名"]');
            nameInput.value = '自定义新猫娘';
            nameInput.dispatchEvent(new Event('input', { bubbles: true }));
            const afterInputText = title ? title.textContent.trim() : '';
            const afterInputAttr = title ? title.getAttribute('data-i18n') : null;
            window.t = prevT;
            if (window.i18n) window.i18n.language = prevLang;
            return {
                initialAttr,
                afterLocaleText,
                afterLocaleAttr,
                afterInputText,
                afterInputAttr,
                shadowHex: typeof _formatParticleShadowColor === 'function' ? _formatParticleShadowColor('#40c5f1') : null,
            };
        }"""
    )
    assert new_panel_check == {
        "initialAttr": "character.profileName",
        "afterLocaleText": "Profile Name EN",
        "afterLocaleAttr": "character.profileName",
        "afterInputText": "自定义新猫娘",
        "afterInputAttr": None,
        "shadowHex": "rgba(64, 197, 241, 0.35)",
    }, new_panel_check
    page.locator(".panel-close-btn").click()
    page.wait_for_timeout(420)

    # 7. Tab switching updates aria-selected in both directions; modal close buttons carry i18n title/aria bindings.
    page.locator("#workshop-tabs .tab").nth(1).click()
    page.wait_for_timeout(160)
    tab_a11y = page.evaluate(
        """() => ({
            tabsAfterSub: Array.from(document.querySelectorAll('#workshop-tabs .tab')).map((el) => ({
                active: el.classList.contains('active'),
                selected: el.getAttribute('aria-selected'),
            })),
            detailsClose: {
                titleKey: document.querySelector('#itemDetailsModal .modal-close')?.getAttribute('data-i18n-title'),
                ariaKey: document.querySelector('#itemDetailsModal .modal-close')?.getAttribute('data-i18n-aria'),
            },
            uploadClose: {
                titleKey: document.querySelector('#uploadToWorkshopModal .modal-close')?.getAttribute('data-i18n-title'),
                ariaKey: document.querySelector('#uploadToWorkshopModal .modal-close')?.getAttribute('data-i18n-aria'),
            },
        })"""
    )
    assert tab_a11y["tabsAfterSub"] == [
        {"active": False, "selected": "false"},
        {"active": True, "selected": "true"},
    ], tab_a11y
    assert tab_a11y["detailsClose"] == {"titleKey": "common.close", "ariaKey": "common.close"}, tab_a11y
    assert tab_a11y["uploadClose"] == {"titleKey": "common.close", "ariaKey": "common.close"}, tab_a11y

    page.evaluate("() => window.switchTab('character-cards-content')")
    tabs_after_cards = page.evaluate(
        """() => Array.from(document.querySelectorAll('#workshop-tabs .tab')).map((el) => ({
            active: el.classList.contains('active'),
            selected: el.getAttribute('aria-selected'),
        }))"""
    )
    assert tabs_after_cards == [
        {"active": True, "selected": "true"},
        {"active": False, "selected": "false"},
    ], tabs_after_cards
