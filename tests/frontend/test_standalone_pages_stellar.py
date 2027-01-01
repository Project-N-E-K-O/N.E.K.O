"""Stellar Window (Qingchuang & Xinghui) contract tests for redesigned standalone pages.

Covers the standalone pages migrated onto static/css/neko-ui.css +
static/css/neko-page.css:
  - /theater (templates/theater.html)
  - /cloudsave_manager (templates/cloudsave_manager.html)
  - /voice_identity (templates/voice_identity.html)
  - /voice_clone (templates/voice_clone.html)
  - /api_key (templates/api_key_settings.html), the AI service page
"""

from __future__ import annotations

import json
import mimetypes
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

import jinja2
import pytest
from playwright.sync_api import Locator, Page, expect

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = jinja2.Environment(
    loader=jinja2.FileSystemLoader(str(ROOT / "templates")),
    autoescape=jinja2.select_autoescape(["html"]),
)

THEATER_STORIES = {
    "ok": True,
    "character_id": "stellar-char-1",
    "stories": [
        {
            "story_id": "rain_alley_letter",
            "title": "雨巷来信",
            "author": "N.E.K.O",
            "language": "zh-CN",
            "revision": 2,
            "display_intro": {
                "background": "多年后回到雨季小镇，旧花店里仍留着一封未寄出的信。",
                "player_identity": "回乡整理旧屋的故人。",
                "catgirl_identity": "守着花店与旧信的店主。",
            },
        },
        {
            "story_id": "midnight_observatory",
            "title": "午夜天文台",
            "author": "N.E.K.O",
            "language": "zh-CN",
            "revision": 1,
            "display_intro": {
                "background": "停电的山顶天文台里，只有星图仪还在缓慢转动。",
                "player_identity": "前来维修仪器的值班员。",
                "catgirl_identity": "记录流星雨的观测员。",
            },
        },
    ],
}

THEATER_MEMORIES = {
    "ok": True,
    "archives": [
        {
            "archive_id": "arch-1",
            "story_id": "rain_alley_letter",
            "story_title": "雨巷来信",
            "ending_title": "晴窗之后",
            "ending_id": "end-sunny",
            "created_at": "2026-12-07T08:30:00Z",
            "pinned": True,
            "summary": "雨停后，两人在窗边读完了那封信。",
        }
    ],
}

CLOUDSAVE_SUMMARY = {
    "provider_available": True,
    "provider_name": "steam_auto_cloud",
    "current_character_name": "小葵",
    "steam_auto_cloud": {
        "backend": "steam_auto_cloud",
        "session_ready": True,
        "snapshot_sequence_number": 7,
        "snapshot_exported_at_utc": "2026-12-07T12:00:00Z",
        "manual_download_required": False,
    },
    "items": [
        {
            "character_name": "小葵",
            "sync_status": "in_sync",
            "available_actions": ["upload", "download"],
            "has_local": True,
            "has_cloud": True,
            "local_updated_at": "2026-12-07T11:50:00Z",
            "cloud_updated_at": "2026-12-07T12:00:00Z",
            "local_summary": {"memory_count": 42, "model_source": "builtin"},
            "cloud_summary": {"memory_count": 42, "model_source": "builtin"},
            "warnings": [],
            "resource_sources": [],
        },
        {
            "character_name": "星野",
            "sync_status": "cloud_newer",
            "available_actions": ["upload", "download"],
            "has_local": True,
            "has_cloud": True,
            "local_updated_at": "2026-12-06T09:00:00Z",
            "cloud_updated_at": "2026-12-07T10:15:00Z",
            "local_summary": {"memory_count": 18, "model_source": "local_import"},
            "cloud_summary": {"memory_count": 25, "model_source": "local_import"},
            "warnings": ["LOCAL_CONTAINS_CUSTOM_RESOURCES"],
            "resource_sources": ["local_import"],
        },
    ],
}

VOICE_IDENTITY_STATUS = {
    "has_profile": True,
    "requested_enabled": True,
    "effective_enabled": True,
    "runtime_mode": "enforce",
    "effective_reason": "ready",
    "profile_updated_at": "2026-12-07T10:00:00Z",
    "threshold": 0.65,
    "wake_word_enabled": True,
    "enrollment": None,
}

VOICE_IDENTITY_READINESS = {
    "ready": True,
    "state": "ready",
    "models": [
        {"id": "speaker_embedding", "installed": True, "status": "ready"},
    ],
}

VOICE_CLONE_API_PROVIDERS = {
    "success": True,
    "api_key_registry": {
        "qwen": {"config_field": "assistApiKeyQwen", "restricted": False},
        "minimax": {"config_field": "assistApiKeyMinimax", "restricted": False},
        "elevenlabs": {"config_field": "assistApiKeyElevenlabs", "restricted": True},
        "mimo": {"config_field": "assistApiKeyMimo", "restricted": False},
    },
    "tts_providers": [
        {
            "key": "cosyvoice",
            "aliases": [],
            "capabilities": ["clone", "design"],
            "voice_design": {
                "prompt_min": None,
                "prompt_max": 500,
                "prefix_max": 10,
                "prefix_pattern": "^[A-Za-z0-9]+$",
                "language_hints": ["ch", "en"],
            },
            "voice_management": {"manual_import": True, "remote_list": True},
        },
        {
            "key": "minimax",
            "aliases": ["minimax_intl"],
            "capabilities": ["clone", "design"],
            "voice_design": {},
            "voice_management": {"manual_import": True, "remote_list": True},
        },
        {
            "key": "elevenlabs",
            "aliases": [],
            "capabilities": ["clone", "design"],
            "voice_design": {"prompt_min": 20, "prompt_max": 1000},
        },
        {
            "key": "mimo",
            "aliases": [],
            "capabilities": ["clone", "design", "preset"],
            "voice_design": {},
        },
    ],
}

VOICE_CLONE_VOICES = {
    "voices": {
        "voice-stellar-1": {
            "prefix": "xiaokui",
            "provider": "cosyvoice",
            "voice_id": "voice-stellar-1",
            "created_at": "2026-12-07T09:00:00Z",
            "preview_available": True,
        },
        "voice-stellar-2": {
            "prefix": "xingye",
            "provider": "minimax",
            "voice_id": "voice-stellar-2",
            "created_at": "2026-12-07T09:30:00Z",
            "preview_available": True,
        },
    }
}

def _api_key_page_api(*, own_key: bool = False, custom: bool = False, key_missing: bool = False, subscriptions: bool = False) -> dict:
    """Mock answers for the AI service page, built from config/api_providers.json.

    The default is the free line. ``own_key`` is one paid provider whose key is
    saved (the backend only ever sends the mask); ``custom`` also turns on the
    per-feature model switch so the twelve model cards render; ``key_missing``
    leaves that provider's key empty, which is what a fresh install looks like;
    ``subscriptions`` lists the plans of the same file, none of them switched on.
    No real key appears.
    """
    cfg = json.loads((ROOT / "config" / "api_providers.json").read_text(encoding="utf-8"))
    core, assist = cfg["core_api_providers"], cfg["assist_api_providers"]
    mask = "__NEKO_SECRET_MASKED__"
    shown = "DEM***********************EMO"

    def brief(table, *, skip_slot_only=False):
        return [
            {"key": item.get("key", key), "name": item.get("name", key), "description": item.get("description", "")}
            for key, item in table.items()
            if not (skip_slot_only and item.get("model_slot_only"))
        ]

    def tts(key, **extra):
        entry = {
            "key": key, "aliases": [], "kind": "http", "capabilities": ["preset"], "voice_design": None,
            "voice_management": None, "tts_dropdown_only": False, "tts_config_visible": True,
            "default_url": "", "default_model": "", "default_voice": "", "url_field": "ttsModelUrl",
            "model_field": "ttsModelId", "voice_field": "ttsVoiceId", "api_key_field": "ttsModelApiKey",
            "editable_endpoint": False, "probe_kind": "http_tts", "probe_sub_type": key, "probe_ws_path": "",
        }
        entry.update(extra)
        return entry

    providers = {
        "success": True,
        "core_api_providers": brief(core),
        "assist_api_providers": brief(assist, skip_slot_only=True),
        "core_api_providers_full": core,
        "assist_api_providers_full": assist,
        "keybook_api_providers_full": cfg.get("keybook_api_providers", {}),
        "api_key_registry": cfg.get("api_key_registry", {}),
        "assist_model_defaults": {},
        "tts_providers": [
            tts("gptsovits", tts_dropdown_only=True, editable_endpoint=True, default_url="http://127.0.0.1:9881"),
            tts("custom", editable_endpoint=True, tts_config_visible=False),
            tts("cosyvoice", default_model="cosyvoice-v3-flash", probe_kind="ws_handshake", tts_config_visible=False),
        ],
        "asr_slot_vendors": [
            {"key": "qwen", "protocol": "openai", "default_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
             "default_model": "qwen3-asr-flash", "url_editable": False, "key_source": "key_book",
             "filters_models": True, "transports": ["request"]},
            {"key": "custom", "protocol": "openai", "default_url": "", "default_model": "", "url_editable": True,
             "key_source": "slot", "filters_models": False, "transports": ["request"]},
        ],
        "image_providers": {
            "qwen": {"name": "Qwen (Beijing)", "protocol": "dashscope", "base_url": "https://dashscope.aliyuncs.com",
                     "model": "wanx2.1-t2i-turbo", "key_field": "assistApiKeyQwen"},
            "custom": {"name": "OpenAI-compatible", "protocol": "openai", "base_url": "", "model": "", "key_field": ""},
        },
    }
    config = {
        "success": True, "api_key": "free-access", "api_key_display": "", "assist_api_key_display": "",
        "coreApi": "free", "effectiveCoreApi": "free", "assistApi": "free", "enableCustomApi": False,
        "useMimoTokenPlan": False, "disableTts": False, "supportsIndependentAsr": True,
        "resolvedProviderUrls": {}, "apiProtocolMigrationNotices": [],
    }
    if own_key or custom:
        config.update(
            api_key=mask, api_key_display=shown, coreApi="qwen", effectiveCoreApi="qwen", assistApi="qwen",
            assistApiKeyQwen=mask, assist_api_key_display=shown,
        )
    if custom:
        config.update(
            enableCustomApi=True, conversationModelProvider="qwen",
            conversationModelUrl="https://dashscope.aliyuncs.com/compatible-mode/v1",
            conversationModelId="qwen3.8-flash", conversationModelApiKey=mask,
            recognitionModelProvider="custom", recognitionModelUrl="http://192.168.1.20:11434/v1",
            recognitionModelId="qwen3:8b", recognitionModelApiKey="",
        )
    if key_missing:
        config.update(
            api_key="", api_key_display="", coreApi="qwen", effectiveCoreApi="qwen", assistApi="qwen",
            assistApiKeyQwen="", assist_api_key_display="",
        )
    plans = []
    if subscriptions:
        for plan_id, raw in cfg.get("subscription_plans", {}).items():
            regions = list((raw.get("regions") or {}).keys())
            models = raw.get("models")
            plans.append({
                "id": plan_id, "name": raw.get("name", plan_id), "auth": raw.get("auth", "api_key"),
                "tiers": list(raw.get("tiers", [])), "models": models if models == "account" else list(models or []),
                "default_models": dict(raw.get("default_models", {})),
                "fetch_models": models == "account" or bool(raw.get("fetch_models", False)),
                "regions": regions, "default_region": raw.get("default_region", regions[0] if regions else ""),
                "key_prefix": raw.get("key_prefix", ""), "uses_general_provider_key": bool(raw.get("key_fallback")),
                "verified": bool(raw.get("verified", False)), "info_url": raw.get("info_url", ""), "ready": False,
            })
    tier_names = ("conversation", "memory", "recognition", "agent", "agent_small", "agent_advanced", "game_main", "game_summary", "game_recognition")
    subscription_state = {
        "success": True, "plans": plans, "features": [],
        "state": {"plans": {plan["id"]: {"enabled": False, "tiers": {}, "has_key": False, "region": ""} for plan in plans}},
        "tiers": {name: {"assigned_to": None, "claimed_by": None, "effective": None, "own_setting": False} for name in tier_names},
    }
    return {
        "/api/config/api_providers": providers,
        "/api/config/core_api": config,
        "/api/config/page_config": {"success": True, "lanlan_name": "小葵", "master_name": ""},
        "/api/config/steam_language": {"success": False},
        "/api/config/subscriptions": subscription_state,
        "/api/config/chatgpt/status": {"accounts": [], "active": "", "login_status": "idle", "error": ""},
    }


PAGE_SPECS = {
    "theater": {
        "template": "theater.html",
        "path": "/theater",
        "context": {
            "static_asset_version": "stellar-test",
            "request": SimpleNamespace(query_params={}),
        },
        "ready_selector": '.theater-story-card[aria-selected="true"]',
        "title_selector": ".theater-title-copy h2",
    },
    "cloudsave_manager": {
        "template": "cloudsave_manager.html",
        "path": "/cloudsave_manager",
        "context": {"static_asset_version": "stellar-test", "lanlan_name": "小葵"},
        "ready_selector": ".cloudsave-item",
        "title_selector": ".nk-page-header__title",
    },
    "voice_identity": {
        "template": "voice_identity.html",
        "path": "/voice_identity",
        "context": {"static_asset_version": "stellar-test"},
        "ready_selector": "#voice-identity-profile-controls:not([hidden])",
        "title_selector": ".voice-identity-header h2",
    },
    "voice_clone": {
        "template": "voice_clone.html",
        "path": "/voice_clone",
        "context": {"static_asset_version": "stellar-test"},
        "ready_selector": ".voice-list-item",
        "title_selector": ".container-header h2",
    },
    "api_key": {
        "template": "api_key_settings.html",
        "path": "/api_key",
        "context": {"static_asset_version": "stellar-test"},
        # The home screen is built once the settings script has loaded the config.
        "ready_selector": '#ai-main[data-view="home"] .nk-statepill:not([hidden])',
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
    include_csrf: bool = True,
    ready_selector: str | None = None,
    settle_ms: int = 180,
    voice_resources: dict | None = None,
    voice_status: dict | None = None,
    voice_status_fail: bool = False,
    cloudsave_summary: dict | None = None,
    api_providers: dict | None = None,
    keep_voice_guide_open: bool = False,
    theater_active_session: dict | None = None,
    api_key_api: dict | None = None,
    lang: str = "zh-CN",
) -> None:
    spec = PAGE_SPECS[page_key]
    if page_key == "api_key" and api_key_api is None:
        api_key_api = _api_key_page_api()
    html = TEMPLATES.get_template(spec["template"]).render(**spec["context"])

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

        # Mock API responses for the standalone pages.
        if api_key_api is not None and path in api_key_api:
            payload = api_key_api[path]
        elif path == "/api/theater-numeric/stories":
            payload = THEATER_STORIES
        elif path == "/api/theater-numeric/session/active":
            if theater_active_session is not None:
                payload = {"ok": True, "resumed": True, "session": theater_active_session}
            else:
                route.fulfill(
                    status=404,
                    content_type="application/json",
                    body=json.dumps({"ok": False, "reason": "numeric_session_not_found"}),
                )
                return
        elif theater_active_session is not None and path.startswith("/api/theater-numeric/session/"):
            payload = {"ok": True, "session": theater_active_session}
        elif path == "/api/theater-numeric/memory/archives":
            payload = THEATER_MEMORIES
        elif path == "/api/cloudsave/summary":
            payload = cloudsave_summary if cloudsave_summary is not None else CLOUDSAVE_SUMMARY
        elif path == "/api/voice-identity/csrf":
            payload = {"csrf_token": "stellar-csrf-token"}
        elif path == "/api/voice-identity/status":
            if voice_status_fail:
                route.fulfill(
                    status=500,
                    content_type="application/json",
                    body=json.dumps({"detail": "backend_unreachable"}),
                )
                return
            payload = voice_status if voice_status is not None else VOICE_IDENTITY_STATUS
        elif path == "/api/voice-identity/resources":
            if voice_status_fail:
                route.fulfill(
                    status=500,
                    content_type="application/json",
                    body=json.dumps({"detail": "backend_unreachable"}),
                )
                return
            payload = voice_resources if voice_resources is not None else {
                "can_enroll": False,
                "wake_enabled": False,
                "resources": {
                    "campp": {"required": True, "state": "unloaded"},
                    "silero": {"required": True, "state": "unloaded"},
                    "noise_reduction": {"required": False, "state": "ready"},
                },
            }
        elif path == "/api/voice-identity/readiness":
            payload = VOICE_IDENTITY_READINESS
        elif path == "/api/voice-identity/models/status":
            payload = VOICE_IDENTITY_READINESS
        elif path == "/api/config/page_config":
            payload = {"lanlan_name": "小葵", "language": "zh-CN"}
            if include_csrf:
                payload["autostart_csrf_token"] = "stellar-csrf-token"
        elif path == "/api/config/steam_language":
            payload = {
                "success": True,
                "steam_language": "schinese",
                "i18n_language": "zh-CN",
                "ip_country": "CN",
                "is_mainland_china": True,
            }
        elif path == "/api/config/api_providers":
            payload = api_providers if api_providers is not None else VOICE_CLONE_API_PROVIDERS
        elif path == "/api/config/core_api":
            payload = {
                "success": True,
                "coreApi": "qwen",
                "assistApi": "qwen",
                "assistApiKeyQwen": "sk-stellar-test",
                "assistApiKeyMinimax": "sk-minimax-test",
                "enableCustomApi": False,
                "ttsModelProvider": "follow_assist",
            }
        elif path == "/api/characters":
            payload = {
                "猫娘": {"小葵": {"voice_id": "voice-stellar-1"}},
                "current_lanlan": "小葵",
            }
        elif path == "/api/characters/voices":
            payload = VOICE_CLONE_VOICES
        elif path == "/api/characters/remote_voices/context":
            payload = {
                "success": True,
                "provider": "cosyvoice",
                "configured": True,
                "context_token": "ctx-stellar-test",
                "capabilities": {"list": True, "import": True, "overwrite": True},
                "required_fields": [],
            }
        elif path == "/api/characters/remote_voices":
            payload = {
                "success": True,
                "provider": "cosyvoice",
                "voices": [
                    {
                        "voice_id": "cosyvoice-v2-stellar-001",
                        "name": "晴空星语",
                        "created_at": "2026-11-13T13:13:21Z",
                        "status": "ready",
                        "imported": False,
                    }
                ],
                "next_cursor": None,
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
        localStorage.setItem('i18nextLng', {json.dumps(lang)});
        localStorage.setItem('neko_tutorial_voice_clone', 'true');
        """
    )
    page.route("**/*", route_handler)
    page.goto(f"http://neko.test{spec['path']}", wait_until="domcontentloaded")
    page.wait_for_function("() => !window.i18next || window.i18next.isInitialized", timeout=10000)
    page.wait_for_selector(ready_selector or spec["ready_selector"], timeout=10000)
    if page_key == "voice_clone" and ready_selector is None:
        # voice_clone runs an initial loadVoices() and a second loadVoices() after /api/config/page_config
        # resolves; wait for the second swap to finish so callers never race with its beginSwapLeave/inert window.
        page.wait_for_function(
            """() => {
                const list = document.getElementById('voice-list-container');
                const refreshBtn = document.getElementById('refresh-voices-btn');
                const gen = typeof voiceListLoadGeneration === 'number' ? voiceListLoadGeneration : 2;
                return Boolean(
                    list
                    && gen >= 2
                    && list.querySelector('.voice-list-item')
                    && !list.inert
                    && !list.classList.contains('nk-swap-leaving')
                    && !list.classList.contains('nk-swap-enter')
                    && (!refreshBtn || !refreshBtn.disabled)
                );
            }""",
            timeout=10000,
        )
    if page_key == "voice_identity" and not keep_voice_guide_open:
        page.evaluate(
            """() => {
                const guide = document.getElementById('voice-identity-guide');
                if (guide && guide.open) guide.close();
            }"""
        )
    if palette:
        page.evaluate("(id) => window.nekoTheme && window.nekoTheme.palettes && window.nekoTheme.palettes.set(id)", palette)
    elif theme == "dark":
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
            // Self-check: rgb() and color(srgb ...) representations of the same off-theme gold must agree.
            if (!isDark) {
                const rgbGold = parseColors('rgb(255, 179, 0)').some(isOffTheme);
                const srgbGold = parseColors('color(srgb 1 0.7 0)').some(isOffTheme);
                if (!rgbGold || !srgbGold) {
                    throw new Error(`parseColors gold parity failed: rgb=${rgbGold} srgb=${srgbGold}`);
                }
            }
            const dayGoldExempt = (key) => [
                'warn', 'danger', 'badge', 'status', 'star', 'conflict', 'name-note', 'guidance', 'notice',
                'is-selected::after', 'is-current-primary::after', 'register-voice-btn::after',
                'modal-btn-primary::after', 'api-provider-option',
                // AI service page: the connectivity lights beside a key. Amber there means
                // "has a key, not tested yet", a status colour like the status dot above.
                'connectivity-light', 'connectivity-summary-light',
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
            };
        }""",
        [theme == "dark", title_selector],
    )


@pytest.mark.frontend
@pytest.mark.parametrize("page_key", ["theater", "cloudsave_manager", "voice_identity", "voice_clone", "api_key"])
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_standalone_pages_follow_stellar_typography_and_theme_tokens(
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


@pytest.mark.frontend
@pytest.mark.parametrize("page_key", ["theater", "cloudsave_manager", "voice_identity", "voice_clone", "api_key"])
def test_standalone_pages_respond_to_blackgold_palette_override(page: Page, page_key: str) -> None:
    _mount_page(page, page_key, theme="dark")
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
def test_cloudsave_expand_uses_vector_caret_and_styled_common_dialog(page: Page) -> None:
    _mount_page(page, "cloudsave_manager", theme="dark")
    page.locator(".cloudsave-item-expand").first.click()
    page.wait_for_selector(".cloudsave-item.is-open .cloudsave-meta-sections")
    expand_state = page.evaluate(
        """() => {
            const btn = document.querySelector('.cloudsave-item-expand');
            const cs = getComputedStyle(btn);
            const caret = btn.querySelector('svg.nk-icon[data-nk-icon="chev-down"]');
            const statusCard = document.querySelector('details.cloudsave-status-card');
            const nameNote = document.querySelector('details.cloudsave-name-note');
            const overviewRect = document.querySelector('.cloudsave-overview').getBoundingClientRect();
            const listRect = document.querySelector('.cloudsave-list').getBoundingClientRect();
            return {
                hasRasterBg: cs.backgroundImage.includes('.png'),
                hasVectorCaret: Boolean(caret && caret.querySelector('path')),
                statusCollapsed: Boolean(statusCard && !statusCard.open),
                nameNoteHiddenWithoutConflict: Boolean(nameNote && nameNote.hidden),
                radiiMatch: getComputedStyle(statusCard).borderRadius === getComputedStyle(nameNote).borderRadius,
                overviewCompact: overviewRect.height <= 160,
                listAboveFold: listRect.top < 260,
            };
        }"""
    )
    assert expand_state == {
        "hasRasterBg": False,
        "hasVectorCaret": True,
        "statusCollapsed": True,
        "nameNoteHiddenWithoutConflict": True,
        "radiiMatch": True,
        "overviewCompact": True,
        "listAboveFold": True,
    }

    # Verify common_dialogs modal preserves top-most z-index and honors Theme Studio --nts-* overrides.
    page.evaluate(
        """() => {
            document.documentElement.style.setProperty('--nts-modal-bg', 'rgb(12, 34, 56)');
            window.showAlert('Theme studio check');
        }"""
    )
    page.wait_for_selector(".modal-overlay .modal-dialog")
    dialog_state = page.evaluate(
        """() => {
            const overlay = document.querySelector('.modal-overlay');
            const dialog = document.querySelector('.modal-dialog');
            return {
                overlayZ: Number(getComputedStyle(overlay).zIndex),
                modalBg: getComputedStyle(dialog).backgroundColor,
            };
        }"""
    )
    assert dialog_state["overlayZ"] >= 1000000
    assert dialog_state["modalBg"] == "rgb(12, 34, 56)"


@pytest.mark.frontend
def test_voice_identity_preserves_560px_readiness_breakpoint(page: Page) -> None:
    _mount_page(page, "voice_identity", theme="light", viewport=(561, 820))
    page.evaluate(
        """() => {
            const guide = document.getElementById('voice-identity-guide');
            if (guide && guide.open) guide.close();
            document.querySelector('.readiness-card').hidden = false;
        }"""
    )
    wide = page.evaluate(
        """() => ({
            cardDisplay: getComputedStyle(document.querySelector('.readiness-card')).display,
            panelMarginTop: getComputedStyle(document.querySelector('.input-level-panel')).marginTop,
        })"""
    )
    assert wide == {"cardDisplay": "grid", "panelMarginTop": "0px"}

    page.set_viewport_size({"width": 560, "height": 820})
    page.wait_for_timeout(80)
    narrow = page.evaluate(
        """() => ({
            cardDisplay: getComputedStyle(document.querySelector('.readiness-card')).display,
            panelMarginTop: getComputedStyle(document.querySelector('.input-level-panel')).marginTop,
        })"""
    )
    assert narrow == {"cardDisplay": "block", "panelMarginTop": "20px"}


@pytest.mark.frontend
@pytest.mark.parametrize(
    "width,height,lang", [(700, 900, "zh-CN"), (700, 750, "ru"), (1180, 780, "en"), (1440, 900, "zh-CN")]
)
def test_voice_clone_prefix_blur_preserves_button_click(page: Page, width: int, height: int, lang: str) -> None:
    _mount_page(
        page, "voice_clone", viewport=(width, height), lang=lang,
        api_key_api={"/api/config/steam_language": {"success": False}},
    )
    for selector in ("#importExistingVoice", ".register-voice-btn"):
        button = page.locator(selector)
        page.locator("#prefix").fill("demo")
        button.scroll_into_view_if_needed()
        button.evaluate("""btn => {
            btn.addEventListener('click', event => {
                event.stopImmediatePropagation();
                btn.dataset.clicked = 'yes';
            }, {capture: true, once: true});
        }""")
        rect = button.bounding_box()
        hint = page.locator("#prefixHint").bounding_box()
        assert rect and hint and hint["y"] + hint["height"] <= rect["y"]
        page.mouse.click(rect["x"] + rect["width"] / 2, rect["y"] + rect["height"] - 4)
        assert button.get_attribute("data-clicked") == "yes", selector


@pytest.mark.frontend
@pytest.mark.parametrize("viewport", [(700, 750), (800, 600)])
def test_voice_clone_result_visible_in_single_column(page: Page, viewport: tuple[int, int]) -> None:
    _mount_page(page, "voice_clone", viewport=viewport)
    page.locator(".register-voice-btn").evaluate("btn => btn.scrollIntoView({block:'end'})")
    page.locator(".register-voice-btn").click()
    page.wait_for_selector("#result.error:not(:empty)", timeout=3000)
    rect = page.locator("#result").bounding_box()
    assert rect and rect["y"] + rect["height"] <= viewport[1] + 1
    assert abs(rect["x"] + rect["width"] / 2 - viewport[0] / 2) < 3


@pytest.mark.frontend
def test_voice_clone_more_closes_on_page_scroll_and_resize(page: Page) -> None:
    _mount_page(page, "voice_clone", viewport=(700, 750))
    more = page.locator(".voice-more").first
    panel = page.locator(".voice-options:popover-open")
    more.scroll_into_view_if_needed()
    more.click()
    assert panel.count() == 1
    page.locator(".container-content").evaluate("el => el.scrollTop -= 70")
    panel.wait_for(state="detached", timeout=1500)
    more.click()
    assert panel.count() == 1
    page.set_viewport_size({"width": 720, "height": 780})
    panel.wait_for(state="detached", timeout=1500)


@pytest.mark.frontend
def test_voice_clone_playback_errors_and_registration_pause(page: Page) -> None:
    _mount_page(page, "voice_clone")
    page.emulate_media(reduced_motion="reduce")
    page.evaluate("""() => {
        HTMLMediaElement.prototype.pause = function() {
            if (this.src.startsWith('blob:')) window.localPaused = true;
        };
        HTMLMediaElement.prototype.play = async () => { throw new Error('test playback failure'); };
    }""")
    audio = page.locator("#audioFile")
    play = page.locator("#local-play")
    audio.set_input_files({"name": "bad.wav", "mimeType": "audio/wav", "buffer": b"demo"})
    play.click()
    page.wait_for_selector("#result.error:not(:empty)", timeout=2000)
    audio.set_input_files({"name": "next.wav", "mimeType": "audio/wav", "buffer": b"next"})
    assert page.locator("#result").text_content() == ""
    play.click()
    page.wait_for_selector("#result.error:not(:empty)", timeout=2000)
    page.evaluate("""() => {
        document.getElementById('result').textContent = 'registration message';
        HTMLMediaElement.prototype.play = async () => { window.localPaused = false; };
    }""")
    play.click()
    assert page.locator("#result").text_content() == "registration message"
    assert page.evaluate("window.localPaused") is False
    page.evaluate("setFormDisabled(true)")
    assert page.evaluate("window.localPaused") is True


@pytest.mark.frontend
def test_voice_clone_syncs_theme_icon_and_clears_scene_on_external_theme_change(page: Page) -> None:
    _mount_page(page, "voice_clone")
    icon = page.locator("#voice-theme svg")
    assert icon.get_attribute("data-nk-icon") == "moon"
    page.evaluate("""() => {
        document.querySelector('.voice-constellation > *').classList.add('is-lit');
        document.getElementById('voice-wave').classList.add('is-pulsing');
        document.documentElement.dataset.theme = 'dark';
    }""")
    assert icon.get_attribute("data-nk-icon") == "sun"
    assert page.locator(".voice-constellation .is-lit, #voice-wave.is-pulsing").count() == 0
    page.evaluate("document.documentElement.removeAttribute('data-theme')")
    assert icon.get_attribute("data-nk-icon") == "moon"


@pytest.mark.frontend
def test_voice_clone_player_labels_follow_language_changes(page: Page) -> None:
    _mount_page(page, "voice_clone", lang="en", api_key_api={"/api/config/steam_language": {"success": False}})
    assert page.evaluate("window.t('voice.seek')") == "Playback position"
    seek = page.locator("#fileCloneSection input[type=range]")
    play = page.locator("#local-play")
    assert seek.get_attribute("aria-label") == "Playback position"
    page.locator("#audioFile").set_input_files({"name": "demo.wav", "mimeType": "audio/wav", "buffer": b"test"})
    assert play.get_attribute("aria-label") == play.get_attribute("title") == "Play"
    page.evaluate("window.changeLanguage('es')")
    page.wait_for_function("() => window.t('voice.seek') === 'Posición de reproducción'", timeout=3000)
    assert seek.get_attribute("aria-label") == "Posición de reproducción"
    assert play.get_attribute("aria-label") == play.get_attribute("title") == "Reproducir"


@pytest.mark.frontend
def test_voice_clone_maximizing_preserves_stage_padding(page: Page) -> None:
    _mount_page(page, "voice_clone", viewport=(1920, 1040))
    content = page.locator(".container-content")
    padding = content.evaluate("el => getComputedStyle(el).padding")
    page.evaluate("document.documentElement.classList.add('neko-window-maximized')")
    assert content.evaluate("el => getComputedStyle(el).padding") == padding


@pytest.mark.frontend
def test_voice_clone_more_icon_before_deferred_ui_loads(page: Page) -> None:
    _mount_page(page, "voice_clone")
    page.evaluate("""async () => {
        const ui = window.NekoUI;
        try {
            window.NekoUI = undefined;
            await loadVoices();
        } finally {
            window.NekoUI = ui;
        }
    }""")
    assert page.locator('.voice-more svg[data-nk-icon="more"]').count() == len(VOICE_CLONE_VOICES["voices"])


@pytest.mark.frontend
def test_voice_clone_more_closes_before_overwrite_without_selecting_row(page: Page) -> None:
    voice = {**VOICE_CLONE_VOICES["voices"]["voice-stellar-1"], "can_overwrite": True, "availability": "available"}
    _mount_page(page, "voice_clone", api_key_api={"/api/characters/voices": {"voices": {"voice-stellar-1": voice}}})
    page.locator(".voice-more").first.click()
    page.evaluate(
        """() => {
            window.actions = [];
            window.RemoteVoiceManager.openOverwrite = id =>
                actions.push([id, !!document.querySelector('.voice-options:popover-open')]);
            document.querySelector('.voice-list-item').addEventListener('click', () => actions.push('row'));
        }"""
    )
    page.locator(".voice-options:popover-open .voice-preview-btn").click(timeout=3000)
    assert page.evaluate("window.actions") == [["voice-stellar-1", False]]


@pytest.mark.frontend
@pytest.mark.parametrize("viewport,control", [((800, 600), "voiceProvider"), ((700, 750), "refLanguage")])
def test_voice_clone_dropdown_above_audio_input(page: Page, viewport: tuple[int, int], control: str) -> None:
    _mount_page(page, "voice_clone", viewport=viewport)
    page.locator(f"#{control}-dropdown-trigger").click()
    options = page.locator(".api-provider-dropdown.open .api-provider-dropdown-option:visible")
    assert options.count() > 0
    assert options.evaluate_all("""items => items.every(item => {
        const rect = item.getBoundingClientRect();
        return item.contains(document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2));
    })""")


@pytest.mark.frontend
@pytest.mark.parametrize("viewport,outcome", [
    ((1180, 780), "local_failure"), ((1180, 780), "character_failure"), ((1000, 600), "saved"),
])
def test_voice_clone_desktop_shows_save_outcome(page: Page, viewport: tuple[int, int], outcome: str) -> None:
    _mount_page(
        page, "voice_clone", viewport=viewport,
        api_key_api={"/api/config/page_config": {"success": True, "lanlan_name": "demo"}},
    )
    voice_id = "cosyvoice-v2-demo-" + "x" * 37
    registration = {"voice_id": voice_id, "local_save_failed": outcome == "local_failure"}
    page.route("**/api/characters/voice_clone", lambda route: route.fulfill(json=registration))
    saved = outcome == "saved"
    page.route(
        "**/api/characters/catgirl/voice_id/*",
        lambda route: route.fulfill(
            status=200 if saved else 500, json={"success": True} if saved else {"error": "save failed"}
        ),
    )
    page.locator("#prefix").fill("demo")
    page.locator("#audioFile").set_input_files({"name": "sample.wav", "mimeType": "audio/wav", "buffer": b"RIFFtest"})
    page.locator(".register-voice-btn").click()
    if outcome == "local_failure":
        message = page.locator("#result > span:first-child")
        expected = page.evaluate("window.t('voice.registerSuccessButSaveFailed')")
    elif saved:
        message = page.locator("#result > span:last-child")
        expected = page.evaluate("window.t('voice.voiceWillTakeEffect')")
    else:
        message = page.locator("#result > span.error")
        expected = "save failed"
    message.wait_for(state="visible", timeout=3000)
    assert voice_id in page.locator("#result").text_content()
    assert expected in message.text_content()
    _assert_voice_result_visible(message)


@pytest.mark.frontend
@pytest.mark.parametrize("viewport,outcome", [
    ((1180, 780), "no_character"), ((1000, 600), "no_character"), ((1000, 600), "local_failure"),
    ((1180, 780), "saved"), ((1000, 600), "saved"), ((1000, 600), "character_failure"),
])
def test_voice_clone_desktop_shows_vllm_warning(page: Page, viewport: tuple[int, int], outcome: str) -> None:
    character = "demo" if outcome in ("saved", "character_failure") else ""
    _mount_page(page, "voice_clone", viewport=viewport, api_key_api={
        "/api/config/page_config": {"success": True, "lanlan_name": character},
        "/api/config/core_api": {
            "success": True, "enableCustomApi": True, "ttsModelProvider": "cosyvoice",
            "assistApiKeyQwen": "sk-stellar-test",
        },
    })
    voice_id = "vllm-omni-demo-" + "x" * 37
    registration = {"voice_id": voice_id, "local_save_failed": outcome == "local_failure"}
    page.route("**/api/characters/voice_clone", lambda route: route.fulfill(json=registration))
    if character:
        page.route(
            "**/api/characters/catgirl/voice_id/*",
            lambda route: route.fulfill(
                status=200 if outcome == "saved" else 500,
                json={"success": True} if outcome == "saved" else {"error": "save failed"},
            ),
        )
    page.locator("#voiceProvider").select_option("vllm_omni", force=True)
    page.locator("#vllmRefText").fill("这是一段参考音频。", timeout=3000)
    page.locator("#prefix").fill("demo")
    page.locator("#audioFile").set_input_files({"name": "sample.wav", "mimeType": "audio/wav", "buffer": b"RIFFtest"})
    page.locator(".register-voice-btn").click(timeout=3000)
    result = page.locator("#result").filter(has_text=voice_id)
    warning = result.locator(".vllm-omni-clone-configuration-warning")
    warning.wait_for(state="attached", timeout=3000)
    message = warning
    if outcome == "saved":
        result.get_by_text(page.evaluate("window.t('voice.voiceWillTakeEffect')")).wait_for(timeout=3000)
    elif outcome == "character_failure":
        message = result.locator(".error").filter(has_text="save failed")
        message.wait_for(timeout=3000)
    elif outcome == "local_failure":
        message = result.locator("span:first-child")
        assert page.evaluate("window.t('voice.registerSuccessButSaveFailed')") in message.text_content()
    _assert_voice_result_visible(message)


@pytest.mark.frontend
def test_voice_clone_playback_error_preserves_unsaved_voice_id(page: Page) -> None:
    _mount_page(page, "voice_clone")
    page.emulate_media(reduced_motion="reduce")
    page.evaluate("""() => {
        HTMLMediaElement.prototype.play = async () => { throw new Error('decode failed'); };
    }""")
    registration = {"voice_id": "unsaved-demo-id", "local_save_failed": True}
    page.route("**/api/characters/voice_clone", lambda route: route.fulfill(json=registration))
    page.locator("#prefix").fill("demo")
    audio = page.locator("#audioFile")
    audio.set_input_files({"name": "bad.wav", "mimeType": "audio/wav", "buffer": b"demo"})
    page.locator(".register-voice-btn").click()
    result = page.locator("#result")
    code = result.locator("code")
    code.wait_for(timeout=3000)
    original = result.text_content()
    page.locator("#local-play").click()
    result.filter(has_text="decode failed").wait_for(timeout=3000)
    assert registration["voice_id"] in result.text_content()
    _assert_voice_result_visible(result.locator(".error"))
    audio.set_input_files({"name": "next.wav", "mimeType": "audio/wav", "buffer": b"next"})
    assert result.text_content() == original
    assert code.text_content() == registration["voice_id"]
    _assert_voice_result_visible(result.locator(".voice-local-save-failed"))


def _assert_voice_result_visible(message: Locator) -> None:
    bounds = message.evaluate("""line => {
        const box = line.parentElement.getBoundingClientRect();
        const rect = line.getBoundingClientRect();
        return {top: rect.top - box.top, bottom: box.bottom - rect.bottom};
    }""")
    assert bounds["top"] >= -1 and bounds["bottom"] >= -1, bounds


@pytest.mark.frontend
def test_voice_clone_workshop_file_name_after_preload(page: Page) -> None:
    _mount_page(page, "voice_clone")
    name = page.locator("#fileNameDisplay")
    assert name.is_hidden()
    page.route(
        "**/voice-reference/42",
        lambda route: route.fulfill(
            json={"available": True, "manifest": {"reference_audio": "workshop.wav", "prefix": "demo"}}
        ),
    )
    page.route("**/voice-reference/42/audio", lambda route: route.fulfill(content_type="audio/wav", body=b"demo"))
    page.evaluate("""async () => {
        history.replaceState(null, '', '?source=workshop&workshop_item_id=42');
        await initWorkshopVoiceReference();
    }""")
    assert "workshop.wav" in name.inner_text()
    assert name.is_visible()
    assert page.locator("#local-play").is_hidden()
    assert page.locator("#workshopVoicePreview").is_visible()

    page.set_viewport_size({"width": 1000, "height": 600})
    page.locator("#workshopVoiceSourceTitle").evaluate("el => el.textContent = '参考音色'.repeat(32)")
    for selector in ("#btnFileClone", "#btnDirectLinkClone"):
        page.locator(selector).click(trial=True, timeout=1500)

    # On a single-column screen the direct-link hint overlaps the workshop card.
    page.set_viewport_size({"width": 700, "height": 750})
    page.locator("#btnDirectLinkClone").click()
    page.locator("#directLinkUrl").focus()
    page.wait_for_function("""() => {
        const tip = document.querySelector('#directLinkCloneSection .voice-entry-help');
        const rect = tip.getBoundingClientRect();
        return tip.contains(document.elementFromPoint(rect.left + rect.width / 2, rect.top + 12));
    }""", timeout=3000)


@pytest.mark.frontend
def test_voice_clone_pending_play_cancels_on_mode_or_file_change(page: Page) -> None:
    _mount_page(page, "voice_clone")
    page.evaluate(
        """() => {
            window.playCount = 0;
            HTMLMediaElement.prototype.play = async () => { window.playCount++; };
            window.AudioContext = class {
                createAnalyser() { return {frequencyBinCount: 256, connect() {}}; }
                createMediaElementSource() { return {connect: node => node}; }
                resume() { return new Promise(resolve => { window.resumeAudio = resolve; }); }
            };
        }"""
    )
    audio = page.locator("#audioFile")
    audio.set_input_files({"name": "one.wav", "mimeType": "audio/wav", "buffer": b"one"})
    play = page.locator("#local-play")
    play.click()
    page.locator("#btnDirectLinkClone").click()
    page.evaluate("window.resumeAudio()")
    assert page.evaluate("window.playCount") == 0
    page.locator("#btnFileClone").click()
    # Returning to the same file must not revive the earlier request.
    play.click()
    page.locator("#btnVoiceSourceDesign").click()
    page.locator("#btnVoiceSourceClone").click()
    page.evaluate("window.resumeAudio()")
    assert page.evaluate("window.playCount") == 0
    play.click()
    audio.set_input_files({"name": "two.wav", "mimeType": "audio/wav", "buffer": b"two"})
    page.evaluate("window.resumeAudio()")
    assert page.evaluate("window.playCount") == 0
    play.click()
    page.evaluate("window.resumeAudio()")
    assert page.evaluate("window.playCount") == 1


@pytest.mark.frontend
def test_voice_clone_desktop_stage_and_import_button_alignment(page: Page) -> None:
    _mount_page(page, "voice_clone", theme="light", viewport=(1180, 780))
    page.evaluate(
        """() => {
            const select = document.getElementById('voiceProvider');
            select.value = 'minimax';
            select.dispatchEvent(new Event('change', { bubbles: true }));
        }"""
    )
    page.wait_for_selector("#importExistingVoice:not([hidden])", timeout=5000)
    page.wait_for_timeout(80)
    layout = page.evaluate(
        """() => {
            const form = document.querySelector('.voice-settings').getBoundingClientRect();
            const scene = document.querySelector('.voice-scene').getBoundingClientRect();
            const list = document.querySelector('.voice-list-section').getBoundingClientRect();
            const dropdown = document.querySelector('.remote-voice-provider-controls .api-provider-dropdown');
            const btn = document.getElementById('importExistingVoice');
            const dropRect = dropdown ? dropdown.getBoundingClientRect() : null;
            const btnRect = btn ? btn.getBoundingClientRect() : null;
            const registerBtn = document.querySelector('.register-voice-btn').getBoundingClientRect();
            return {
                threeColumns: form.width > 0 && scene.width > 0 && list.width > 0
                    && form.right <= scene.left && scene.right <= list.left,
                sidesAligned: Math.abs((form.top + form.bottom - list.top - list.bottom) / 2) < 20,
                importAligned: Boolean(
                    dropRect && btnRect && btnRect.width > 0
                    && btnRect.top >= form.bottom
                    && Math.abs(btnRect.right - dropRect.right) <= 2
                ),
                submitAboveFold: registerBtn.bottom <= 780,
            };
        }"""
    )
    assert layout == {
        "threeColumns": True,
        "sidesAligned": True,
        "importAligned": True,
        "submitAboveFold": True,
    }

    # Verify live prefix validation highlights invalid characters with error border and flash.
    prefix_state = page.evaluate(
        """() => {
            const select = document.getElementById('voiceProvider');
            select.value = 'cosyvoice';
            select.dispatchEvent(new Event('change', { bubbles: true }));
            const input = document.getElementById('prefix');
            const hint = document.getElementById('prefixHint');
            input.value = 'bad_中文';
            input.dispatchEvent(new Event('input', { bubbles: true }));
            const invalidShown = input.classList.contains('is-error')
                && input.classList.contains('input-error-flash')
                && input.getAttribute('aria-invalid') === 'true'
                && Boolean(hint && hint.classList.contains('is-error'));
            input.value = 'valid123';
            input.dispatchEvent(new Event('input', { bubbles: true }));
            const validCleared = !input.classList.contains('is-error')
                && input.getAttribute('aria-invalid') === 'false'
                && Boolean(hint && !hint.classList.contains('is-error'));
            return { invalidShown, validCleared };
        }"""
    )
    assert prefix_state == {"invalidShown": True, "validCleared": True}


@pytest.mark.frontend
def test_voice_clone_single_column_ref_language_dropdown_stays_above_voice_list(page: Page) -> None:
    _mount_page(page, "voice_clone", theme="light", viewport=(760, 820))
    page.wait_for_timeout(450)
    page.locator("#refLanguage-dropdown-trigger").click()
    page.wait_for_selector(".api-provider-dropdown.open .api-provider-dropdown-option")
    hit = page.evaluate(
        """() => {
            const options = document.querySelectorAll('.api-provider-dropdown.open .api-provider-dropdown-option');
            const last = options[options.length - 1];
            last.scrollIntoView({ block: 'nearest' });
            const rect = last.getBoundingClientRect();
            const target = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2);
            return Boolean(target && last.contains(target));
        }"""
    )
    assert hit is True


@pytest.mark.frontend
@pytest.mark.parametrize("width, height", [(1240, 940), (390, 844)])
def test_voice_identity_sky_and_enrollment_sequence(page: Page, width: int, height: int) -> None:
    _mount_page(
        page, "voice_identity", viewport=(width, height),
        voice_status={**VOICE_IDENTITY_STATUS, "has_profile": False, "requested_enabled": False,
                      "effective_enabled": False, "effective_reason": "no_profile"},
        ready_selector="#voice-identity-start:disabled",
    )
    assert page.locator("#voice-wave line").count() == 8
    assert page.locator("#voice-wave ellipse").count() == 2
    assert page.locator("#voice-wave .resonance-star").count() == 2
    assert page.locator("#voice-wave circle:visible").count() == 0
    assert page.locator("#voice-wave .resonance-track").count() == 2
    assert page.locator(".identity-labels span").all_text_contents() == ["参考一", "参考二", "参考三", "验证"]
    assert page.locator(".identity-sequence").is_visible()
    assert page.locator(".identity-sequence").text_content() == "先录 3 段参考音频，再录 1 段验证音频"
    assert page.locator("#voice-identity-step-title").inner_text() == "让她认识你的声音"
    assert page.locator(".identity-sequence strong").all_text_contents() == ["3 段", "1 段"]
    intro = page.locator(".identity-intro").bounding_box()
    steps = page.locator(".segment-progress").bounding_box()
    assert intro["y"] + intro["height"] < steps["y"]
    assert page.locator("#voice-identity-start").inner_text() == "开始录制第 1 段"
    assert page.locator(".voice-identity-header h2").is_visible()
    assert page.locator(".container-content").evaluate("el => el.scrollWidth <= el.clientWidth")
    page.locator("#voice-theme").click()
    page.wait_for_selector('html[data-theme="dark"]')
    assert "orbit-night" in page.locator(".voice-sky").evaluate(
        "el => getComputedStyle(el, '::before').borderImageSource"
    )


@pytest.mark.frontend
@pytest.mark.parametrize("viewport, theme", [((1366, 1080), "light"), ((390, 844), "dark")])
def test_voice_identity_success_layout(page: Page, viewport: tuple[int, int], theme: str) -> None:
    _mount_page(page, "voice_identity", viewport=viewport, theme=theme)
    page.emulate_media(reduced_motion="reduce")
    # Exercise the result layout without requesting microphone access.
    page.evaluate("""() => {
        for (const id of ['enrollment', 'result', 'match-percent']) {
            document.getElementById('voice-identity-' + id).hidden = false;
        }
        document.querySelector('.verification-score').textContent = '92%';
        document.querySelector('#voice-identity-result-next').textContent = '声纹激活已关闭，可前往设置开启';
        document.querySelector('#voice-identity-step-title').hidden = true;
        document.querySelector('#voice-identity-actions').hidden = true;
    }""")
    result = page.locator(".verification-result")
    assert result.locator(".verification-success-icon").is_visible()
    assert result.locator(".verification-score-row").is_visible()
    assert result.locator(".verification-result-actions button:visible").count() == 2
    assert result.evaluate("el => el.scrollWidth <= el.clientWidth")
    assert not page.locator(".identity-privacy").is_visible()
    page.locator(".verification-score").evaluate("el => el.hidden = true")
    assert not result.locator(".verification-score-row").is_visible()


@pytest.mark.frontend
def test_voice_identity_guide_survives_missing_ui_icons(page: Page) -> None:
    _mount_page(page, "voice_identity")
    page.route("**/static/neko-ui.js*", lambda route: route.abort())
    page.reload()
    guide = page.locator("#voice-identity-guide")
    if guide.is_visible():
        page.keyboard.press("Escape")
    page.locator("#voice-identity-guide-open").click(timeout=3000)
    guide.wait_for(state="visible", timeout=3000)
    assert "开始录制第 1 段" in guide.inner_text()
    page.keyboard.press("Escape")
    assert page.locator("#voice-identity-profile-controls").is_visible()


@pytest.mark.frontend
def test_voice_identity_resonance_hover_and_reduced_motion(page: Page) -> None:
    _mount_page(page, "voice_identity", viewport=(1240, 940))
    page.emulate_media(reduced_motion="no-preference")
    wave = page.locator(".identity-wave")
    wave.hover()
    assert wave.evaluate("el => el.style.getPropertyValue('--zoom')") == "1.05"
    assert wave.locator(".resonance-light").first.evaluate(
        "el => el.getAnimations().some(a => a.animationName === 'resonance-orbit')"
    )
    page.mouse.move(5, 5)
    assert wave.evaluate("el => el.style.getPropertyValue('--zoom')") == ""
    page.emulate_media(reduced_motion="reduce")
    page.wait_for_function("""() => !document.querySelector('#voice-wave')
        .getAnimations({subtree: true}).length""", timeout=2500)


@pytest.mark.frontend
@pytest.mark.parametrize("viewport", [(1358, 1076), (1100, 720)])
def test_voice_identity_matches_voice_clone_stage(page: Page, viewport: tuple[int, int]) -> None:
    _mount_page(page, "voice_clone", viewport=viewport)
    pairs = {
        ".container-header": ".voice-identity-header",
        "#voice-wave": "#voice-wave",
        ".clone-input-container": ".identity-tip",
        ".register-voice-btn": "#voice-identity-start",
    }
    reference = {key: page.locator(key).bounding_box() for key in pairs}
    _mount_page(
        page, "voice_identity", viewport=viewport,
        voice_status={**VOICE_IDENTITY_STATUS, "has_profile": False, "requested_enabled": False,
                      "effective_enabled": False, "effective_reason": "no_profile"},
        ready_selector="#voice-identity-start:disabled",
    )
    for source, target in pairs.items():
        assert page.locator(target).bounding_box() == pytest.approx(reference[source], abs=1)


@pytest.mark.frontend
def test_voice_identity_anti_flat_layout_and_collapsed_guide_notes(page: Page) -> None:
    _mount_page(page, "voice_identity", theme="light", viewport=(1180, 780))
    layout = page.evaluate(
        """() => {
            const content = document.querySelector('.voice-identity-content').getBoundingClientRect();
            const titleStyle = getComputedStyle(document.querySelector('.voice-identity-header h2'));
            const profileEl = document.getElementById('voice-identity-profile-controls');
            const resourceEl = document.getElementById('voice-identity-resource-card');
            const wave = document.getElementById('voice-wave').getBoundingClientRect();
            const profileRect = profileEl.getBoundingClientRect();
            const resourceRect = resourceEl.getBoundingClientRect();
            const guideNotes = document.querySelector('details.voice-identity-guide-notes');
            const actionRefs = document.querySelectorAll('#voice-identity-guide .nk-action-ref');
            const firstRefStyle = actionRefs.length ? getComputedStyle(actionRefs[0]) : null;
            const prepareBtn = document.getElementById('voice-identity-prepare');
            const forcedColorWebkitSelectors = [];
            for (const sheet of Array.from(document.styleSheets)) {
                if (!sheet.href || !sheet.href.includes('voice_identity.css')) continue;
                for (const rule of Array.from(sheet.cssRules || [])) {
                    if (rule.conditionText && rule.conditionText.includes('forced-colors')) {
                        for (const inner of Array.from(rule.cssRules || [])) {
                            if (inner.selectorText && inner.selectorText.includes('webkit-slider')) {
                                forcedColorWebkitSelectors.push(inner.selectorText);
                            }
                        }
                    }
                }
            }
            return {
                stageBounded: content.width <= innerWidth && content.width > 960,
                waveCentered: Math.abs(wave.left + wave.width / 2
                    - (content.left + content.width / 2)) < 2,
                titleTrackingTight: parseFloat(titleStyle.letterSpacing) <= 2.2,
                profileOnRight: profileRect.left > resourceRect.right,
                profileBeforeResourcesInDom: Boolean(
                    profileEl.compareDocumentPosition(resourceEl) & Node.DOCUMENT_POSITION_FOLLOWING
                ),
                guideNotesCollapsedByDefault: Boolean(guideNotes && !guideNotes.open),
                guideHasActionRefHighlights: actionRefs.length >= 2,
                actionRefBorderless: Boolean(
                    firstRefStyle
                    && firstRefStyle.borderTopStyle === 'none'
                    && firstRefStyle.backgroundColor === 'rgba(0, 0, 0, 0)'
                ),
                prepareCarriesNudgeClass: Boolean(prepareBtn && prepareBtn.classList.contains('nk-nudge')),
                forcedColorsWebkitStatesParsed: forcedColorWebkitSelectors.length >= 6,
            };
        }"""
    )
    assert layout == {
        "stageBounded": True,
        "titleTrackingTight": True,
        "profileOnRight": True,
        "waveCentered": True,
        "profileBeforeResourcesInDom": True,
        "guideNotesCollapsedByDefault": True,
        "guideHasActionRefHighlights": True,
        "actionRefBorderless": True,
        "prepareCarriesNudgeClass": True,
        "forcedColorsWebkitStatesParsed": True,
    }


@pytest.mark.frontend
def test_voice_clone_narrow_420px_aligns_import_below_settings(page: Page) -> None:
    _mount_page(page, "voice_clone", theme="light", viewport=(420, 820))
    page.evaluate(
        """() => {
            const select = document.getElementById('voiceProvider');
            select.value = 'minimax';
            select.dispatchEvent(new Event('change', { bubbles: true }));
        }"""
    )
    page.wait_for_selector("#importExistingVoice:not([hidden])", timeout=5000)
    page.wait_for_timeout(80)
    layout = page.evaluate(
        """() => {
            const dropdown = document.querySelector('.remote-voice-provider-controls .api-provider-dropdown');
            const btn = document.getElementById('importExistingVoice');
            const dropRect = dropdown.getBoundingClientRect();
            const btnRect = btn.getBoundingClientRect();
            return {
                aligned: btnRect.top >= document.getElementById('prefix').getBoundingClientRect().bottom
                    && Math.abs(btnRect.right - dropRect.right) <= 2,
                dropdownWideEnough: dropRect.width >= 160,
                fitsViewport: btnRect.right <= 420.5,
            };
        }"""
    )
    assert layout == {"aligned": True, "dropdownWideEnough": True, "fitsViewport": True}


@pytest.mark.frontend
@pytest.mark.parametrize("viewport", [(1240, 720), (1100, 760), (900, 760), (800, 700), (390, 844)])
def test_voice_identity_connection_failure_keeps_retry_in_view(page: Page, viewport: tuple[int, int]) -> None:
    _mount_page(
        page,
        "voice_identity",
        theme="light",
        viewport=viewport,
        voice_status_fail=True,
        ready_selector="#voice-identity-retry:not([hidden])",
    )
    for selector in ("#voice-identity-message.error", "#voice-identity-retry"):
        expect(page.locator(selector)).to_be_in_viewport(ratio=1)


@pytest.mark.frontend
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_voice_identity_uninitialized_error_state_follows_stellar_tokens(page: Page, theme: str) -> None:
    _mount_page(
        page,
        "voice_identity",
        theme=theme,
        include_csrf=False,
        ready_selector="#voice-identity-message.error",
        settle_ms=0,
    )
    page.wait_for_selector("#voice-identity-retry:not([hidden])", timeout=5000)
    error_text = page.locator("#voice-identity-message.error").inner_text().strip()
    assert error_text != ""
    result = _audit_typography_and_theme(
        page,
        theme=theme,
        title_selector=PAGE_SPECS["voice_identity"]["title_selector"],
    )
    assert result["bodyFontMatches"] is True
    assert result["titleFontMatches"] is True
    assert result["maxWeight"] <= 500
    assert result["fontIssues"] == []
    assert result["colorIssues"] == []


@pytest.mark.frontend
def test_theater_story_card_wraps_unspaced_long_titles_without_horizontal_clip(page: Page) -> None:
    _mount_page(page, "theater", theme="light", viewport=(1180, 780))
    metrics = page.evaluate(
        """() => {
            const title = document.querySelector('.theater-story-card strong');
            title.textContent = 'SupercalifragilisticexpialidociousVeryLongUnspacedStoryTitleWithoutSpaces';
            const intro = document.querySelector('.theater-intro-background p');
            intro.textContent = 'LongUnspacedPremiseTokenWithoutSpacesToVerifyDossierCardWrapsCleanlyWithoutClip';
            const startRect = document.getElementById('theater-start-btn').getBoundingClientRect();
            const deleteRect = document.getElementById('theater-delete-btn').getBoundingClientRect();
            return {
                titleOverflow: title.scrollWidth - title.clientWidth,
                introOverflow: intro.scrollWidth - intro.clientWidth,
                deletePushedRight: deleteRect.left > startRect.right + 40,
            };
        }"""
    )
    assert metrics["titleOverflow"] <= 1
    assert metrics["introOverflow"] <= 1
    assert metrics["deletePushedRight"] is True

    # Verify uniform 40px height across primary/secondary action buttons in theater action bar.
    heights = page.evaluate(
        """() => {
            const startH = document.getElementById('theater-start-btn').getBoundingClientRect().height;
            const contH = document.getElementById('theater-continue-btn').getBoundingClientRect().height;
            return { startH: Math.round(startH), contH: Math.round(contH) };
        }"""
    )
    assert heights == {"startH": 40, "contH": 40}


@pytest.mark.frontend
def test_voice_identity_state_driven_nudge_guides_prepare_repair_and_clears_when_ready(page: Page) -> None:
    # 1. Resources unloaded (even with an existing profile): prepare button is promoted and nudged.
    _mount_page(page, "voice_identity", theme="light", viewport=(1180, 780))
    unloaded = page.evaluate(
        """() => {
            const card = document.getElementById('voice-identity-resource-card');
            const prep = document.getElementById('voice-identity-prepare');
            const rep = document.getElementById('voice-identity-repair');
            const guideNotes = document.querySelector('.voice-identity-guide-notes-body').textContent;
            return {
                nextAction: card.getAttribute('data-next-action'),
                prepGuided: prep.classList.contains('is-guided-action') && prep.classList.contains('nk-nudge'),
                prepAnim: getComputedStyle(prep).animationName,
                prepAfterAnim: getComputedStyle(prep, '::after').animationName,
                repGuided: rep.classList.contains('is-guided-action') || rep.classList.contains('nk-nudge'),
                noRemoteJargon: !guideNotes.includes('远程部署') && !guideNotes.includes('后端的主机'),
                mentionsEnrollmentPrivacy: guideNotes.includes('录入与隐私') && !guideNotes.includes('识别原理'),
                mentionsProcessingHost: guideNotes.includes('运行 N.E.K.O. 的电脑'),
            };
        }"""
    )
    assert unloaded == {
        "nextAction": "prepare",
        "prepGuided": True,
        "prepAnim": "nk-nudge-wash",
        "prepAfterAnim": "nk-nudge-twinkle",
        "repGuided": False,
        "noRemoteJargon": True,
        "mentionsEnrollmentPrivacy": True,
        "mentionsProcessingHost": True,
    }

    # 2. Required resources missing/corrupted (even when enrolled): repair button takes over guidance.
    _mount_page(
        page,
        "voice_identity",
        theme="light",
        viewport=(1180, 780),
        voice_resources={
            "can_enroll": False,
            "wake_enabled": False,
            "resources": {
                "campp": {"required": True, "state": "missing"},
                "silero": {"required": True, "state": "ready"},
            },
        },
    )
    broken = page.evaluate(
        """() => {
            const card = document.getElementById('voice-identity-resource-card');
            const prep = document.getElementById('voice-identity-prepare');
            const rep = document.getElementById('voice-identity-repair');
            return {
                nextAction: card.getAttribute('data-next-action'),
                prepGuided: prep.classList.contains('is-guided-action') || prep.classList.contains('nk-nudge'),
                repGuided: rep.classList.contains('is-guided-action') && rep.classList.contains('nk-nudge'),
                repAnim: getComputedStyle(rep).animationName,
                repAfterAnim: getComputedStyle(rep, '::after').animationName,
                totalNudges: document.querySelectorAll('.nk-nudge').length,
            };
        }"""
    )
    assert broken == {
        "nextAction": "repair",
        "prepGuided": False,
        "repGuided": True,
        "repAnim": "nk-nudge-wash",
        "repAfterAnim": "nk-nudge-twinkle",
        "totalNudges": 1,
    }

    # Verify night theme uses distinct Starlight primitives (in-place glow breathe + star blink)
    # and NekoUI.flash plays real nk-flare + nk-starburst without page-CSS override.
    page.evaluate("() => document.documentElement.setAttribute('data-theme', 'dark')")
    page.wait_for_timeout(80)
    dark_broken = page.evaluate(
        """() => {
            const rep = document.getElementById('voice-identity-repair');
            const nudgeAnim = getComputedStyle(rep).animationName;
            const nudgeAfter = getComputedStyle(rep, '::after').animationName;
            window.NekoUI.flash(rep);
            return {
                nudgeAnim,
                nudgeAfter,
                flashAnim: getComputedStyle(rep).animationName,
                flashAfter: getComputedStyle(rep, '::after').animationName,
            };
        }"""
    )
    assert dark_broken == {
        "nudgeAnim": "nk-nudge-glow",
        "nudgeAfter": "nk-nudge-blink",
        "flashAnim": "nk-flare",
        "flashAfter": "nk-starburst",
    }

    # 3. All resources ready and profile enrolled: zero pending nudges remain.
    _mount_page(
        page,
        "voice_identity",
        theme="light",
        viewport=(1180, 780),
        voice_resources={
            "can_enroll": True,
            "wake_enabled": False,
            "resources": {
                "campp": {"required": True, "state": "ready"},
                "silero": {"required": True, "state": "ready"},
            },
        },
    )
    ready = page.evaluate(
        """() => ({
            nextAction: document.getElementById('voice-identity-resource-card').getAttribute('data-next-action'),
            totalNudges: document.querySelectorAll('.nk-nudge').length,
        })"""
    )
    assert ready == {"nextAction": "none", "totalNudges": 0}

    # 4. Connection failure: Retry button exclusively holds the sole .nk-nudge (no dual nudge with prepare).
    _mount_page(
        page,
        "voice_identity",
        theme="light",
        viewport=(1180, 780),
        voice_status_fail=True,
        ready_selector="#voice-identity-retry:not([hidden])",
    )
    init_failed = page.evaluate(
        """() => {
            const retry = document.getElementById('voice-identity-retry');
            const prep = document.getElementById('voice-identity-prepare');
            const nudges = Array.from(document.querySelectorAll('.nk-nudge')).map((el) => el.id);
            return {
                retryVisible: Boolean(retry && !retry.hidden),
                retryPrimary: Boolean(retry && retry.classList.contains('nk-btn--primary')),
                prepNudged: Boolean(prep && prep.classList.contains('nk-nudge')),
                nudges,
            };
        }"""
    )
    assert init_failed == {
        "retryVisible": True,
        "retryPrimary": True,
        "prepNudged": False,
        "nudges": ["voice-identity-retry"],
    }

    # 5. <details> ::details-content stays clipped throughout open/close size transitions and
    #    releases overflow: visible once open settles so focus rings are not clipped;
    #    Korean single curly quotes highlight cleanly + ko.json matches its button label;
    #    voice_identity.js render() updates readiness.controls() before renderProfile().
    details_open_mid = page.evaluate(
        """async () => {
            const details = document.getElementById('voice-identity-resource-details');
            details.open = true;
            await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
            const anims = details.getAnimations({ subtree: true }).filter((a) => a.transitionProperty);
            anims.forEach((a) => {
                a.pause();
                const dur = Number(a.effect && a.effect.getComputedTiming().duration) || 360;
                a.currentTime = dur * 0.5;
            });
            const overflowMidOpen = getComputedStyle(details, '::details-content').overflow;
            anims.forEach((a) => a.play());
            return overflowMidOpen;
        }"""
    )
    assert details_open_mid == "clip"
    page.wait_for_function(
        "() => getComputedStyle(document.getElementById('voice-identity-resource-details'), '::details-content').overflow === 'visible'"
    )
    details_and_ko = page.evaluate(
        """async () => {
            const details = document.getElementById('voice-identity-resource-details');
            const overflowOpen = getComputedStyle(details, '::details-content').overflow;
            details.open = false;
            await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
            const closeAnims = details.getAnimations({ subtree: true }).filter((a) => a.transitionProperty);
            closeAnims.forEach((a) => {
                a.pause();
                const dur = Number(a.effect && a.effect.getComputedTiming().duration) || 360;
                a.currentTime = dur * 0.5;
            });
            const overflowMidClose = getComputedStyle(details, '::details-content').overflow;
            closeAnims.forEach((a) => a.play());
            const probe = document.createElement('p');
            probe.setAttribute('data-nk-highlight-refs', '');
            probe.textContent = '리소스가 없습니다. ‘리소스 복구’를 선택하세요.';
            document.body.appendChild(probe);
            window.NekoUI.highlightActionRefs(probe);
            const koRef = probe.querySelector('.nk-action-ref');
            const koRefText = koRef ? koRef.textContent : '';
            const koPreserved = probe.textContent === '리소스가 없습니다. ‘리소스 복구’를 선택하세요.';
            probe.remove();
            return { overflowOpen, overflowMidClose, koRefText, koPreserved };
        }"""
    )
    assert details_and_ko == {
        "overflowOpen": "visible",
        "overflowMidClose": "clip",
        "koRefText": "‘리소스 복구’",
        "koPreserved": True,
    }
    ko_locale = json.loads((ROOT / "static" / "locales" / "ko.json").read_text(encoding="utf-8"))["voiceIdentity"]
    assert ko_locale["resourcePrepare"] in ko_locale["setupGuideResources"]
    vi_src = (ROOT / "static" / "js" / "voice_identity.js").read_text(encoding="utf-8")
    render_block = vi_src.split("function render() {", 1)[1].split("}", 1)[0]
    assert render_block.index("readiness.controls()") < render_block.index("renderProfile()")


@pytest.mark.frontend
def test_voice_clone_provider_dropdown_unfolds_downward_not_upward(page: Page) -> None:
    """Provider dropdown must animate downward from negative Y to 0 and unfold below its trigger
    inside the viewport, never rising upward."""
    _mount_page(page, "voice_clone", theme="light", viewport=(1180, 780))
    geo = page.evaluate(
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
            const trigger = document.getElementById('voiceProvider-dropdown-trigger');
            trigger.click();
            const dropdown = document.querySelector('.api-provider-dropdown.open');
            const menu = dropdown && dropdown.querySelector('.api-provider-dropdown-menu');
            if (!dropdown || !menu) return null;
            const csInit = getComputedStyle(menu);
            const dropAnim = (menu.getAnimations ? menu.getAnimations() : []).find(
                (a) => a.animationName && a.animationName.includes('nk-dropdown-in')
            );
            let startY = null;
            let midY = null;
            let rectTopStart = null;
            let rectTopMid = null;
            if (dropAnim) {
                const dur = Number(dropAnim.effect && dropAnim.effect.getComputedTiming().duration) || 360;
                dropAnim.pause();
                dropAnim.currentTime = 0;
                startY = parseTranslateY(getComputedStyle(menu));
                rectTopStart = menu.getBoundingClientRect().top;
                dropAnim.currentTime = dur * 0.4;
                midY = parseTranslateY(getComputedStyle(menu));
                rectTopMid = menu.getBoundingClientRect().top;
                dropAnim.play();
            }
            const anims = menu.getAnimations ? menu.getAnimations({ subtree: true }) : [];
            await Promise.allSettled(anims.map((a) => a.finished));
            await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
            const endY = parseTranslateY(getComputedStyle(menu));
            const triggerRect = trigger.getBoundingClientRect();
            const menuRect = menu.getBoundingClientRect();
            const firstOpt = menu.querySelector('.api-provider-dropdown-option');
            const firstOptRect = firstOpt ? firstOpt.getBoundingClientRect() : null;
            const hit = firstOptRect
                ? document.elementFromPoint(
                    firstOptRect.left + firstOptRect.width / 2,
                    firstOptRect.top + firstOptRect.height / 2,
                )
                : null;
            return {
                animationName: csInit.animationName,
                hasDropAnim: Boolean(dropAnim),
                startY,
                midY,
                endY,
                rectTopStart,
                rectTopMid,
                rectTopEnd: menuRect.top,
                placement: dropdown.getAttribute('data-nk-placement') || '',
                triggerBottom: triggerRect.bottom,
                triggerLeft: triggerRect.left,
                triggerRight: triggerRect.right,
                menuTop: menuRect.top,
                menuBottom: menuRect.bottom,
                menuLeft: menuRect.left,
                menuHeight: menuRect.height,
                menuWidth: menuRect.width,
                viewportHeight: window.innerHeight,
                firstOptTop: firstOptRect ? firstOptRect.top : -1,
                firstOptClickable: Boolean(firstOpt && hit && firstOpt.contains(hit)),
            };
        }"""
    )
    assert geo is not None
    assert "nk-dropdown-in" in geo["animationName"], f"unexpected dropdown animation: {geo}"
    assert geo["hasDropAnim"] is True, f"nk-dropdown-in animation did not run: {geo}"
    # Verify genuine downward motion: starts strictly above resting position (< -1px) and moves down to 0.
    assert geo["startY"] < -1.0, f"dropdown did not start above resting Y (would catch upward reversal): {geo}"
    assert geo["startY"] < geo["midY"] < 0.0, f"dropdown did not move downward mid-animation: {geo}"
    assert abs(geo["endY"]) <= 0.5, f"dropdown did not settle at Y=0: {geo}"
    assert geo["rectTopStart"] < geo["rectTopMid"] < geo["rectTopEnd"], (
        f"dropdown rendered bounding rect did not move downward: {geo}"
    )
    assert geo["placement"] != "up"
    assert geo["menuHeight"] > 40
    assert geo["menuWidth"] > 100
    assert geo["menuTop"] >= geo["triggerBottom"] - 2, f"menu did not unfold below trigger: {geo}"
    assert geo["menuBottom"] <= geo["viewportHeight"], f"menu overflowed viewport bottom: {geo}"
    assert geo["menuLeft"] >= geo["triggerLeft"] - 4 and geo["menuLeft"] <= geo["triggerRight"], geo
    assert geo["firstOptTop"] >= geo["triggerBottom"] - 2, f"first option is not below trigger: {geo}"
    assert geo["firstOptClickable"] is True


@pytest.mark.frontend
def test_small_buttons_follow_canonical_neko_ui_variants_and_hover_feedback(page: Page) -> None:
    """Small/entry buttons must follow section 4.2 canonical variants: tonal/danger/ghost must
    change backgroundColor and darken over light surfaces on hover, and all buttons must produce
    a genuinely visible hover paint change without fabricated day-theme cyan borders or outer rings."""
    cases = [
        ("cloudsave_manager", [("#refresh-cloudsave-btn", "ghost")]),
        (
            "voice_clone",
            [
                (".goto-api-settings-btn", "ghost"),
                ("#refresh-voices-btn", "secondary"),
                (".file-input-label", "secondary"),
                (".voice-preview-btn", "tonal"),
                (".voice-delete-btn", "danger"),
            ],
        ),
        (
            "voice_identity",
            [
                (".voice-identity-guide-trigger", "secondary"),
                ("#voice-identity-delete", "danger"),
            ],
        ),
        ("theater", [("#theater-market-btn", "secondary"), ("#theater-delete-btn", "danger")]),
    ]
    sample_button_js = """async (el) => {
        const parseRgba = (str) => {
            const m = /^rgba?\\(([^)]+)\\)$/.exec(str);
            if (m) {
                const p = m[1].split(/[,/\\s]+/).filter(Boolean).map(Number);
                return [p[0], p[1], p[2], p.length > 3 ? p[3] : 1];
            }
            const s = /^color\\(srgb\\s+([^)]+)\\)$/.exec(str);
            if (s) {
                const p = s[1].split(/[/\\s]+/).filter(Boolean).map(Number);
                return [p[0] * 255, p[1] * 255, p[2] * 255, p.length > 3 ? p[3] : 1];
            }
            return null;
        };
        const lumOverWhite = (str) => {
            const c = parseRgba(str);
            if (!c) return null;
            const a = c[3];
            const comp = [0, 1, 2].map((i) => c[i] * a + 255 * (1 - a));
            const [r, g, b] = comp.map((v) => {
                const u = v / 255;
                return u <= 0.03928 ? u / 12.92 : Math.pow((u + 0.055) / 1.055, 2.4);
            });
            return 0.2126 * r + 0.7152 * g + 0.0722 * b;
        };
        await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
        const finiteAnims = (el.getAnimations ? el.getAnimations() : []).filter((a) => {
            const timing = a.effect && typeof a.effect.getComputedTiming === 'function'
                ? a.effect.getComputedTiming()
                : null;
            return Boolean(timing && Number.isFinite(timing.endTime));
        });
        await Promise.allSettled(finiteAnims.map((a) => a.finished));
        const cs = getComputedStyle(el);
        const hasBorder = parseFloat(cs.borderTopWidth) > 0 && cs.borderTopStyle !== 'none';
        return {
            classes: Array.from(el.classList),
            bg: cs.backgroundColor,
            bgLumOverLight: lumOverWhite(cs.backgroundColor),
            color: cs.color,
            border: hasBorder ? cs.borderTopColor : 'rgba(0, 0, 0, 0)',
            shadow: cs.boxShadow,
            filter: cs.filter === 'brightness(1)' ? 'none' : cs.filter,
        };
    }"""
    for page_key, items in cases:
        _mount_page(page, page_key, theme="light", viewport=(1180, 780))
        if page_key == "voice_identity":
            page.locator("#voice-identity-profile-manage > summary").click()
        assert page.evaluate("() => document.querySelectorAll('.nk-btn--danger-quiet').length") == 0
        for sel, expected_variant in items:
            if page_key == "voice_clone" and sel == ".voice-delete-btn":
                page.locator(".voice-list-item:has(.voice-delete-btn) .voice-more").first.click()
            loc = page.locator(sel).first
            loc.wait_for(state="visible", timeout=5000)
            page.mouse.move(4, 4)
            rest = loc.evaluate(sample_button_js)
            assert f"nk-btn--{expected_variant}" in rest["classes"], f"{page_key} {sel} expected nk-btn--{expected_variant}: {rest['classes']}"
            loc.hover()
            hovered = loc.evaluate(sample_button_js)
            # Only visible paint properties count (transparent 0px box-shadow is NOT hover feedback).
            visible_keys = ("bg", "color", "border", "filter")
            assert any(hovered[k] != rest[k] for k in visible_keys), (
                f"{page_key} {sel} showed no visible hover change (bg/color/border/filter) in light mode: "
                f"rest={rest} hovered={hovered}"
            )
            if expected_variant in ("tonal", "danger", "ghost"):
                assert hovered["bg"] != rest["bg"], (
                    f"{page_key} {sel} ({expected_variant}) must change backgroundColor on hover: "
                    f"rest={rest} hovered={hovered}"
                )
                assert rest["bgLumOverLight"] is not None and hovered["bgLumOverLight"] is not None, (
                    f"{page_key} {sel} failed to parse hover backgroundColor: rest={rest} hovered={hovered}"
                )
                assert hovered["bgLumOverLight"] < rest["bgLumOverLight"] - 0.01, (
                    f"{page_key} {sel} ({expected_variant}) hover fill must darken in Clear Window: "
                    f"restLum={rest['bgLumOverLight']:.4f} hoveredLum={hovered['bgLumOverLight']:.4f}"
                )
            # Strict day-theme invariant: no fabricated cyan thin border or outer halo box-shadow on hover.
            assert hovered["border"] != "rgb(64, 197, 241)", f"{page_key} {sel} leaked forbidden cyan hover border"
            assert hovered["shadow"] in ("none", "rgba(0, 0, 0, 0) 0px 0px 0px 0px"), (
                f"{page_key} {sel} leaked forbidden day-theme outer hover ring: {hovered['shadow']}"
            )
            if expected_variant == "danger":
                assert rest["border"] == "rgba(0, 0, 0, 0)", f"{page_key} {sel} danger button must stay borderless"

    # Starlight (dark) tonal & danger buttons must also change backgroundColor on hover (brightening over dark glass).
    _mount_page(page, "voice_clone", theme="dark", viewport=(1180, 780))
    for sel, expected_variant in ((".voice-preview-btn", "tonal"), (".voice-delete-btn", "danger")):
        if sel == ".voice-delete-btn":
            page.locator(".voice-list-item:has(.voice-delete-btn) .voice-more").first.click()
        loc = page.locator(sel).first
        loc.wait_for(state="visible", timeout=5000)
        page.mouse.move(4, 4)
        rest = loc.evaluate(sample_button_js)
        loc.hover()
        hovered = loc.evaluate(sample_button_js)
        assert hovered["bg"] != rest["bg"], (
            f"dark voice_clone {sel} ({expected_variant}) must change backgroundColor on hover: "
            f"rest={rest} hovered={hovered}"
        )


@pytest.mark.frontend
def test_theater_story_switch_reuses_dom_and_plays_transition(page: Page) -> None:
    _mount_page(page, "theater", theme="light", viewport=(1180, 780))
    page.evaluate(
        """() => {
            const cards = document.querySelectorAll('.theater-story-card');
            cards[0].__nodeIdentity = 'card-0';
            cards[1].__nodeIdentity = 'card-1';
        }"""
    )
    first_title = page.locator("#theater-detail-title").inner_text()
    # Click and sample the synchronous leave phase inside the same browser task so CI scheduling
    # jitter between two Playwright round-trips cannot let the 200ms leave transition finish early.
    leave_phase = page.evaluate(
        """() => {
            const beforeCards = document.querySelectorAll('.theater-story-card');
            const detail = document.getElementById('theater-detail-content');
            beforeCards[1].click();
            const cards = document.querySelectorAll('.theater-story-card');
            return {
                sameNode0: cards[0].__nodeIdentity === 'card-0',
                sameNode1: cards[1].__nodeIdentity === 'card-1',
                secondSelected: cards[1].getAttribute('aria-selected') === 'true',
                secondFlashed: cards[1].classList.contains('is-just-lit'),
                isLeaving: detail.classList.contains('is-leaving'),
                isInert: Boolean(detail.inert),
                titleStillOld: document.getElementById('theater-detail-title').textContent,
            };
        }"""
    )
    assert leave_phase == {
        "sameNode0": True,
        "sameNode1": True,
        "secondSelected": True,
        "secondFlashed": True,
        "isLeaving": True,
        "isInert": True,
        "titleStillOld": first_title,
    }
    # After leave + fetch complete, the detail switches ONCE, unlocks inert, and animates in cleanly.
    page.wait_for_function(
        "(oldTitle) => document.getElementById('theater-detail-content').classList.contains('is-switching') "
        "&& !document.getElementById('theater-detail-content').classList.contains('is-leaving') "
        "&& !document.getElementById('theater-detail-content').inert "
        "&& document.getElementById('theater-detail-title').textContent !== oldTitle",
        arg=first_title,
    )
    enter_phase = page.evaluate(
        """() => {
            const detail = document.getElementById('theater-detail-content');
            const hero = detail.querySelector('.theater-hero');
            return {
                detailSwitching: detail.classList.contains('is-switching'),
                heroAnim: getComputedStyle(hero).animationName,
            };
        }"""
    )
    assert enter_phase == {
        "detailSwitching": True,
        "heroAnim": "nk-content-swap",
    }


@pytest.mark.frontend
def test_voice_identity_dialog_close_no_explosion_dedup_hint_and_nudge_pauses(page: Page) -> None:
    _mount_page(
        page,
        "voice_identity",
        theme="light",
        viewport=(1180, 820),
        keep_voice_guide_open=True,
        voice_resources={
            "can_enroll": False,
            "wake_enabled": False,
            "resources": {
                "campp": {"required": True, "state": "missing"},
                "silero": {"required": True, "state": "ready"},
            },
        },
    )
    open_state = page.evaluate(
        """() => {
            const dlg = document.getElementById('voice-identity-guide');
            const confirmBtn = document.getElementById('voice-identity-guide-confirm');
            const repairBtn = document.getElementById('voice-identity-repair');
            const reenrollHint = document.getElementById('voice-identity-reenroll-hint');
            const dot = document.getElementById('voice-identity-status-dot');
            const nonNkBtns = Array.from(
                document.querySelectorAll('.voice-identity-content button, #voice-identity-guide button')
            ).filter(
                (b) => !b.classList.contains('nk-btn')
                    && !b.classList.contains('nk-select')
                    && b.id !== 'voice-identity-guide-close'
            );
            return {
                guideOpen: Boolean(dlg && dlg.open),
                openBtnH: Math.round(confirmBtn.getBoundingClientRect().height),
                openDlgW: Math.round(dlg.getBoundingClientRect().width),
                nudgeWhileModalOpen: getComputedStyle(repairBtn).animationName,
                reenrollHintDeduped: reenrollHint.classList.contains('is-duplicate-hint'),
                reenrollHintTextPreserved: reenrollHint.textContent.trim().length > 0,
                statusDotAnim: getComputedStyle(dot).animationName,
                nonNkBtnCount: nonNkBtns.length,
            };
        }"""
    )
    assert open_state["guideOpen"] is True
    assert open_state["nudgeWhileModalOpen"] == "none"
    assert open_state["reenrollHintDeduped"] is True
    assert open_state["reenrollHintTextPreserved"] is True
    assert open_state["statusDotAnim"] == "none"
    assert open_state["nonNkBtnCount"] == 0

    # Click confirm and deterministically capture/pause the closing animation inside the browser
    # (no fixed 120ms sleep race), verify exact column layout + is-just-lit, then resume and verify close.
    mid_close = page.evaluate(
        """() => new Promise((resolve, reject) => {
            const dlg = document.getElementById('voice-identity-guide');
            const confirmBtn = document.getElementById('voice-identity-guide-confirm');
            let captured = false;
            let timeoutId = null;
            const sample = () => {
                if (captured) return;
                const anims = dlg.getAnimations ? dlg.getAnimations() : [];
                if (dlg.open && !anims.length) return;
                captured = true;
                if (timeoutId !== null) clearTimeout(timeoutId);
                obs.disconnect();
                anims.forEach((a) => {
                    try {
                        a.pause();
                        const dur = a.effect && a.effect.getTiming ? Number(a.effect.getTiming().duration) : 0;
                        if (Number.isFinite(dur) && dur > 0) a.currentTime = dur * 0.4;
                    } catch (_) {}
                });
                const snap = {
                    closingBtnH: Math.round(confirmBtn.getBoundingClientRect().height),
                    closingDlgW: Math.round(dlg.getBoundingClientRect().width),
                    btnFlashed: confirmBtn.classList.contains('is-just-lit'),
                    dialogClosedAttr: !dlg.open,
                    hasCloseAnim: anims.length > 0,
                };
                anims.forEach((a) => { try { a.play(); } catch (_) {} });
                resolve(snap);
            };
            const obs = new MutationObserver(sample);
            obs.observe(dlg, { attributes: true, attributeFilter: ['open'] });
            timeoutId = setTimeout(() => {
                if (captured) return;
                captured = true;
                obs.disconnect();
                reject(new Error('voice-identity-guide did not start closing within 1500ms'));
            }, 1500);
            confirmBtn.click();
        })"""
    )
    assert mid_close["dialogClosedAttr"] is True
    assert mid_close["closingBtnH"] == open_state["openBtnH"]
    assert mid_close["closingDlgW"] == open_state["openDlgW"]
    assert mid_close["btnFlashed"] is True

    # Wait until dialog close animation finishes, then nudge resumes on repair button and pauses cleanly on hover.
    page.wait_for_function(
        "() => !document.getElementById('voice-identity-guide').open"
        " && getComputedStyle(document.getElementById('voice-identity-guide')).display === 'none'"
        " && getComputedStyle(document.getElementById('voice-identity-repair')).animationName === 'nk-nudge-wash'",
        timeout=3000,
    )
    page.locator("#voice-identity-repair").hover()
    page.wait_for_timeout(80)
    assert page.evaluate("() => getComputedStyle(document.getElementById('voice-identity-repair')).animationName") == "none"

    # Under reduced motion, .status-dot.ready keeps a green halo and #voice-identity-filter.nk-switch transition is disabled.
    page.emulate_media(reduced_motion="reduce")
    page.wait_for_timeout(60)
    reduced = page.evaluate(
        """() => {
            const dot = document.getElementById('voice-identity-status-dot');
            const sw = document.querySelector('#voice-identity-filter.nk-switch') || document.querySelector('.switch-track');
            return {
                dotAnim: getComputedStyle(dot).animationName,
                dotShadow: getComputedStyle(dot).boxShadow,
                trackTransition: getComputedStyle(sw).transitionDuration,
            };
        }"""
    )
    assert reduced["dotAnim"] == "none"
    assert "136, 152, 168" not in reduced["dotShadow"] and reduced["dotShadow"] != "none"
    assert float(reduced["trackTransition"].rstrip("s")) <= 0.001


@pytest.mark.frontend
def test_voice_clone_provider_prefix_validation_and_nk_button_motion(page: Page) -> None:
    providers_with_doubao_glm = {
        **VOICE_CLONE_API_PROVIDERS,
        "api_key_registry": {
            **VOICE_CLONE_API_PROVIDERS["api_key_registry"],
            "doubao": {"config_field": "assistApiKeyDoubao", "restricted": False},
            "glm": {"config_field": "assistApiKeyGlm", "restricted": False},
        },
        "tts_providers": [
            *VOICE_CLONE_API_PROVIDERS["tts_providers"],
            {"key": "doubao_tts", "aliases": [], "capabilities": ["clone"], "voice_design": {}},
            {"key": "glm_tts", "aliases": [], "capabilities": ["clone"], "voice_design": {}},
        ],
    }
    _mount_page(
        page,
        "voice_clone",
        theme="light",
        viewport=(1180, 780),
        api_providers=providers_with_doubao_glm,
    )
    validation = page.evaluate(
        """() => {
            const select = document.getElementById('voiceProvider');
            const input = document.getElementById('prefix');
            const describedBy = input.getAttribute('aria-describedby');
            const hasHintId = Boolean(document.getElementById('prefixHint'));

            // Doubao typing a valid ID ('S' -> 'S_' -> 'S_xeC2') must NOT flash red mid-typing;
            // invalid value flags on blur and clears immediately when corrected during input.
            select.value = 'doubao_tts';
            select.dispatchEvent(new Event('change', { bubbles: true }));
            input.value = 'S';
            input.dispatchEvent(new Event('input', { bubbles: true }));
            const doubaoPartialSNoError = !input.classList.contains('is-error') && !input.classList.contains('input-error-flash');
            input.value = 'S_';
            input.dispatchEvent(new Event('input', { bubbles: true }));
            const doubaoPartialPrefixNoError = !input.classList.contains('is-error') && !input.classList.contains('input-error-flash');
            input.value = 'S_a-b';
            input.dispatchEvent(new Event('blur', { bubbles: true }));
            const doubaoHyphenInvalidOnBlur = input.classList.contains('is-error') && input.getAttribute('aria-invalid') === 'true';
            input.value = 'S_abc123';
            input.dispatchEvent(new Event('input', { bubbles: true }));
            const doubaoValidCleared = !input.classList.contains('is-error') && input.getAttribute('aria-invalid') === 'false';

            // GLM backend sanitizes prefixes (e.g. my_voice / samplevoice1) without false red error.
            select.value = 'glm_tts';
            select.dispatchEvent(new Event('change', { bubbles: true }));
            input.value = 'my_voice';
            input.dispatchEvent(new Event('input', { bubbles: true }));
            input.dispatchEvent(new Event('blur', { bubbles: true }));
            const glmSanitizableValid = !input.classList.contains('is-error') && input.getAttribute('aria-invalid') === 'false';

            // Invalid CosyVoice prefix ab-c clears stale error when switching to MiniMax (sanitized to abc).
            select.value = 'cosyvoice';
            select.dispatchEvent(new Event('change', { bubbles: true }));
            input.value = 'ab-c';
            input.dispatchEvent(new Event('input', { bubbles: true }));
            const cosyInvalid = input.classList.contains('is-error');
            select.value = 'minimax';
            select.dispatchEvent(new Event('change', { bubbles: true }));
            const minimaxCleared = input.value === 'abc'
                && !input.classList.contains('is-error')
                && input.getAttribute('aria-invalid') === 'false';

            return {
                describedBy,
                hasHintId,
                doubaoPartialSNoError,
                doubaoPartialPrefixNoError,
                doubaoHyphenInvalidOnBlur,
                doubaoValidCleared,
                glmSanitizableValid,
                cosyInvalid,
                minimaxCleared,
            };
        }"""
    )
    assert validation == {
        "describedBy": "prefixHint",
        "hasHintId": True,
        "doubaoPartialSNoError": True,
        "doubaoPartialPrefixNoError": True,
        "doubaoHyphenInvalidOnBlur": True,
        "doubaoValidCleared": True,
        "glmSanitizableValid": True,
        "cosyInvalid": True,
        "minimaxCleared": True,
    }

    # Verify design-language click motion on segmented toggle, primary button, and secondary button,
    # and ensure switching to Voice Design keeps the design submit label instead of resetting to voice.register.
    page.evaluate(
        """() => {
            const btn = document.getElementById('btnVoiceSourceDesign');
            window.__segLitSample = null;
            if (window.__segLitObserver) window.__segLitObserver.disconnect();
            window.__segLitObserver = new MutationObserver(() => {
                if (btn && btn.classList.contains('is-just-lit') && !window.__segLitSample) {
                    const registerText = document.querySelector('.register-voice-btn .register-text');
                    window.__segLitSample = {
                        lit: true,
                        anim: getComputedStyle(btn).animationName,
                        registerTextExists: Boolean(registerText),
                        registerTextKey: registerText ? registerText.getAttribute('data-i18n') : null,
                    };
                    window.__segLitObserver.disconnect();
                }
            });
            window.__segLitObserver.observe(btn, { attributes: true, attributeFilter: ['class'] });
        }"""
    )
    page.locator("#btnVoiceSourceDesign").click()
    page.wait_for_function("() => Boolean(window.__segLitSample)", timeout=3000)
    seg_anim = page.evaluate(
        """() => {
            if (window.__segLitObserver) {
                window.__segLitObserver.disconnect();
                window.__segLitObserver = null;
            }
            const sample = window.__segLitSample;
            const registerText = document.querySelector('.register-voice-btn .register-text');
            return {
                ...sample,
                registerTextExists: Boolean(registerText),
                registerTextKey: registerText ? registerText.getAttribute('data-i18n') : null,
            };
        }"""
    )
    assert seg_anim == {
        "lit": True,
        "anim": "nk-wash",
        "registerTextExists": True,
        "registerTextKey": "voice.generateVoice",
    }

    # Verify NekoUI.playLeave ignores animationcancel from a replaced entrance animation.
    leave_guard = page.evaluate(
        """() => {
            const el = document.createElement('div');
            document.body.appendChild(el);
            let doneCount = 0;
            window.NekoUI.playLeave(el, () => { doneCount += 1; }, { timeout: 2000 });
            const cancelEnter = new AnimationEvent('animationcancel', { animationName: 'nk-panel-reveal' });
            el.dispatchEvent(cancelEnter);
            const afterEnterCancel = doneCount;
            const leaveName = String(getComputedStyle(el).animationName || '').split(',')[0].trim();
            const endLeave = new AnimationEvent('animationend', { animationName: leaveName });
            el.dispatchEvent(endLeave);
            const afterLeaveEnd = doneCount;
            el.remove();
            return { leaveName, afterEnterCancel, afterLeaveEnd };
        }"""
    )
    assert leave_guard["leaveName"] not in ("", "none")
    assert leave_guard["afterEnterCancel"] == 0
    assert leave_guard["afterLeaveEnd"] == 1

    # Clicking a disabled loading preview button with a real pointer hit-test must keep pointer-events: auto
    # and never apply the voice; clicking the same row's body must trigger the normal apply request.
    applied_urls: list[str] = []

    def track_apply_voice(route) -> None:
        if route.request.method == "PUT" and "/api/characters/catgirl/voice_id/" in route.request.url:
            applied_urls.append(route.request.url)
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"success": True}))

    page.route("**/api/characters/catgirl/voice_id/*", track_apply_voice)
    preview_geo = page.evaluate(
        """() => {
            const characterNameInput = document.getElementById('lanlan_name');
            if (characterNameInput) characterNameInput.value = 'TestCatgirl';
            const btn = document.querySelector('.voice-preview-btn');
            const item = btn.closest('.voice-list-item');
            const info = item.querySelector('.voice-info');
            btn.disabled = true;
            btn.dataset.previewState = 'loading';
            btn.scrollIntoView({ block: 'center' });
            const bRect = btn.getBoundingClientRect();
            const iRect = info.getBoundingClientRect();
            return {
                pointerEvents: getComputedStyle(btn).pointerEvents,
                bx: bRect.left + bRect.width / 2,
                by: bRect.top + bRect.height / 2,
                ix: iRect.left + Math.min(40, iRect.width / 2),
                iy: iRect.top + iRect.height / 2,
            };
        }"""
    )
    assert preview_geo["pointerEvents"] == "auto"
    page.mouse.click(preview_geo["bx"], preview_geo["by"])
    page.wait_for_timeout(120)
    assert applied_urls == []
    page.mouse.click(preview_geo["ix"], preview_geo["iy"])
    page.wait_for_timeout(200)
    assert len(applied_urls) == 1
    page.unroute("**/api/characters/catgirl/voice_id/*", track_apply_voice)

    page.locator(".register-voice-btn").click()
    page.wait_for_timeout(60)
    reg_anim = page.evaluate(
        """() => {
            const b = document.querySelector('.register-voice-btn');
            return {
                isNkPrimary: b.classList.contains('nk-btn--primary'),
                lit: b.classList.contains('is-just-lit'),
                anim: getComputedStyle(b).animationName,
                starAnim: getComputedStyle(b, '::after').animationName,
            };
        }"""
    )
    assert reg_anim == {"isNkPrimary": True, "lit": True, "anim": "nk-wash", "starAnim": "nk-twinkle"}

    page.locator("#refresh-voices-btn").click()
    page.wait_for_timeout(50)
    ref_anim = page.evaluate(
        "() => ({ isSecondary: document.getElementById('refresh-voices-btn').classList.contains('nk-btn--secondary'), anim: getComputedStyle(document.getElementById('refresh-voices-btn')).animationName })"
    )
    assert ref_anim == {"isSecondary": True, "anim": "none"}


@pytest.mark.frontend
def test_cloudsave_groupcard_alignment_and_empty_local_vs_workshop_conflict(page: Page) -> None:
    conflict_summary = {
        **CLOUDSAVE_SUMMARY,
        "items": [
            {
                "character_name": "小葵",
                "display_name": "小葵",
                "sync_status": "local_only",
                "available_actions": ["upload"],
                "has_local": True,
                "has_cloud": True,
                "local_exists": True,
                "cloud_exists": True,
                "local_origin_source": "",
                "cloud_origin_source": "steam_workshop",
                "local_updated_at": "2026-12-07T11:50:00Z",
                "cloud_updated_at": "2026-12-07T12:00:00Z",
                "local_summary": {"memory_count": 10, "model_source": "builtin"},
                "cloud_summary": {"memory_count": 12, "model_source": "steam_workshop"},
                "warnings": [],
                "resource_sources": [],
            }
        ],
    }
    _mount_page(
        page,
        "cloudsave_manager",
        theme="light",
        viewport=(1180, 780),
        cloudsave_summary=conflict_summary,
    )
    page.locator(".cloudsave-item-header").first.click()
    page.wait_for_selector(".cloudsave-item.is-open .nk-kv__row")
    metrics = page.evaluate(
        """() => {
            const item = document.querySelector('.cloudsave-item');
            const copy = item.querySelector('.cloudsave-item-copy').getBoundingClientRect();
            const btn = item.querySelector('.cloudsave-item-expand').getBoundingClientRect();
            const mid = (r) => r.top + r.height / 2;
            const note = document.getElementById('cloudsave-name-note');
            const actionBtns = Array.from(item.querySelectorAll('.cloudsave-item-actions button'));
            return {
                usesGroupcard: Boolean(document.querySelector('.cloudsave-group.nk-groupcard')),
                alignDiffPx: Math.abs(mid(btn) - mid(copy)),
                conflictNoteVisible: Boolean(note && !note.hidden),
                subtitleShown: Boolean(item.querySelector('.cloudsave-item-subtitle')),
                kvRowCount: item.querySelectorAll('.nk-kv__row').length,
                allActionsUseNkBtn: actionBtns.length > 0 && actionBtns.every((b) => b.classList.contains('nk-btn')),
            };
        }"""
    )
    assert metrics["usesGroupcard"] is True
    assert metrics["alignDiffPx"] <= 2.0
    assert metrics["conflictNoteVisible"] is True
    # The name is the profile name, and the relation state is a badge already: no second line repeats either.
    assert metrics["subtitleShown"] is False
    assert metrics["kvRowCount"] >= 6
    assert metrics["allActionsUseNkBtn"] is True

    # Collapsing and reopening a character row must animate smoothly with deterministic Web Animations
    # sampling (no fixed timeout races) and keep overflow: clip throughout the size transition while
    # restoring overflow: visible once open finishes.
    page.wait_for_function(
        """() => {
            const d = document.querySelector('.cloudsave-item-details');
            return d && !d.hidden && getComputedStyle(d).overflow === 'visible'
                && d.getAnimations().filter((a) => a.transitionProperty).length === 0;
        }"""
    )
    open_h = page.evaluate(
        "() => Math.round(document.querySelector('.cloudsave-item-details').getBoundingClientRect().height)"
    )
    mid_collapse = page.evaluate(
        """async () => {
            const header = document.querySelector('.cloudsave-item-header');
            const d = document.querySelector('.cloudsave-item-details');
            header.click();
            await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
            const anims = d.getAnimations().filter((a) => a.transitionProperty);
            anims.forEach((a) => {
                a.pause();
                const dur = Number(a.effect && a.effect.getComputedTiming().duration) || 360;
                a.currentTime = dur * 0.5;
            });
            const cs = getComputedStyle(d);
            const snap = {
                hidden: d.hidden,
                disp: cs.display,
                h: Math.round(d.getBoundingClientRect().height),
                op: parseFloat(cs.opacity),
                ov: cs.overflow,
                animCount: anims.length,
            };
            anims.forEach((a) => a.play());
            return snap;
        }"""
    )
    assert mid_collapse["animCount"] >= 2
    assert mid_collapse["hidden"] is True
    assert mid_collapse["disp"] == "block"
    assert 0 < mid_collapse["h"] < open_h
    assert 0 < mid_collapse["op"] < 1
    assert mid_collapse["ov"] == "clip"
    page.wait_for_function("() => getComputedStyle(document.querySelector('.cloudsave-item-details')).display === 'none'")

    mid_reopen_ov = page.evaluate(
        """async () => {
            const header = document.querySelector('.cloudsave-item-header');
            const d = document.querySelector('.cloudsave-item-details');
            header.click();
            await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
            const anims = d.getAnimations().filter((a) => a.transitionProperty);
            anims.forEach((a) => {
                a.pause();
                const dur = Number(a.effect && a.effect.getComputedTiming().duration) || 360;
                a.currentTime = dur * 0.5;
            });
            const ov = getComputedStyle(d).overflow;
            anims.forEach((a) => a.play());
            return ov;
        }"""
    )
    assert mid_reopen_ov == "clip"
    page.wait_for_function("() => getComputedStyle(document.querySelector('.cloudsave-item-details')).overflow === 'visible'")

    # Two distinct Steam Workshop items sharing the same character name must also show the conflict note.
    workshop_id_conflict = {
        **CLOUDSAVE_SUMMARY,
        "items": [
            {
                "character_name": "小雪",
                "display_name": "小雪",
                "sync_status": "both",
                "available_actions": ["upload", "download"],
                "has_local": True,
                "has_cloud": True,
                "local_exists": True,
                "cloud_exists": True,
                "local_origin_source": "steam_workshop",
                "local_origin_source_id": "111111111",
                "cloud_origin_source": "steam_workshop",
                "cloud_origin_source_id": "222222222",
                "local_updated_at": "2026-12-07T11:50:00Z",
                "cloud_updated_at": "2026-12-07T12:00:00Z",
                "local_summary": {"memory_count": 5, "model_source": "steam_workshop"},
                "cloud_summary": {"memory_count": 7, "model_source": "steam_workshop"},
                "warnings": [],
                "resource_sources": [],
            }
        ],
    }
    _mount_page(
        page,
        "cloudsave_manager",
        theme="light",
        viewport=(1180, 780),
        cloudsave_summary=workshop_id_conflict,
    )
    assert page.evaluate("() => !document.getElementById('cloudsave-name-note').hidden") is True


@pytest.mark.frontend
def test_theater_detail_meta_no_clip_and_nk_button_motion_and_focus(page: Page) -> None:
    _mount_page(page, "theater", theme="light", viewport=(1180, 780))
    check = page.evaluate(
        """() => {
            const content = document.querySelector('.theater-detail-content');
            const meta = document.getElementById('theater-detail-meta');
            const title = document.getElementById('theater-detail-title');
            meta.textContent = 'NEKO_NUMERIC_DRAMA · ZH-CN · REV.DRAFT_1-MOUNTAIN9-QUALITY20261027-ENDING-WORKSHOP20261105-BOUNDARIES-HANDOFF';
            title.textContent = 'SuperLongUnspacedTheaterDetailHeadingTitleWithoutAnySpaces';
            const cr = content.getBoundingClientRect();
            const mr = meta.getBoundingClientRect();
            const startBtn = document.getElementById('theater-start-btn');
            const contBtn = document.getElementById('theater-continue-btn');
            const delBtn = document.getElementById('theater-delete-btn');
            const confirmBtn = document.getElementById('theater-modal-confirm');
            return {
                metaNoRightOverflow: mr.right <= cr.right + 1,
                titleNoHorizontalOverflow: title.scrollWidth - title.clientWidth <= 1,
                allNkBtns: [startBtn, contBtn, delBtn, confirmBtn].every((b) => b.classList.contains('nk-btn')),
                startIsPrimary: startBtn.classList.contains('nk-btn--primary'),
            };
        }"""
    )
    assert check == {
        "metaNoRightOverflow": True,
        "titleNoHorizontalOverflow": True,
        "allNkBtns": True,
        "startIsPrimary": True,
    }

    # Clicking delete keeps native borderless danger styling (no fabricated ripple) and opens confirm modal
    # whose confirm button preserves .nk-btn--primary so NekoUI.flash + waitFlash work on danger confirms too.
    page.locator("#theater-delete-btn").click()
    page.wait_for_selector("#theater-modal:not([hidden])")
    modal_check = page.evaluate(
        """() => ({
            deleteAnim: getComputedStyle(document.getElementById('theater-delete-btn')).animationName,
            deleteDanger: document.getElementById('theater-delete-btn').classList.contains('nk-btn--danger'),
            confirmPrimary: document.getElementById('theater-modal-confirm').classList.contains('nk-btn--primary'),
            confirmDangerClass: document.getElementById('theater-modal-confirm').classList.contains('theater-danger'),
        })"""
    )
    assert modal_check == {
        "deleteAnim": "none",
        "deleteDanger": True,
        "confirmPrimary": True,
        "confirmDangerClass": True,
    }
    # Clicking modal confirm triggers is-just-lit and waits for flash instead of snapping the modal closed at 0ms.
    confirm_click = page.evaluate(
        """() => {
            const btn = document.getElementById('theater-modal-confirm');
            const modal = document.getElementById('theater-modal');
            const origFetch = window.fetch;
            window.fetch = () => new Promise(() => {});
            try {
                btn.click();
                return {
                    flashed: btn.classList.contains('is-just-lit'),
                    modalStillOpenDuringFlash: !modal.hidden,
                    btnAnim: getComputedStyle(btn).animationName,
                };
            } finally {
                window.fetch = origFetch;
            }
        }"""
    )
    assert confirm_click == {
        "flashed": True,
        "modalStillOpenDuringFlash": True,
        "btnAnim": "nk-wash",
    }
    page.wait_for_selector("#theater-modal[hidden]", state="attached")

    # Inline feedback and End button must execute real allow-discrete collapse transitions from
    # a visible state: stay rendered mid-collapse and reach display: none once the transition finishes.
    transition_check = page.evaluate(
        """async () => {
            const nextTwoFrames = () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
            const sampleCollapse = async (el, prepareVisible) => {
                prepareVisible();
                await nextTwoFrames();
                el.getAnimations().forEach((a) => a.finish());
                await nextTwoFrames();
                const openRect = el.getBoundingClientRect();
                const openDisp = getComputedStyle(el).display;
                el.hidden = true;
                void el.offsetWidth;
                let anims = el.getAnimations().filter((a) => a.transitionProperty);
                if (!anims.length) {
                    await nextTwoFrames();
                    anims = el.getAnimations().filter((a) => a.transitionProperty);
                }
                anims.forEach((a) => {
                    a.pause();
                    const dur = Number(a.effect && a.effect.getComputedTiming().duration) || 360;
                    a.currentTime = dur * 0.5;
                });
                const midCs = getComputedStyle(el);
                const midRect = el.getBoundingClientRect();
                const snap = {
                    openDisp,
                    openW: Math.round(openRect.width),
                    openH: Math.round(openRect.height),
                    midHidden: el.hidden,
                    midDisp: midCs.display,
                    midW: Math.round(midRect.width),
                    midH: Math.round(midRect.height),
                    midOp: parseFloat(midCs.opacity),
                    animCount: anims.length,
                    hasDisplayProp: midCs.transitionProperty.includes('display'),
                };
                anims.forEach((a) => a.play());
                return snap;
            };
            const fb = document.getElementById('theater-inline-feedback');
            const endBtn = document.getElementById('theater-end-btn');
            const fbSnap = await sampleCollapse(fb, () => {
                fb.textContent = 'Inline feedback discrete transition check';
                fb.hidden = false;
            });
            const endSnap = await sampleCollapse(endBtn, () => {
                endBtn.disabled = false;
                endBtn.hidden = false;
            });
            return { fb: fbSnap, endBtn: endSnap };
        }"""
    )
    assert transition_check["fb"]["openDisp"] != "none"
    assert transition_check["fb"]["midHidden"] is True
    assert transition_check["fb"]["hasDisplayProp"] is True
    assert transition_check["fb"]["animCount"] >= 2
    assert transition_check["fb"]["midDisp"] != "none"
    assert 0 < transition_check["fb"]["midH"] < transition_check["fb"]["openH"]
    assert 0 < transition_check["fb"]["midOp"] < 1

    assert transition_check["endBtn"]["openDisp"] != "none"
    assert transition_check["endBtn"]["midHidden"] is True
    assert transition_check["endBtn"]["hasDisplayProp"] is True
    assert transition_check["endBtn"]["animCount"] >= 2
    assert transition_check["endBtn"]["midDisp"] != "none"
    assert 0 < transition_check["endBtn"]["midW"] < transition_check["endBtn"]["openW"]
    assert 0 < transition_check["endBtn"]["midOp"] < 1

    page.wait_for_function(
        """() => getComputedStyle(document.getElementById('theater-inline-feedback')).display === 'none'
            && getComputedStyle(document.getElementById('theater-end-btn')).display === 'none'""",
        timeout=3000,
    )

    # Active session: End button is secondary (not danger, keeping only 2 danger buttons on screen),
    # gives visible hover feedback, and Continue keeps its lit gradient intact + stays visibly bright
    # during its click wash even while busy/disabled.
    _mount_page(
        page,
        "theater",
        theme="light",
        viewport=(1180, 780),
        theater_active_session={
            "session_id": "sess-active-1",
            "story_package_id": "story-1",
            "revision": 1,
            "lifecycle_revision": 1,
            "status": "active",
            "continuation_allowed": True,
        },
        ready_selector="#theater-end-btn:not([hidden])",
    )
    danger_audit = page.evaluate(
        """() => {
            const visibleDangers = Array.from(document.querySelectorAll('.nk-btn--danger')).filter((el) => {
                const r = el.getBoundingClientRect();
                return !el.hidden && r.width > 0 && r.height > 0 && getComputedStyle(el).display !== 'none';
            }).map((el) => el.id || el.className);
            const endBtn = document.getElementById('theater-end-btn');
            const cs = getComputedStyle(endBtn);
            return {
                visibleDangers,
                endIsSecondary: endBtn.classList.contains('nk-btn--secondary') && !endBtn.classList.contains('nk-btn--danger'),
                endIdle: { bg: cs.backgroundColor, color: cs.color, filter: cs.filter, border: cs.borderTopColor },
            };
        }"""
    )
    assert danger_audit["endIsSecondary"] is True
    assert len(danger_audit["visibleDangers"]) == 2, f"Expected exactly 2 danger buttons on theater screen: {danger_audit}"
    page.locator("#theater-end-btn").hover()
    page.wait_for_function(
        """(idle) => {
            const cs = getComputedStyle(document.getElementById('theater-end-btn'));
            return cs.backgroundColor !== idle.bg
                || cs.color !== idle.color
                || cs.filter !== idle.filter
                || cs.borderTopColor !== idle.border;
        }""",
        arg=danger_audit["endIdle"],
    )
    continue_click = page.evaluate(
        """() => {
            const btn = document.getElementById('theater-continue-btn');
            const origFetch = window.fetch;
            let releaseFetch = null;
            let anims = [];
            window.fetch = function (input, init) {
                const url = typeof input === 'string' ? input : (input && input.url) || '';
                if (url.includes('/api/theater-numeric/session/sess-active-1')) {
                    return new Promise((resolve) => {
                        releaseFetch = () => resolve(origFetch.call(window, input, init));
                    });
                }
                return origFetch.call(window, input, init);
            };
            try {
                btn.click();
                anims = btn.getAnimations({ subtree: true });
                anims.forEach((a) => {
                    a.pause();
                    const dur = Number(a.effect && a.effect.getComputedTiming().duration) || 360;
                    if (Number.isFinite(dur) && dur > 0) a.currentTime = dur * 0.5;
                });
                const cs = getComputedStyle(btn);
                return {
                    isJustLit: btn.classList.contains('is-just-lit'),
                    disabled: btn.disabled,
                    opacity: parseFloat(cs.opacity),
                    anim: cs.animationName,
                    afterAnim: getComputedStyle(btn, '::after').animationName,
                    bgSize: cs.backgroundSize,
                    statusKey: document.getElementById('theater-selector-status').getAttribute('data-i18n'),
                };
            } finally {
                window.fetch = origFetch;
                anims.forEach((a) => a.play());
                if (releaseFetch) releaseFetch();
            }
        }"""
    )
    assert continue_click["isJustLit"] is True
    assert continue_click["disabled"] is True
    assert continue_click["opacity"] >= 0.99
    assert continue_click["anim"] == "nk-wash"
    assert continue_click["afterAnim"] == "nk-twinkle"
    assert continue_click["bgSize"].endswith("100% 100%")
    assert continue_click["statusKey"] == "theater.loading"


@pytest.mark.frontend
def test_voice_clone_preview_button_motion_and_remote_voice_modal_styling(page: Page) -> None:
    _mount_page(page, "voice_clone", theme="light", viewport=(1180, 820))
    preview_motion = page.evaluate(
        """() => {
            const btn = document.querySelector('.voice-preview-btn');
            if (!btn) return null;
            setVoicePreviewButtonState(btn, 'loading');
            const loadingOpacity = parseFloat(getComputedStyle(btn).opacity);
            const loadingSpinnerAnim = getComputedStyle(btn, '::before').animationName;
            setVoicePreviewButtonState(btn, 'playing');
            const playingOpacity = parseFloat(getComputedStyle(btn).opacity);
            const playingFlashed = btn.classList.contains('is-just-lit');
            const playingAnim = getComputedStyle(btn).animationName;
            const playingWaveAnim = getComputedStyle(btn.parentElement.querySelector('.voice-mini-wave line')).animationName;
            setVoicePreviewButtonState(btn, 'idle');
            const idleCs = getComputedStyle(btn);
            return {
                loadingOpacity,
                loadingSpinnerAnim,
                playingOpacity,
                playingFlashed,
                playingAnim,
                playingWaveAnim,
                idleRestored: !btn.disabled && !btn.dataset.previewState && idleCs.cursor === 'pointer',
            };
        }"""
    )
    assert preview_motion is not None
    assert preview_motion["loadingOpacity"] >= 0.85
    assert preview_motion["loadingSpinnerAnim"] == "vc-preview-spin"
    assert preview_motion["playingOpacity"] >= 0.99
    assert preview_motion["playingFlashed"] is True
    assert preview_motion["playingAnim"] == "nk-wash"
    assert preview_motion["playingWaveAnim"] == "voice-preview-wave"
    assert preview_motion["idleRestored"] is True

    # Open the "导入已有音色" modal and verify zero naked buttons, non-wrapping headers, and ghost fade-out on close.
    page.wait_for_selector("#importExistingVoice:not([hidden])")
    page.locator("#importExistingVoice").click()
    page.wait_for_selector(".remote-voice-table tbody tr")
    modal_audit = page.evaluate(
        """() => {
            const dialog = document.querySelector('.remote-voice-dialog');
            const buttons = Array.from(dialog.querySelectorAll('button'));
            const nonNkButtons = buttons.filter((b) => !b.classList.contains('nk-btn')).map((b) => b.textContent.trim());
            const primaryBtns = buttons.filter((b) => b.classList.contains('nk-btn--primary'));
            const ths = Array.from(dialog.querySelectorAll('.remote-voice-table th'));
            const firstThH = ths[0] ? Math.round(ths[0].getBoundingClientRect().height) : 999;
            const lastThH = ths[ths.length - 1] ? Math.round(ths[ths.length - 1].getBoundingClientRect().height) : 999;
            const statusCell = dialog.querySelector('.remote-voice-table tbody tr td:last-child');
            const statusCellH = statusCell ? Math.round(statusCell.getBoundingClientRect().height) : 999;
            return {
                buttonCount: buttons.length,
                nonNkButtons,
                primaryCount: primaryBtns.length,
                firstThH,
                lastThH,
                statusCellH,
            };
        }"""
    )
    assert modal_audit["buttonCount"] >= 5
    assert modal_audit["nonNkButtons"] == []
    assert modal_audit["primaryCount"] == 1
    assert modal_audit["firstThH"] <= 48
    assert modal_audit["lastThH"] <= 48
    assert modal_audit["statusCellH"] <= 56

    close_ghost = page.evaluate(
        """() => {
            window.RemoteVoiceManager.close();
            const dialogNow = document.querySelector('.remote-voice-dialog');
            const ghostOverlay = document.querySelector('.remote-voice-overlay--ghost');
            return {
                dialogRemovedSynchronously: dialogNow === null,
                ghostPresent: ghostOverlay !== null,
                ghostLeaving: !!ghostOverlay && ghostOverlay.classList.contains('nk-surface-leave'),
            };
        }"""
    )
    assert close_ghost == {
        "dialogRemovedSynchronously": True,
        "ghostPresent": True,
        "ghostLeaving": True,
    }


@pytest.mark.frontend
@pytest.mark.parametrize("action,width,theme", [("prepare", 1240, "dark"), ("repair", 1353, "light"), ("repair", 390, "light")])
def test_voice_identity_resource_progress_keeps_one_action_row(page: Page, action: str, width: int, theme: str) -> None:
    _mount_page(
        page, "voice_identity", theme=theme, viewport=(width, 900),
        voice_status={**VOICE_IDENTITY_STATUS, "has_profile": False, "requested_enabled": False,
                      "effective_enabled": False, "effective_reason": "no_profile"},
        voice_resources={"can_enroll": False, "resources": {"campp": {"required": True, "state": "missing"}}},
        ready_selector="#voice-identity-repair",
    )

    def operation(route):
        path = urlparse(route.request.url).path
        if path.endswith("/operations"):
            route.fulfill(json={"operation_id": "test-progress"})
        elif path.endswith("/start"):
            route.fulfill(json={})
        else:
            route.fulfill(json={"state": "running", "progress_detail": {
                "phase": "downloading" if action == "repair" else "checking", "resource": "campp",
                "downloaded_bytes": 12000000, "total_bytes": 28300000, "attempt": 3,
            }})

    page.route("**/resources/operations**", operation)
    page.locator(f"#voice-identity-{action}").click()
    page.wait_for_function("() => document.getElementById('voice-identity-resource-phase').textContent.includes('CAM++')")
    assert page.locator(".resource-actions button:visible").count() == 2
    assert page.locator(".resource-attempt").is_visible() == (action == "repair")
    cancel = page.locator("#voice-identity-resource-cancel")
    assert cancel.is_enabled()
    page.wait_for_function("""() => {
        const busy = document.querySelector('.resource-actions .is-loading').getBoundingClientRect();
        const cancel = document.getElementById('voice-identity-resource-cancel').getBoundingClientRect();
        return cancel.width > 40 && busy.right < cancel.left
            && Math.abs(busy.top + busy.height / 2 - cancel.top - cancel.height / 2) < 2;
    }""", timeout=3000)


@pytest.mark.frontend
def test_voice_identity_prepare_no_snap_cut_and_no_scroll_jump(page: Page) -> None:
    _mount_page(
        page,
        "voice_identity",
        theme="light",
        viewport=(1180, 620),
        voice_resources={
            "can_enroll": False,
            "wake_enabled": False,
            "resources": {
                "campp": {"required": True, "state": "missing"},
                "silero": {"required": True, "state": "ready"},
                "noise_reduction": {"required": True, "state": "ready"},
            },
        },
    )
    # Clicking "检查并加载资源" in missing-resources state must:
    # 1. Keep primary button identity on "修复资源" (no 0ms rip-off to gray secondary);
    # 2. Keep scrollTop unchanged (preventScroll: true on #voice-input-title focus);
    # 3. Declare two-way allow-discrete transitions on progress panel, resource message, overview, and cancel button.
    repair_state_check = page.evaluate(
        """() => {
            const scroller = document.querySelector('.voice-identity-shell > .container-content');
            const scrollBefore = scroller ? scroller.scrollTop : window.scrollY;
            const winScrollBefore = window.scrollY;
            const origFetch = window.fetch;
            window.fetch = (input, init) => {
                const url = typeof input === 'string' ? input : (input && input.url) || '';
                if (url.includes('/resources/operations')) return new Promise(() => {});
                return origFetch.call(window, input, init);
            };
            const progressPanel = document.getElementById('voice-identity-resource-progress-panel');
            const cancelBtn = document.getElementById('voice-identity-resource-cancel');
            const overview = document.querySelector('.resource-overview');
            const overviewBeforeW = overview ? Math.round(overview.getBoundingClientRect().width) : 0;
            const hiddenProgressTransition = getComputedStyle(progressPanel).transitionProperty;
            const hiddenCancelTransition = getComputedStyle(cancelBtn).transitionProperty;
            try {
                document.getElementById('voice-identity-prepare').click();
                const repairBtn = document.getElementById('voice-identity-repair');
                const prepareBtn = document.getElementById('voice-identity-prepare');
                const overviewAfterW = overview ? Math.round(overview.getBoundingClientRect().width) : 0;
                const scrollAfter = scroller ? scroller.scrollTop : window.scrollY;
                const winScrollAfter = window.scrollY;
                return {
                    repairStillPrimary: repairBtn.classList.contains('nk-btn--primary'),
                    prepareLoading: prepareBtn.classList.contains('is-loading'),
                    prepareLoadingOpacity: parseFloat(getComputedStyle(prepareBtn).opacity),
                    overviewWidthStable: Math.abs(overviewBeforeW - innerWidth * .908 * .24) <= 1
                        && Math.abs(overviewBeforeW - overview.closest('.resource-card').clientWidth) <= 1
                        && Math.abs(overviewAfterW - overviewBeforeW) <= 1,
                    scrollUnchanged: Math.abs(scrollAfter - scrollBefore) <= 1 && Math.abs(winScrollAfter - winScrollBefore) <= 1,
                    progressHasBlockSizeAndDisplay: hiddenProgressTransition.includes('block-size') && hiddenProgressTransition.includes('display'),
                    cancelHasDiscreteDisplay: hiddenCancelTransition.includes('display'),
                };
            } finally {
                window.fetch = origFetch;
            }
        }"""
    )
    assert repair_state_check["repairStillPrimary"] is True
    assert repair_state_check["prepareLoading"] is True
    assert repair_state_check["prepareLoadingOpacity"] >= 0.99
    assert repair_state_check["overviewWidthStable"] is True
    assert repair_state_check["scrollUnchanged"] is True
    assert repair_state_check["progressHasBlockSizeAndDisplay"] is True
    assert repair_state_check["cancelHasDiscreteDisplay"] is True

    # In prepare-needed state (models present on disk, not yet loaded), clicking primary "检查并加载资源"
    # keeps .nk-btn--primary + .is-just-lit at full opacity so its click wash is never cut off at 0ms.
    _mount_page(
        page,
        "voice_identity",
        theme="light",
        viewport=(1180, 620),
        voice_resources={
            "can_enroll": False,
            "wake_enabled": False,
            "resources": {
                "campp": {"required": True, "state": "present"},
                "silero": {"required": True, "state": "present"},
                "noise_reduction": {"required": True, "state": "present"},
            },
        },
    )
    prepare_primary_check = page.evaluate(
        """() => {
            const origFetch = window.fetch;
            window.fetch = (input, init) => {
                const url = typeof input === 'string' ? input : (input && input.url) || '';
                if (url.includes('/resources/operations')) return new Promise(() => {});
                return origFetch.call(window, input, init);
            };
            try {
                const prepareBtn = document.getElementById('voice-identity-prepare');
                const wasPrimary = prepareBtn.classList.contains('nk-btn--primary');
                prepareBtn.click();
                return {
                    wasPrimary,
                    stillPrimary: prepareBtn.classList.contains('nk-btn--primary'),
                    flashed: prepareBtn.classList.contains('is-just-lit'),
                    opacity: parseFloat(getComputedStyle(prepareBtn).opacity),
                };
            } finally {
                window.fetch = origFetch;
            }
        }"""
    )
    assert prepare_primary_check == {
        "wasPrimary": True,
        "stillPrimary": True,
        "flashed": True,
        "opacity": 1.0,
    }


@pytest.mark.frontend
def test_cloudsave_name_note_has_two_way_discrete_transition(page: Page) -> None:
    """Cloudsave name-conflict note must animate both expand and collapse with intermediate frames
    when toggling between conflict and non-conflict summaries."""
    conflict_summary = {
        **CLOUDSAVE_SUMMARY,
        "items": [
            {
                "character_name": "小葵",
                "display_name": "小葵",
                "sync_status": "local_only",
                "available_actions": ["upload"],
                "has_local": True,
                "has_cloud": True,
                "local_exists": True,
                "cloud_exists": True,
                "local_origin_source": "",
                "cloud_origin_source": "steam_workshop",
                "local_updated_at": "2026-12-07T11:50:00Z",
                "cloud_updated_at": "2026-12-07T12:00:00Z",
                "local_summary": {"memory_count": 10, "model_source": "builtin"},
                "cloud_summary": {"memory_count": 12, "model_source": "steam_workshop"},
                "warnings": [],
                "resource_sources": [],
            }
        ],
    }
    _mount_page(page, "cloudsave_manager", theme="light", viewport=(1180, 820))
    assert page.evaluate(
        "() => { const n = document.getElementById('cloudsave-name-note'); return Boolean(n && n.hidden && getComputedStyle(n).display === 'none'); }"
    ) is True

    page.evaluate(
        """({ conflictSummary, cleanSummary }) => {
            const origFetch = window.fetch.bind(window);
            window.__nextSummary = conflictSummary;
            window.__cleanSummary = cleanSummary;
            window.fetch = (input, init) => {
                const url = typeof input === 'string' ? input : (input && input.url) || '';
                if (url.includes('/api/cloudsave/summary')) {
                    return Promise.resolve(new Response(JSON.stringify(window.__nextSummary), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' },
                    }));
                }
                return origFetch(input, init);
            };
            window.__armNoteMidSampler = (expectHidden) => {
                const note = document.getElementById('cloudsave-name-note');
                window.__noteMidSample = null;
                if (window.__noteMidObserver) window.__noteMidObserver.disconnect();
                window.__noteMidObserver = new MutationObserver(() => {
                    if (note.hidden !== expectHidden || window.__noteMidSample) return;
                    window.__noteMidObserver.disconnect();
                    let attempts = 0;
                    const capture = () => {
                        const anims = note.getAnimations().filter((a) => a.transitionProperty);
                        if (!anims.length && attempts < 3) {
                            attempts += 1;
                            requestAnimationFrame(capture);
                            return;
                        }
                        anims.forEach((a) => {
                            a.pause();
                            const dur = Number(a.effect && a.effect.getComputedTiming().duration) || 360;
                            a.currentTime = dur * 0.5;
                        });
                        const cs = getComputedStyle(note);
                        window.__noteMidSample = {
                            hidden: note.hidden,
                            disp: cs.display,
                            h: Math.round(note.getBoundingClientRect().height),
                            op: parseFloat(cs.opacity),
                            animCount: anims.length,
                            hasBlockSize: cs.transitionProperty.includes('block-size'),
                            hasDisplay: cs.transitionProperty.includes('display'),
                            hasOpacity: cs.transitionProperty.includes('opacity'),
                        };
                        anims.forEach((a) => a.play());
                    };
                    void note.offsetWidth;
                    capture();
                });
                window.__noteMidObserver.observe(note, { attributes: true, attributeFilter: ['hidden'] });
            };
        }""",
        {"conflictSummary": conflict_summary, "cleanSummary": CLOUDSAVE_SUMMARY},
    )

    # Expand: clean summary -> conflict summary
    page.evaluate("() => window.__armNoteMidSampler(false)")
    page.locator("#refresh-cloudsave-btn").click()
    page.wait_for_function("() => Boolean(window.__noteMidSample)", timeout=4000)
    mid_expand = page.evaluate("() => window.__noteMidSample")
    page.wait_for_function(
        """() => {
            const note = document.getElementById('cloudsave-name-note');
            const list = document.getElementById('cloudsave-list');
            return Boolean(
                note && !note.hidden
                && note.getAnimations().filter((a) => a.transitionProperty).length === 0
                && parseFloat(getComputedStyle(note).opacity) >= 0.99
                && list && !list.inert && !list.classList.contains('nk-swap-leaving')
            );
        }""",
        timeout=4000,
    )
    open_h = page.evaluate("() => Math.round(document.getElementById('cloudsave-name-note').getBoundingClientRect().height)")
    assert mid_expand["hidden"] is False
    assert mid_expand["disp"] != "none"
    assert mid_expand["animCount"] >= 2
    assert mid_expand["hasBlockSize"] is True
    assert mid_expand["hasOpacity"] is True
    assert 0 < mid_expand["h"] < open_h, f"Expand lacked intermediate height: mid={mid_expand}, open_h={open_h}"
    assert 0 < mid_expand["op"] < 1, f"Expand lacked intermediate opacity: {mid_expand}"

    # Collapse: conflict summary -> clean summary
    page.evaluate("() => { window.__nextSummary = window.__cleanSummary; window.__armNoteMidSampler(true); }")
    page.locator("#refresh-cloudsave-btn").click()
    page.wait_for_function("() => Boolean(window.__noteMidSample)", timeout=4000)
    mid_collapse = page.evaluate("() => window.__noteMidSample")
    assert mid_collapse["hidden"] is True
    assert mid_collapse["disp"] != "none", f"Collapse snapped to display:none immediately: {mid_collapse}"
    assert mid_collapse["animCount"] >= 2
    assert mid_collapse["hasBlockSize"] is True
    assert mid_collapse["hasDisplay"] is True
    assert mid_collapse["hasOpacity"] is True
    assert 0 < mid_collapse["h"] < open_h, f"Collapse lacked intermediate height: mid={mid_collapse}, open_h={open_h}"
    assert 0 < mid_collapse["op"] < 1, f"Collapse lacked intermediate opacity: {mid_collapse}"
    page.wait_for_function(
        "() => getComputedStyle(document.getElementById('cloudsave-name-note')).display === 'none'",
        timeout=4000,
    )


@pytest.mark.frontend
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_async_list_refresh_uses_smooth_swap_in_both_themes(page: Page, theme: str) -> None:
    """Async list refreshes (remote voice import dialog, voice list, cloudsave list) must use the
    shared NekoUI.beginSwapLeave + NekoUI.smoothSwap primitives instead of 0ms snap-collapse/pop-in."""
    _mount_page(page, "voice_clone", theme=theme, viewport=(1180, 820))
    remote_round = {"n": 0}

    def handle_remote_context(route) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(
                {
                    "success": True,
                    "provider": "cosyvoice",
                    "context_token": "tok_swap",
                    "configured": True,
                    "capabilities": {"list": True, "overwrite": False, "manual_import": True},
                    "required_fields": [],
                }
            ),
        )

    def handle_remote_list(route) -> None:
        remote_round["n"] += 1
        if "cursor=page2" in route.request.url:
            voices = [{"voice_id": f"rv_more_{i}", "name": f"More {i}", "status": "ready"} for i in range(2)]
            nxt = None
        elif remote_round["n"] == 1:
            voices = [{"voice_id": f"rv_init_{i}", "name": f"Init {i}", "status": "ready"} for i in range(3)]
            nxt = "page2"
        else:
            voices = [{"voice_id": f"rv_ref_{i}", "name": f"Refreshed {i}", "status": "ready"} for i in range(6)]
            nxt = "page2"
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"success": True, "voices": voices, "next_cursor": nxt}),
        )

    page.route("**/api/characters/remote_voices/context*", handle_remote_context)
    page.route("**/api/characters/remote_voices?*", handle_remote_list)
    page.route("**/api/characters/remote_voices", handle_remote_list)

    # 1. Open remote import dialog: initial 0 -> 3 rows plays .nk-swap-enter + smooth height transition.
    #    Capture transient enter animation inside the browser via MutationObserver before triggering the action
    #    so slow CI scheduling between Python RPC calls can never miss the transient class/animation window.
    page.evaluate(
        """() => {
            window.__swapInitSnap = null;
            const obs = new MutationObserver(() => {
                if (window.__swapInitSnap) return;
                const tb = document.querySelector('.remote-voice-table tbody');
                if (!tb || tb.querySelectorAll('tr').length !== 3 || !tb.classList.contains('nk-swap-enter')) return;
                window.__swapInitSnap = {
                    hasEnter: true,
                    anims: tb.getAnimations ? tb.getAnimations().map(a => a.animationName) : [],
                };
                obs.disconnect();
            });
            obs.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['class'] });
            window.RemoteVoiceManager.openImport();
        }"""
    )
    page.wait_for_function("() => Boolean(window.__swapInitSnap)", timeout=5000)
    init_enter = page.evaluate("() => window.__swapInitSnap")
    assert init_enter["hasEnter"] is True
    assert "nk-content-swap" in init_enter["anims"]
    if theme == "dark":
        assert "nk-ignite" in init_enter["anims"]

    # Wait for initial swap + height tween to settle cleanly.
    page.wait_for_function(
        "() => !document.querySelector('.remote-voice-table tbody').classList.contains('nk-swap-enter')"
        " && document.querySelector('.remote-voice-table-scroll').style.height === ''",
        timeout=3000,
    )

    # 2. Click Refresh (3 -> 6 rows): old rows enter .nk-swap-leaving + inert (no 0ms vanish),
    #    then new 6 rows swap in with .nk-swap-enter and smooth container height transition.
    refresh_t0 = page.evaluate(
        """() => {
            const refreshBtn = document.querySelector('.remote-voice-toolbar button');
            const tb = document.querySelector('.remote-voice-table tbody');
            const sc = document.querySelector('.remote-voice-table-scroll');
            window.__swapRefreshSnap = null;
            const obs = new MutationObserver(() => {
                if (window.__swapRefreshSnap) return;
                if (tb.querySelectorAll('tr').length !== 6 || !tb.classList.contains('nk-swap-enter')) return;
                window.__swapRefreshSnap = {
                    leaving: tb.classList.contains('nk-swap-leaving'),
                    enter: true,
                    inert: Boolean(tb.inert),
                    anims: tb.getAnimations ? tb.getAnimations().map(a => a.animationName) : [],
                    heightAnimating: sc.style.height !== '',
                };
                obs.disconnect();
            });
            obs.observe(tb, { childList: true, attributes: true, attributeFilter: ['class'] });
            refreshBtn.click();
            return {
                leaving: tb.classList.contains('nk-swap-leaving'),
                inert: Boolean(tb.inert),
                oldRowsPreserved: tb.children.length,
            };
        }"""
    )
    assert refresh_t0 == {"leaving": True, "inert": True, "oldRowsPreserved": 3}

    page.wait_for_function("() => Boolean(window.__swapRefreshSnap)", timeout=3000)
    refresh_enter = page.evaluate("() => window.__swapRefreshSnap")
    assert refresh_enter["leaving"] is False
    assert refresh_enter["enter"] is True
    assert refresh_enter["inert"] is False
    assert "nk-content-swap" in refresh_enter["anims"]
    assert refresh_enter["heightAnimating"] is True

    page.wait_for_function(
        "() => !document.querySelector('.remote-voice-table tbody').classList.contains('nk-swap-enter')"
        " && document.querySelector('.remote-voice-table-scroll').style.height === ''",
        timeout=3000,
    )

    # 3. Click Load More (6 -> 8 rows): existing rows stay still while ONLY newly appended rows animate in.
    page.evaluate(
        """() => {
            const tb = document.querySelector('.remote-voice-table tbody');
            window.__swapMoreSnap = null;
            const obs = new MutationObserver(() => {
                if (window.__swapMoreSnap) return;
                const rows = Array.from(tb.querySelectorAll('tr'));
                if (rows.length !== 8 || !rows[6].classList.contains('nk-swap-enter')) return;
                window.__swapMoreSnap = {
                    oldRowAnimating: rows[0].classList.contains('nk-swap-enter'),
                    newRowAnimating: rows[6].classList.contains('nk-swap-enter'),
                };
                obs.disconnect();
            });
            obs.observe(tb, { childList: true, subtree: true, attributes: true, attributeFilter: ['class'] });
        }"""
    )
    page.locator(".remote-voice-more").click()
    page.wait_for_function("() => Boolean(window.__swapMoreSnap)", timeout=3000)
    more_check = page.evaluate("() => window.__swapMoreSnap")
    assert more_check == {"oldRowAnimating": False, "newRowAnimating": True}
    page.wait_for_function(
        "() => !document.querySelectorAll('.remote-voice-table tbody tr')[6].classList.contains('nk-swap-enter')"
        " && document.querySelector('.remote-voice-table-scroll').style.height === ''",
        timeout=3000,
    )

    # 4. Switch Manual -> Back to List: nested body + scroller height tweens settle with zero clipping.
    page.locator(".remote-voice-link").first.click()
    page.locator(".remote-voice-manual").wait_for(state="visible", timeout=3000)
    page.locator(".remote-voice-link").first.click()
    page.wait_for_function(
        "() => document.querySelectorAll('.remote-voice-table tbody tr').length === 6"
        " && document.querySelector('.remote-voice-body').style.height === ''"
        " && document.querySelector('.remote-voice-table-scroll').style.height === ''",
        timeout=4000,
    )
    page.evaluate("() => window.RemoteVoiceManager.close()")

    # 5. Main voice_clone list Refresh button uses beginSwapLeave -> smoothSwap cleanly.
    voice_refresh_t0 = page.evaluate(
        """() => {
            const list = document.getElementById('voice-list-container');
            const btn = document.getElementById('refresh-voices-btn');
            const beforeCount = list.querySelectorAll('.voice-list-item, .voice-list-empty').length;
            btn.click();
            return {
                beforeCount,
                leaving: list.classList.contains('nk-swap-leaving'),
                inert: Boolean(list.inert),
            };
        }"""
    )
    assert voice_refresh_t0["beforeCount"] > 0
    assert voice_refresh_t0["leaving"] is True
    assert voice_refresh_t0["inert"] is True
    page.wait_for_function(
        "() => !document.getElementById('voice-list-container').classList.contains('nk-swap-leaving')"
        " && !document.getElementById('voice-list-container').inert"
        " && document.getElementById('voice-list-container').style.height === ''",
        timeout=3000,
    )

    # 6. Cloudsave manager Refresh keeps existing list visible during fetch, then runs
    #    beginSwapLeave -> smoothSwap cleanly once the new summary arrives.
    _mount_page(page, "cloudsave_manager", theme=theme, viewport=(1180, 820))
    page.wait_for_function(
        "() => document.getElementById('cloudsave-list').children.length > 0"
        " && !document.getElementById('cloudsave-list').classList.contains('nk-swap-enter')",
        timeout=4000,
    )
    page.evaluate(
        """() => {
            const list = document.getElementById('cloudsave-list');
            window.__cloudSwapObs = { sawLeave: false, sawEnter: false };
            const obs = new MutationObserver(() => {
                if (list.classList.contains('nk-swap-leaving') && list.inert) {
                    window.__cloudSwapObs.sawLeave = true;
                }
                if (list.classList.contains('nk-swap-enter')) {
                    window.__cloudSwapObs.sawEnter = true;
                }
            });
            obs.observe(list, { attributes: true, attributeFilter: ['class'] });
            document.getElementById('refresh-cloudsave-btn').click();
        }"""
    )
    page.wait_for_function(
        "() => window.__cloudSwapObs.sawLeave && window.__cloudSwapObs.sawEnter"
        " && !document.getElementById('cloudsave-list').classList.contains('nk-swap-leaving')"
        " && !document.getElementById('cloudsave-list').classList.contains('nk-swap-enter')"
        " && !document.getElementById('cloudsave-list').inert"
        " && document.getElementById('cloudsave-list').style.height === ''",
        timeout=4000,
    )


@pytest.mark.frontend
@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("lang", ["zh-CN", "es"])
def test_voice_preview_button_and_wave_stay_aligned_across_states(page: Page, theme: str, lang: str) -> None:
    _mount_page(
        page, "voice_clone", theme=theme, viewport=(1180, 820), lang=lang,
        api_key_api={"/api/config/steam_language": {"success": False}},
    )
    assert page.evaluate("window.i18next.language") == lang
    states = page.locator(".voice-actions > .voice-preview-btn").first.evaluate(
        """async btn => {
            const wave = btn.parentElement.querySelector('.voice-mini-wave');
            const more = btn.parentElement.querySelector('.voice-more');
            const snapshots = [];
            for (const state of ['idle', 'loading', 'playing', 'idle']) {
                setVoicePreviewButtonState(btn, state);
                await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
                snapshots.push({
                    label: btn.textContent.trim(),
                    width: btn.getBoundingClientRect().width,
                    wave: wave.getBoundingClientRect().width,
                    more: more.getBoundingClientRect().x,
                    stable: !btn.style.width && !btn.getAnimations().some(a =>
                        a.effect.getKeyframes().some(frame => 'width' in frame || 'inlineSize' in frame)),
                });
            }
            return snapshots;
        }"""
    )
    assert all(s["label"] and s["stable"] and s["width"] == 32 for s in states), states
    assert len({s["label"] for s in states}) == 3 and states[0] == states[-1]
    assert states[0]["wave"] > 0 and len({(s["wave"], s["more"]) for s in states}) == 1


@pytest.mark.frontend
@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("page_key", ["theater", "voice_identity", "voice_clone", "cloudsave_manager", "api_key"])
def test_standalone_window_controls_are_frameless_winbtn_style(
    page: Page,
    theme: str,
    page_key: str,
) -> None:
    """Top-right window controls on migrated standalone pages must match .nk-winbtn:
    no outer capsule background/border/shadow, circular 30x30 buttons floating directly on the titlebar."""
    _mount_page(page, page_key, theme=theme, viewport=(1180, 820))
    info = page.evaluate(
        """() => {
            const group = document.querySelector('.neko-window-controls');
            if (!group) return null;
            const gStyle = getComputedStyle(group);
            const buttons = Array.from(group.querySelectorAll('button')).filter(b => !b.hidden);
            return {
                bg: gStyle.backgroundColor,
                borderWidth: gStyle.borderTopWidth,
                shadow: gStyle.boxShadow,
                paddingTop: gStyle.paddingTop,
                buttonCount: buttons.length,
                buttons: buttons.map(b => {
                    const s = getComputedStyle(b);
                    return {
                        w: Math.round(b.getBoundingClientRect().width),
                        h: Math.round(b.getBoundingClientRect().height),
                        bg: s.backgroundColor,
                        radius: s.borderTopLeftRadius,
                    };
                }),
            };
        }"""
    )
    assert info is not None and info["buttonCount"] >= 1
    assert info["bg"] == "rgba(0, 0, 0, 0)"
    assert info["borderWidth"] == "0px"
    assert info["shadow"] == "none"
    assert info["paddingTop"] == "0px"
    for b in info["buttons"]:
        assert b["w"] == 30 and b["h"] == 30
        assert b["bg"] == "rgba(0, 0, 0, 0)"
        assert b["radius"] in ("50%", "15px", "999px")


@pytest.mark.frontend
def test_begin_swap_leave_stale_cancel_does_not_clear_newer_handle(page: Page) -> None:
    """Only the current beginSwapLeave handle may clear nk-swap-leaving/inert;
    cancelling a superseded handle must be a no-op and the latest handle must restore
    the pre-first-leave inert state."""
    _mount_page(page, "voice_clone", theme="light", viewport=(1180, 820))
    result = page.evaluate(
        """() => {
            const runCase = (initialInert) => {
                const el = document.createElement('div');
                el.inert = initialInert;
                document.body.appendChild(el);
                const h1 = window.NekoUI.beginSwapLeave(el);
                const h2 = window.NekoUI.beginSwapLeave(el);
                h1.cancel();
                const afterStaleCancel = {
                    leaving: el.classList.contains('nk-swap-leaving'),
                    inert: Boolean(el.inert),
                };
                h2.cancel();
                const afterCurrentCancel = {
                    leaving: el.classList.contains('nk-swap-leaving'),
                    inert: Boolean(el.inert),
                };
                // Also verify NekoUI.clearSwapLeave clears an active leave cleanly.
                window.NekoUI.beginSwapLeave(el);
                window.NekoUI.clearSwapLeave(el);
                const afterClearHelper = {
                    leaving: el.classList.contains('nk-swap-leaving'),
                    inert: Boolean(el.inert),
                };
                el.remove();
                return { afterStaleCancel, afterCurrentCancel, afterClearHelper };
            };
            return { fromFalse: runCase(false), fromTrue: runCase(true) };
        }"""
    )
    assert result["fromFalse"]["afterStaleCancel"] == {"leaving": True, "inert": True}
    assert result["fromFalse"]["afterCurrentCancel"] == {"leaving": False, "inert": False}
    assert result["fromFalse"]["afterClearHelper"] == {"leaving": False, "inert": False}
    assert result["fromTrue"]["afterStaleCancel"] == {"leaving": True, "inert": True}
    assert result["fromTrue"]["afterCurrentCancel"] == {"leaving": False, "inert": True}
    assert result["fromTrue"]["afterClearHelper"] == {"leaving": False, "inert": True}


@pytest.mark.frontend
def test_cloudsave_non_animated_refresh_clears_pending_user_refresh_leave(page: Page) -> None:
    """Verify cloudsave refresh concurrency guarantees:
    1) Slow manual refresh keeps existing list visible & interactive while waiting for summary.
    2) When a silent refresh supersedes a manual refresh that already entered beginSwapLeave,
       #cloudsave-list immediately releases nk-swap-leaving + inert and renders latest data.
    3) When a superseding silent refresh FAILS (500), the manual refresh is not silently dropped:
       a visible retry loads fresh data and stale responses / stale failures never overwrite or alert."""
    _mount_page(page, "cloudsave_manager", theme="light", viewport=(1180, 820))
    page.wait_for_function(
        "() => document.getElementById('cloudsave-list').children.length > 0"
        " && !document.getElementById('cloudsave-list').classList.contains('nk-swap-enter')",
        timeout=4000,
    )

    manual_summary = json.loads(json.dumps(CLOUDSAVE_SUMMARY))
    manual_summary["items"][0]["character_name"] = "小葵·手动更新"
    updated_summary = json.loads(json.dumps(CLOUDSAVE_SUMMARY))
    updated_summary["items"][0]["character_name"] = "小葵·已同步"
    retried_summary = json.loads(json.dumps(CLOUDSAVE_SUMMARY))
    retried_summary["items"][0]["character_name"] = "小葵·重试后最新"
    double_silent_summary = json.loads(json.dumps(CLOUDSAVE_SUMMARY))
    double_silent_summary["items"][0]["character_name"] = "小葵·双静默失败后重试"

    page.evaluate(
        """([manualSummary, updatedSummary, retriedSummary, doubleSilentSummary]) => {
            const origFetch = window.fetch.bind(window);
            const origShowAlert = window.showAlert;
            const origBeginSwapLeave = window.NekoUI.beginSwapLeave;
            const defer = () => {
                let resolve;
                const promise = new Promise((r) => { resolve = r; });
                return { promise, resolve };
            };
            const firstLeaveGate = defer();
            let holdFirstLeave = true;
            window.__race = {
                detailGates: [],
                summaryGates: [],
                summaryListStates: [],
                alertMessages: [],
                summaryErrorAlerts: [],
                firstLeaveCancelled: false,
                firstLeaveDoneReleased: false,
                releaseFirstLeave: () => {
                    window.__race.firstLeaveDoneReleased = true;
                    firstLeaveGate.resolve();
                },
                manualSummary,
                updatedSummary,
                retriedSummary,
                doubleSilentSummary,
            };
            window.NekoUI.beginSwapLeave = (target) => {
                const real = origBeginSwapLeave(target);
                if (!real || !holdFirstLeave) return real;
                holdFirstLeave = false;
                return {
                    done: firstLeaveGate.promise,
                    cancel: () => {
                        window.__race.firstLeaveCancelled = true;
                        real.cancel();
                    },
                };
            };
            window.showAlert = async (...args) => {
                const msg = String(args[0] || '');
                window.__race.alertMessages.push(msg);
                if (
                    msg.includes('stale_boom')
                    || msg.includes('silent_boom')
                    || msg.includes('silent_b_boom')
                    || msg.includes('silent_c_boom')
                    || msg.includes('stale_a_boom')
                    || msg.includes('加载云存档')
                    || msg.includes('Failed to load the cloud save summary')
                ) {
                    window.__race.summaryErrorAlerts.push(msg);
                }
                return origShowAlert.apply(window, args);
            };
            window.fetch = async (url, opts) => {
                const s = String(url);
                if (s.includes('/api/cloudsave/character/') && (!opts || !opts.method || opts.method === 'GET')) {
                    const g = defer();
                    window.__race.detailGates.push(g);
                    return g.promise;
                }
                if (s.includes('/api/cloudsave/summary')) {
                    const list = document.getElementById('cloudsave-list');
                    window.__race.summaryListStates.push({
                        leaving: Boolean(list && list.classList.contains('nk-swap-leaving')),
                        inert: Boolean(list && list.inert),
                    });
                    const g = defer();
                    window.__race.summaryGates.push(g);
                    return g.promise;
                }
                return origFetch(url, opts);
            };
        }""",
        [manual_summary, updated_summary, retried_summary, double_silent_summary],
    )

    # Case A: Hold the first beginSwapLeave().done suspended until AFTER silent refresh #2 starts
    # and records summaryListStates[1], proving silent supersede itself clears nk-swap-leaving + inert
    # rather than relying on manual leave completing first. Then release the gated leave and verify
    # manual summary #1 commits immediately while silent #2 is still pending.
    during_fetch = page.evaluate(
        """() => {
            const actionBtn = document.querySelector('#cloudsave-list .nk-btn--tonal, #cloudsave-list .nk-btn--secondary');
            actionBtn.click();
            document.getElementById('refresh-cloudsave-btn').click();
            const list = document.getElementById('cloudsave-list');
            return {
                detailCount: window.__race.detailGates.length,
                summaryCount: window.__race.summaryGates.length,
                leaving: list.classList.contains('nk-swap-leaving'),
                inert: Boolean(list.inert),
            };
        }"""
    )
    assert during_fetch == {"detailCount": 1, "summaryCount": 1, "leaving": False, "inert": False}

    observed_leaving = page.evaluate(
        """() => new Promise((resolve, reject) => {
            const list = document.getElementById('cloudsave-list');
            let triggered = false;
            let timeoutId = null;
            const onMutate = () => {
                if (triggered) return;
                if (!list.classList.contains('nk-swap-leaving') || list.inert !== true) return;
                triggered = true;
                if (timeoutId !== null) clearTimeout(timeoutId);
                obs.disconnect();
                const snap = {
                    leaving: list.classList.contains('nk-swap-leaving'),
                    inert: Boolean(list.inert),
                    summaryCountBeforeDetailResolve: window.__race.summaryGates.length,
                };
                window.__race.detailGates[0].resolve(new Response(JSON.stringify({
                    provider_available: false,
                    item: { character_name: '小葵', available_actions: ['upload'] },
                }), { status: 200, headers: { 'Content-Type': 'application/json' } }));
                resolve(snap);
            };
            const obs = new MutationObserver(onMutate);
            obs.observe(list, { attributes: true, attributeFilter: ['class', 'inert'] });
            timeoutId = setTimeout(() => {
                if (triggered) return;
                triggered = true;
                obs.disconnect();
                reject(new Error('cloudsave-list did not enter nk-swap-leaving + inert within 3000ms'));
            }, 3000);
            window.__race.summaryGates[0].resolve(new Response(JSON.stringify(window.__race.manualSummary), {
                status: 200, headers: { 'Content-Type': 'application/json' },
            }));
        })"""
    )
    assert observed_leaving == {"leaving": True, "inert": True, "summaryCountBeforeDetailResolve": 1}
    page.wait_for_function("() => window.__race.summaryGates.length === 2", timeout=3000)

    # Silent #2 has started while firstLeaveGate is STILL suspended; verify silent supersede cancelled
    # the active leave and recorded leaving=false, inert=false before we release firstLeaveGate.
    silent_creation_state = page.evaluate(
        """() => ({
            atSilentFetchCreate: window.__race.summaryListStates[1],
            firstLeaveCancelled: window.__race.firstLeaveCancelled,
            firstLeaveDoneReleased: window.__race.firstLeaveDoneReleased,
            leaving: document.getElementById('cloudsave-list').classList.contains('nk-swap-leaving'),
            inert: Boolean(document.getElementById('cloudsave-list').inert),
        })"""
    )
    assert silent_creation_state == {
        "atSilentFetchCreate": {"leaving": False, "inert": False},
        "firstLeaveCancelled": True,
        "firstLeaveDoneReleased": False,
        "leaving": False,
        "inert": False,
    }

    # Now release the gated leave promise -> manual #1 resumes and immediately commits its fresher
    # summary instead of leaving old data on screen while silent #2 is still pending.
    page.evaluate("() => window.__race.releaseFirstLeave()")
    page.wait_for_function(
        "() => document.getElementById('cloudsave-list').textContent.includes('小葵·手动更新')"
        " && !document.getElementById('cloudsave-list').classList.contains('nk-swap-leaving')"
        " && !document.getElementById('cloudsave-list').inert",
        timeout=3000,
    )

    page.evaluate(
        """() => {
            window.__race.summaryGates[1].resolve(new Response(JSON.stringify(window.__race.updatedSummary), {
                status: 200, headers: { 'Content-Type': 'application/json' },
            }));
        }"""
    )
    page.wait_for_function(
        "() => document.getElementById('cloudsave-list').textContent.includes('小葵·已同步')"
        " && parseFloat(getComputedStyle(document.getElementById('cloudsave-list')).opacity) >= 0.99",
        timeout=4000,
    )
    page.evaluate(
        """() => {
            const okBtn = document.querySelector('.modal-overlay .modal-btn-primary, #cloudsave-modal-confirm-btn, dialog[open] button');
            if (okBtn) okBtn.click();
        }"""
    )
    page.wait_for_function("() => !document.querySelector('.modal-overlay')", timeout=3000)

    # Case B: Superseding silent refresh FAILS (500) while manual refresh was pending ->
    # triggers a retry summary fetch (#5), stale manual failure never pops a summary error alert
    # (separately verified from the expected provider-unavailable alert), and final list renders cleanly.
    page.evaluate(
        """() => {
            window.__race.alertMessages.length = 0;
            window.__race.summaryErrorAlerts.length = 0;
            const actionBtn = document.querySelector('#cloudsave-list .nk-btn--tonal, #cloudsave-list .nk-btn--secondary');
            actionBtn.click();
            document.getElementById('refresh-cloudsave-btn').click();
        }"""
    )
    page.wait_for_function(
        "() => window.__race.detailGates.length === 2 && window.__race.summaryGates.length === 3",
        timeout=3000,
    )
    page.evaluate(
        """() => {
            window.__race.detailGates[1].resolve(new Response(JSON.stringify({
                provider_available: false,
                item: { character_name: '小葵·已同步', available_actions: ['upload'] },
            }), { status: 200, headers: { 'Content-Type': 'application/json' } }));
        }"""
    )
    page.wait_for_function("() => window.__race.summaryGates.length === 4", timeout=3000)
    # Fail silent #4 (index 3) and fail stale manual #3 (index 2) -> silent failure must schedule retry #5 (index 4),
    # and stale #3 failure must NOT pop a summary load error alert.
    page.evaluate(
        """() => {
            window.__race.summaryGates[3].resolve(new Response(JSON.stringify({ error: 'silent_boom' }), {
                status: 500, headers: { 'Content-Type': 'application/json' },
            }));
            window.__race.summaryGates[2].resolve(new Response(JSON.stringify({ error: 'stale_boom' }), {
                status: 500, headers: { 'Content-Type': 'application/json' },
            }));
        }"""
    )
    page.wait_for_function("() => window.__race.summaryGates.length === 5", timeout=3000)
    page.evaluate(
        """() => {
            window.__race.summaryGates[4].resolve(new Response(JSON.stringify(window.__race.retriedSummary), {
                status: 200, headers: { 'Content-Type': 'application/json' },
            }));
        }"""
    )
    page.wait_for_function(
        "() => document.getElementById('cloudsave-list').textContent.includes('小葵·重试后最新')"
        " && !document.getElementById('cloudsave-list').classList.contains('nk-swap-leaving')"
        " && !document.getElementById('cloudsave-list').classList.contains('nk-swap-enter')"
        " && !document.getElementById('cloudsave-list').inert"
        " && parseFloat(getComputedStyle(document.getElementById('cloudsave-list')).opacity) >= 0.99"
        " && window.__race.alertMessages.length >= 1",
        timeout=4000,
    )
    case_b_alerts = page.evaluate(
        "() => ({ all: window.__race.alertMessages.slice(), summaryErrors: window.__race.summaryErrorAlerts.slice() })"
    )
    assert case_b_alerts["summaryErrors"] == []
    assert len(case_b_alerts["all"]) == 1

    # Dismiss Case B modal before Case C.
    page.evaluate(
        """() => {
            const okBtn = document.querySelector('.modal-overlay .modal-btn-primary, #cloudsave-modal-confirm-btn, dialog[open] button');
            if (okBtn) okBtn.click();
        }"""
    )
    page.wait_for_function("() => !document.querySelector('.modal-overlay')", timeout=3000)

    # Case C: Visible refresh A -> silent B fails -> ANOTHER silent C starts before B's retry microtask
    # runs (skipping B's retry) and C + A also fail -> pendingVisibleRefreshGeneration must remain armed
    # so C's failure still triggers visible retry D and delivers fresh data.
    page.evaluate(
        """() => {
            window.__race.alertMessages.length = 0;
            window.__race.summaryErrorAlerts.length = 0;
            const rows = Array.from(document.querySelectorAll('#cloudsave-list .cloudsave-item'));
            const btn1 = rows[0].querySelector('.nk-btn--tonal, .nk-btn--secondary');
            const btn2 = rows[1].querySelector('.nk-btn--tonal, .nk-btn--secondary');
            btn1.click();
            btn2.click();
            document.getElementById('refresh-cloudsave-btn').click();
        }"""
    )
    page.wait_for_function(
        "() => window.__race.detailGates.length === 4 && window.__race.summaryGates.length === 6",
        timeout=3000,
    )
    page.evaluate(
        """() => {
            window.__race.detailGates[2].resolve(new Response(JSON.stringify({
                provider_available: false,
                item: { character_name: '小葵·重试后最新', available_actions: ['upload'] },
            }), { status: 200, headers: { 'Content-Type': 'application/json' } }));
        }"""
    )
    page.wait_for_function("() => window.__race.summaryGates.length === 7", timeout=3000)
    # Park detailGates[3] at response.json(), then resolve summaryGates[6] (silent B, 500) so its
    # json() immediately releases detailGates[3]'s json() in the same microtask wave, starting silent C
    # BEFORE B's scheduled retry microtask executes.
    page.evaluate(
        """() => {
            let releaseDetail3Json;
            const detail3JsonPromise = new Promise((r) => { releaseDetail3Json = r; });
            window.__race.detailGates[3].resolve({
                ok: true,
                status: 200,
                json: () => detail3JsonPromise,
            });
            window.__race.summaryGates[6].resolve({
                ok: false,
                status: 500,
                json: () => {
                    releaseDetail3Json({
                        provider_available: false,
                        item: { character_name: '星野', available_actions: ['upload'] },
                    });
                    return Promise.resolve({ error: 'silent_b_boom' });
                },
            });
        }"""
    )
    page.wait_for_function("() => window.__race.summaryGates.length === 8", timeout=3000)
    # Verify B's retry microtask was skipped because silent C superseded it (still 8, not 9).
    after_c_started = page.evaluate(
        "() => new Promise((r) => setTimeout(() => r(window.__race.summaryGates.length), 30))"
    )
    assert after_c_started == 8

    # Now fail silent C (index 7) and visible A (index 5) -> visible retry D (index 8) must still fire.
    page.evaluate(
        """() => {
            window.__race.summaryGates[7].resolve(new Response(JSON.stringify({ error: 'silent_c_boom' }), {
                status: 500, headers: { 'Content-Type': 'application/json' },
            }));
            window.__race.summaryGates[5].resolve(new Response(JSON.stringify({ error: 'stale_a_boom' }), {
                status: 500, headers: { 'Content-Type': 'application/json' },
            }));
        }"""
    )
    page.wait_for_function("() => window.__race.summaryGates.length === 9", timeout=3000)
    page.evaluate(
        """() => {
            window.__race.summaryGates[8].resolve(new Response(JSON.stringify(window.__race.doubleSilentSummary), {
                status: 200, headers: { 'Content-Type': 'application/json' },
            }));
        }"""
    )
    page.wait_for_function(
        "() => document.getElementById('cloudsave-list').textContent.includes('小葵·双静默失败后重试')"
        " && !document.getElementById('cloudsave-list').classList.contains('nk-swap-leaving')"
        " && !document.getElementById('cloudsave-list').classList.contains('nk-swap-enter')"
        " && !document.getElementById('cloudsave-list').inert"
        " && parseFloat(getComputedStyle(document.getElementById('cloudsave-list')).opacity) >= 0.99",
        timeout=4000,
    )
    assert page.evaluate("() => window.__race.summaryErrorAlerts.slice()") == []


@pytest.mark.frontend
def test_cloudsave_name_conflict_note_shown_for_diverged_and_hidden_for_matched(
    page: Page,
) -> None:
    """Two devices can each create a custom character or distinct cards inside the same Workshop
    item with the same name (merged into a single diverged row). Keep the rename-before-sync note
    visible for diverged rows and hide it once synced (matched) with consistent origin."""
    _mount_page(page, "cloudsave_manager", theme="light", viewport=(1180, 820))
    page.wait_for_function("() => document.getElementById('cloudsave-list').children.length > 0", timeout=4000)

    def fetch_summary_and_check(items: list[dict], expected_name: str) -> bool:
        summary = json.loads(json.dumps(CLOUDSAVE_SUMMARY))
        summary["items"] = items
        page.unroute("**/api/cloudsave/summary")
        page.route(
            "**/api/cloudsave/summary",
            lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps(summary)),
        )
        page.evaluate("() => document.getElementById('refresh-cloudsave-btn').click()")
        page.wait_for_function(
            """(expectedName) => {
                const list = document.getElementById('cloudsave-list');
                return list.textContent.includes(expectedName)
                    && !list.classList.contains('nk-swap-leaving')
                    && !list.classList.contains('nk-swap-enter');
            }""",
            arg=expected_name,
            timeout=4000,
        )
        return page.evaluate("() => !document.getElementById('cloudsave-name-note').hidden")

    custom_diverged = [
        {
            "character_name": "小葵·自定义重名",
            "relation_state": "diverged",
            "local_exists": True,
            "cloud_exists": True,
            "local_origin_source": "local_import",
            "cloud_origin_source": "local_import",
            "available_actions": ["upload", "download"],
            "warnings": [],
        }
    ]
    assert fetch_summary_and_check(custom_diverged, "小葵·自定义重名") is True

    same_workshop_diverged = [
        {
            "character_name": "小葵·同工坊分歧",
            "relation_state": "diverged",
            "local_exists": True,
            "cloud_exists": True,
            "local_origin_source": "steam_workshop",
            "local_origin_source_id": "ws-1001",
            "cloud_origin_source": "steam_workshop",
            "cloud_origin_source_id": "ws-1001",
            "available_actions": ["upload", "download"],
            "warnings": [],
        }
    ]
    assert fetch_summary_and_check(same_workshop_diverged, "小葵·同工坊分歧") is True

    same_workshop_matched = [
        {
            "character_name": "小葵·同源已同步",
            "relation_state": "matched",
            "local_exists": True,
            "cloud_exists": True,
            "local_origin_source": "steam_workshop",
            "local_origin_source_id": "ws-1001",
            "cloud_origin_source": "steam_workshop",
            "cloud_origin_source_id": "ws-1001",
            "available_actions": [],
            "warnings": [],
        }
    ]
    assert fetch_summary_and_check(same_workshop_matched, "小葵·同源已同步") is False


@pytest.mark.frontend
def test_voice_identity_runtime_off_does_not_guide_trial_setup(page: Page) -> None:
    """When voiceprint runtime_mode is off and no profile exists, ready resources must not highlight
    prepare/trial guidance while keeping standalone resource diagnostics available."""
    _mount_page(
        page,
        "voice_identity",
        theme="light",
        viewport=(1180, 820),
        ready_selector="#voice-identity-start",
        voice_status={
            **VOICE_IDENTITY_STATUS,
            "has_profile": False,
            "requested_enabled": False,
            "effective_enabled": False,
            "runtime_mode": "off",
            "effective_reason": "disabled",
        },
        voice_resources={
            "can_enroll": True,
            "wake_enabled": False,
            "resources": {
                "campp": {"required": True, "state": "ready"},
                "silero": {"required": True, "state": "ready"},
                "noise_reduction": {"required": False, "state": "ready"},
            },
        },
    )
    page.wait_for_function(
        "() => document.getElementById('voice-identity-resource-summary').classList.contains('is-ready')",
        timeout=4000,
    )
    state = page.evaluate(
        """() => {
            const card = document.getElementById('voice-identity-resource-card');
            const prepare = document.getElementById('voice-identity-prepare');
            const start = document.getElementById('voice-identity-start');
            return {
                nextAction: card.getAttribute('data-next-action'),
                preparePrimary: prepare.classList.contains('nk-btn--primary'),
                prepareNudge: prepare.classList.contains('nk-nudge'),
                prepareDisabled: prepare.disabled,
                startDisabled: start.disabled,
            };
        }"""
    )
    assert state == {
        "nextAction": "none",
        "preparePrimary": False,
        "prepareNudge": False,
        "prepareDisabled": False,
        "startDisabled": True,
    }

    # Run standalone resource diagnostics ("prepare") while runtime_mode is off:
    # completion notice and summary must report resource readiness only, never trial-recording prompts.
    page.route(
        "**/api/voice-identity/resources/operations",
        lambda r: r.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"operation_id": "op-diag-off-1"}),
        ),
    )
    page.route(
        "**/api/voice-identity/resources/operations/op-diag-off-1/start",
        lambda r: r.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"ok": True}),
        ),
    )
    page.route(
        "**/api/voice-identity/resources/operations/op-diag-off-1",
        lambda r: r.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"state": "succeeded", "progress": 1}),
        ),
    )
    page.evaluate(
        """() => {
            window.__diagMessages = [];
            const msgEl = document.getElementById('voice-identity-resource-message');
            const obs = new MutationObserver(() => {
                window.__diagMessages.push(msgEl.textContent.trim());
            });
            obs.observe(msgEl, { childList: true, characterData: true, subtree: true });
        }"""
    )
    page.locator("#voice-identity-resource-details > summary").click()
    page.locator("#voice-identity-prepare").click()
    page.wait_for_function(
        "() => Boolean(document.getElementById('voice-identity-resource-complete')?.open)",
        timeout=4000,
    )
    after_diag = page.evaluate(
        """() => {
            const summary = document.getElementById('voice-identity-resource-summary');
            const help = document.getElementById('voice-identity-resource-complete-help');
            const card = document.getElementById('voice-identity-resource-card');
            const inputSetup = document.getElementById('voice-identity-input-setup');
            return {
                helpKey: help.getAttribute('data-i18n'),
                helpText: help.textContent.trim(),
                summaryReady: summary.classList.contains('is-ready'),
                summaryNext: summary.classList.contains('is-next'),
                summaryText: summary.textContent.trim(),
                nextAction: card.getAttribute('data-next-action'),
                inputSetupHidden: Boolean(inputSetup && inputSetup.hidden),
                activeElementId: document.activeElement ? document.activeElement.id : '',
                diagMessages: window.__diagMessages.slice(),
            };
        }"""
    )
    assert after_diag["helpKey"] == "voiceIdentity.resourcesReady"
    assert after_diag["summaryReady"] is True
    assert after_diag["summaryNext"] is False
    assert after_diag["nextAction"] == "none"
    assert after_diag["inputSetupHidden"] is True
    assert after_diag["activeElementId"] != "voice-input-title"
    assert "试录" not in after_diag["helpText"] and "input test" not in after_diag["helpText"].lower()
    assert "试录" not in after_diag["summaryText"] and "input test" not in after_diag["summaryText"].lower()
    assert all(
        "测试麦克风" not in msg and "test your microphone" not in msg.lower()
        for msg in after_diag["diagMessages"]
    )


@pytest.mark.frontend
def test_remote_voice_load_more_preserves_selection_and_search_clears_pending_leave(page: Page) -> None:
    """1) Selecting a page-1 voice and clicking Load More must preserve both the radio checked state
       and state.selection so Import Selected remains enabled and submits that voice.
    2) Typing in Search while a Refresh beginSwapLeave is in flight must clear nk-swap-leaving/inert
       on tbody so the filtered results render visible and interactive."""
    _mount_page(page, "voice_clone", theme="light", viewport=(1180, 820))
    imported_payloads: list[dict] = []

    def handle_remote_context(route) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(
                {
                    "success": True,
                    "provider": "cosyvoice",
                    "context_token": "tok_sel",
                    "configured": True,
                    "capabilities": {"list": True, "overwrite": False, "manual_import": True},
                    "required_fields": [],
                }
            ),
        )

    def handle_remote_list(route) -> None:
        url = route.request.url
        if "query=Needle" in url:
            voices = [{"voice_id": "rv_needle", "name": "Needle Match", "status": "ready"}]
            nxt = None
        elif "cursor=p2" in url:
            voices = [{"voice_id": "rv_p2_0", "name": "Page 2 Voice", "status": "ready"}]
            nxt = None
        else:
            voices = [
                {"voice_id": "rv_p1_0", "name": "Page 1 First", "status": "ready"},
                {"voice_id": "rv_p1_1", "name": "Page 1 Second", "status": "ready"},
            ]
            nxt = "p2"
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"success": True, "voices": voices, "next_cursor": nxt}),
        )

    def handle_remote_import(route) -> None:
        imported_payloads.append(json.loads(route.request.post_data or "{}"))
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"success": True, "verification": "verified"}),
        )

    page.route("**/api/characters/remote_voices/context*", handle_remote_context)
    page.route("**/api/characters/remote_voices?*", handle_remote_list)
    page.route("**/api/characters/remote_voices", handle_remote_list)
    page.route("**/api/characters/voices/import", handle_remote_import)

    # Part 1: Select row 0 on page 1, click Load More -> selection & submit button stay synced.
    page.evaluate("() => window.RemoteVoiceManager.openImport()")
    page.wait_for_function(
        "() => document.querySelectorAll('.remote-voice-table tbody tr').length === 2"
        " && document.querySelector('.remote-voice-dialog').getAttribute('aria-busy') === 'false'",
        timeout=4000,
    )
    page.locator(".remote-voice-table tbody input[type='radio']").first.check()
    submit_btn = page.locator(".remote-voice-footer .nk-btn--primary")
    assert submit_btn.is_disabled() is False

    page.locator(".remote-voice-more").click()
    page.wait_for_function(
        "() => document.querySelectorAll('.remote-voice-table tbody tr').length === 3"
        " && document.querySelector('.remote-voice-dialog').getAttribute('aria-busy') === 'false'",
        timeout=4000,
    )
    after_more = page.evaluate(
        """() => {
            const radios = Array.from(document.querySelectorAll('.remote-voice-table tbody input[type="radio"]'));
            const submit = document.querySelector('.remote-voice-footer .nk-btn--primary');
            return {
                firstChecked: radios[0].checked,
                checkedCount: radios.filter(r => r.checked).length,
                submitDisabled: Boolean(submit.disabled),
            };
        }"""
    )
    assert after_more == {"firstChecked": True, "checkedCount": 1, "submitDisabled": False}

    submit_btn.click()
    page.wait_for_function(
        "() => document.querySelector('.remote-voice-footer .nk-btn--primary').hidden === true",
        timeout=4000,
    )
    assert len(imported_payloads) == 1
    assert imported_payloads[0]["remote_voice_id"] == "rv_p1_0"
    page.evaluate("() => window.RemoteVoiceManager.close()")

    # Part 2: Hold a Refresh request while tbody is nk-swap-leaving + inert, then interrupt via Search.
    page.evaluate(
        """() => {
            const origFetch = window.fetch.bind(window);
            window.__holdNextRefresh = false;
            window.fetch = (url, opts) => {
                const s = String(url);
                if (window.__holdNextRefresh && s.includes('/api/characters/remote_voices') && !s.includes('query=')) {
                    window.__holdNextRefresh = false;
                    return new Promise((_resolve, reject) => {
                        if (opts && opts.signal) {
                            opts.signal.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')));
                        }
                    });
                }
                return origFetch(url, opts);
            };
        }"""
    )
    page.evaluate("() => window.RemoteVoiceManager.openImport()")
    page.wait_for_function(
        "() => document.querySelectorAll('.remote-voice-table tbody tr').length === 2"
        " && document.querySelector('.remote-voice-dialog').getAttribute('aria-busy') === 'false'",
        timeout=4000,
    )
    t_refresh = page.evaluate(
        """() => {
            window.__holdNextRefresh = true;
            document.querySelector('.remote-voice-toolbar button').click();
            const tb = document.querySelector('.remote-voice-table tbody');
            return { leaving: tb.classList.contains('nk-swap-leaving'), inert: Boolean(tb.inert) };
        }"""
    )
    assert t_refresh == {"leaving": True, "inert": True}

    page.locator(".remote-voice-toolbar input[type='search']").fill("Needle")
    t_after_search_input = page.evaluate(
        """() => {
            const tb = document.querySelector('.remote-voice-table tbody');
            return { leaving: tb.classList.contains('nk-swap-leaving'), inert: Boolean(tb.inert) };
        }"""
    )
    assert t_after_search_input == {"leaving": False, "inert": False}

    page.wait_for_function(
        "() => document.querySelectorAll('.remote-voice-table tbody tr').length === 1"
        " && document.querySelector('.remote-voice-table tbody').textContent.includes('Needle Match')"
        " && document.querySelector('.remote-voice-dialog').getAttribute('aria-busy') === 'false'"
        " && !document.querySelector('.remote-voice-table tbody').classList.contains('nk-swap-enter')",
        timeout=4000,
    )
    after_search = page.evaluate(
        """() => {
            const tb = document.querySelector('.remote-voice-table tbody');
            return {
                leaving: tb.classList.contains('nk-swap-leaving'),
                inert: Boolean(tb.inert),
                opacity: parseFloat(getComputedStyle(tb).opacity),
            };
        }"""
    )
    assert after_search["leaving"] is False
    assert after_search["inert"] is False
    assert after_search["opacity"] >= 0.99
    page.evaluate("() => window.RemoteVoiceManager.close()")


@pytest.mark.frontend
def test_standalone_dialog_pacing_non_standalone_isolation_and_global_ui_contracts(page: Page) -> None:
    """Verify non-standalone pages are unaffected by standalone confirm flash/wait or :root interpolate-size,
    standalone alerts close immediately while confirms cap waitFlash at --nk-t-base (Starlight faster than
    Clear Window), Starlight danger:active contrast stays >= 4.5, --nk-t-nudge is 8s/4s, status dots stay
    still, and playLeave/smoothInlineSize handle cancellation and missing-finish cleanup safely."""
    # 1. Non-standalone page (no body.nk-standalone-page, simulating index.html / chat.html) in dark mode.
    def serve_non_standalone(route) -> None:
        path = urlparse(route.request.url).path
        if path == "/non_standalone_probe":
            body = (
                "<!doctype html><html data-theme='dark'><head><meta charset='utf-8'>"
                "<link rel='stylesheet' href='/static/css/neko-ui.css'>"
                "<script src='/static/neko-ui.js'></script>"
                "<script src='/static/common_dialogs.js'></script>"
                "</head><body><main>Non-standalone host</main></body></html>"
            )
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=body)
            return
        if path.startswith("/static/"):
            asset = ROOT / path.lstrip("/")
            if asset.is_file():
                mime = mimetypes.guess_type(asset.name)[0] or "application/octet-stream"
                route.fulfill(status=200, content_type=f"{mime}; charset=utf-8", body=asset.read_bytes())
                return
        route.fulfill(status=404, body=b"")

    page.route("**/*", serve_non_standalone)
    page.goto("http://neko.test/non_standalone_probe", wait_until="domcontentloaded")
    page.wait_for_function("() => Boolean(window.showConfirm && window.NekoUI)", timeout=5000)
    non_standalone = page.evaluate(
        """() => {
            window.showConfirm('Non-standalone confirm test');
            const overlay = document.querySelector('.modal-overlay');
            const btn = overlay.querySelector('.modal-btn-primary');
            btn.click();
            const rootCs = getComputedStyle(document.documentElement);
            return {
                flashed: btn.classList.contains('is-just-lit'),
                closingImmediately: overlay.style.animation.includes('fadeOut'),
                rootInterpolateSize: rootCs.getPropertyValue('interpolate-size') || rootCs.interpolateSize || '',
            };
        }"""
    )
    assert non_standalone["flashed"] is False
    assert non_standalone["closingImmediately"] is True
    assert non_standalone["rootInterpolateSize"] != "allow-keywords"
    page.unroute("**/*", serve_non_standalone)

    # 2. Standalone page: single-button showAlert never waits; multi-button showConfirm caps waitFlash
    #    at --nk-t-base (Clear Window 360ms > Starlight 150ms), followed by the ~200ms leave fadeOut.
    confirm_timings: dict[str, dict[str, float]] = {}
    for theme in ("light", "dark"):
        _mount_page(page, "cloudsave_manager", theme=theme, viewport=(1180, 820))
        alert_immediate = page.evaluate(
            """() => {
                window.showAlert('Single button alert check');
                const overlay = document.querySelector('.modal-overlay');
                const btn = overlay.querySelector('.modal-btn-primary');
                btn.click();
                return overlay.style.animation.includes('fadeOut');
            }"""
        )
        assert alert_immediate is True, f"Single-button alert waited unexpectedly in {theme} mode"
        page.wait_for_function("() => !document.querySelector('.modal-overlay')", timeout=3000)

        confirm_result = page.evaluate(
            """(activeTheme) => new Promise((resolve, reject) => {
                window.showConfirm('Multi button confirm check');
                const overlay = document.querySelector('.modal-overlay');
                const btn = overlay.querySelector('.modal-btn-primary');
                let fadeOutAt = null;
                let rafId = 0;
                let settled = false;
                const styleObserver = new MutationObserver(() => {
                    if (fadeOutAt === null && overlay.style.animation.includes('fadeOut')) {
                        fadeOutAt = performance.now();
                    }
                });
                styleObserver.observe(overlay, { attributes: true, attributeFilter: ['style'] });

                const cleanup = () => {
                    clearTimeout(deadlineTimer);
                    cancelAnimationFrame(rafId);
                    styleObserver.disconnect();
                };
                const deadlineTimer = setTimeout(() => {
                    if (settled) return;
                    settled = true;
                    cleanup();
                    reject(new Error(`Confirm modal did not close within 3000ms in ${activeTheme} theme`));
                }, 3000);

                const t0 = performance.now();
                btn.click();
                const flashed = btn.classList.contains('is-just-lit');
                const stillOpenAtClick = !overlay.style.animation.includes('fadeOut');
                // Pause own flash animations so waitFlash stays pending and must honor its --nk-t-base cap.
                const ownFlashAnims = btn.getAnimations({ subtree: false }).filter(
                    (a) => a.effect && a.effect.target === btn && !a.effect.pseudoElement
                );
                ownFlashAnims.forEach((a) => a.pause());

                const waitDone = () => {
                    if (settled) return;
                    if (fadeOutAt === null && overlay.isConnected && overlay.style.animation.includes('fadeOut')) {
                        fadeOutAt = performance.now();
                    }
                    if (!document.querySelector('.modal-overlay')) {
                        settled = true;
                        cleanup();
                        const removedAt = performance.now();
                        resolve({
                            flashed,
                            stillOpenAtClick,
                            pausedFlashAnims: ownFlashAnims.length,
                            flashWaitMs: fadeOutAt === null ? null : fadeOutAt - t0,
                            leaveMs: fadeOutAt === null ? null : removedAt - fadeOutAt,
                            elapsedMs: removedAt - t0,
                            tBase: getComputedStyle(document.documentElement).getPropertyValue('--nk-t-base').trim(),
                            tNudge: getComputedStyle(document.documentElement).getPropertyValue('--nk-t-nudge').trim(),
                            riseShift: getComputedStyle(document.documentElement).getPropertyValue('--nk-rise-shift').trim(),
                        });
                        return;
                    }
                    rafId = requestAnimationFrame(waitDone);
                };
                rafId = requestAnimationFrame(waitDone);
            })""",
            theme,
        )
        assert confirm_result["flashed"] is True
        assert confirm_result["stillOpenAtClick"] is True
        assert confirm_result["pausedFlashAnims"] >= 1, f"No own flash animation found in {theme}: {confirm_result}"
        assert confirm_result["flashWaitMs"] is not None, f"fadeOut never observed in {theme}: {confirm_result}"
        assert confirm_result["leaveMs"] is not None, f"leave duration missing in {theme}: {confirm_result}"
        assert confirm_result["tBase"] == ("360ms" if theme == "light" else "150ms")
        assert confirm_result["tNudge"] == ("8s" if theme == "light" else "4s")
        assert confirm_result["riseShift"] == ("14px" if theme == "light" else "0px")
        assert 150 <= confirm_result["leaveMs"] <= 450, f"Unexpected confirm leave duration in {theme}: {confirm_result}"
        confirm_timings[theme] = {
            "flashWaitMs": confirm_result["flashWaitMs"],
            "leaveMs": confirm_result["leaveMs"],
            "elapsedMs": confirm_result["elapsedMs"],
        }

    assert 310 <= confirm_timings["light"]["flashWaitMs"] <= 550, (
        f"Clear Window flash wait out of --nk-t-base (360ms) budget: {confirm_timings}"
    )
    assert 115 <= confirm_timings["dark"]["flashWaitMs"] <= 300, (
        f"Starlight flash wait out of --nk-t-base (150ms) budget: {confirm_timings}"
    )
    assert confirm_timings["dark"]["flashWaitMs"] < confirm_timings["light"]["flashWaitMs"], (
        f"Starlight flash wait must be shorter than Clear Window: {confirm_timings}"
    )
    assert confirm_timings["dark"]["elapsedMs"] < confirm_timings["light"]["elapsedMs"], (
        f"Starlight confirm must close faster than Clear Window: {confirm_timings}"
    )

    # 3. Starlight .nk-btn--danger:active contrast >= 4.5 across sky, ice, and card surfaces,
    #    no perpetual breathing on .nk-status-dot--ok, playLeave cancellable handle, and
    #    smoothInlineSize fallback cleanup.
    # Currently mounted on cloudsave_manager in dark mode.
    global_checks = page.evaluate(
        """async () => {
            const parseRgba = (str) => {
                const m = /^rgba?\\(([^)]+)\\)$/.exec(str);
                if (m) {
                    const p = m[1].split(/[,/\\s]+/).filter(Boolean).map(Number);
                    return [p[0], p[1], p[2], p.length > 3 ? p[3] : 1];
                }
                const s = /^color\\(srgb\\s+([^)]+)\\)$/.exec(str);
                if (s) {
                    const p = s[1].split(/[/\\s]+/).filter(Boolean).map(Number);
                    return [p[0] * 255, p[1] * 255, p[2] * 255, p.length > 3 ? p[3] : 1];
                }
                return null;
            };
            const resolveColor = (expr) => {
                const probe = document.createElement('span');
                probe.style.color = expr;
                document.body.appendChild(probe);
                const c = parseRgba(getComputedStyle(probe).color);
                probe.remove();
                return c;
            };
            const over = (bot, top) => {
                const a = top[3];
                return [0, 1, 2].map((i) => top[i] * a + bot[i] * (1 - a)).concat(1);
            };
            const applyBrightness = (rgba, factor) => [
                Math.min(255, rgba[0] * factor),
                Math.min(255, rgba[1] * factor),
                Math.min(255, rgba[2] * factor),
                rgba[3],
            ];
            const lum = (c) => {
                const [r, g, b] = c.slice(0, 3).map((v) => {
                    const u = v / 255;
                    return u <= 0.03928 ? u / 12.92 : Math.pow((u + 0.055) / 1.055, 2.4);
                });
                return 0.2126 * r + 0.7152 * g + 0.0722 * b;
            };
            const contrast = (a, b) => {
                const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x);
                return (hi + 0.05) / (lo + 0.05);
            };
            const rootCs = getComputedStyle(document.documentElement);
            const filterExpr = rootCs.getPropertyValue('--nk-danger-active-filter').trim();
            const brightMatch = /brightness\\(([0-9.]+)\\)/.exec(filterExpr);
            const brightFactor = brightMatch ? Number(brightMatch[1]) : 1;
            const activeBg = resolveColor('var(--nk-danger-active-bg)');
            const activeInk = resolveColor('var(--nk-danger-active-ink)');
            const skyB = resolveColor('var(--nk-sky-b)');
            const iceTop = resolveColor('#17163b');
            const cardFill = resolveColor('var(--nk-card)');
            const surfaces = {
                sky: over(skyB, activeBg),
                ice: over(iceTop, activeBg),
                card: over(over(iceTop, cardFill), activeBg),
            };
            const dangerActiveContrasts = {};
            for (const [name, bg] of Object.entries(surfaces)) {
                const fg = applyBrightness(over(bg, activeInk), brightFactor);
                const bgAfter = applyBrightness(bg, brightFactor);
                dangerActiveContrasts[name] = Math.round(contrast(fg, bgAfter) * 100) / 100;
            }

            const dot = document.createElement('span');
            dot.className = 'nk-status-dot nk-status-dot--ok';
            document.body.appendChild(dot);
            const dotAnim = getComputedStyle(dot).animationName;
            dot.remove();

            // playLeave cancellable handle
            const leaveEl = document.createElement('div');
            document.body.appendChild(leaveEl);
            let leaveCallbackFired = false;
            const handle = window.NekoUI.playLeave(leaveEl, () => { leaveCallbackFired = true; }, { timeout: 2000 });
            const hasHandleApi = Boolean(handle && typeof handle.cancel === 'function' && handle.done && typeof handle.done.then === 'function');
            handle.cancel();
            const cancelResolved = await handle.done;
            const leaveClassRemoved = !leaveEl.classList.contains('nk-surface-leave');
            leaveEl.remove();

            // smoothInlineSize safety timer fallback when WAAPI animation never settles
            const sizeBtn = document.createElement('button');
            sizeBtn.className = 'nk-btn nk-btn--tonal';
            sizeBtn.style.setProperty('--nk-t-base', '40ms');
            sizeBtn.textContent = 'Short';
            document.body.appendChild(sizeBtn);
            const origAnimate = sizeBtn.animate;
            sizeBtn.animate = () => ({
                cancel() {},
                finish() {},
                onfinish: null,
                oncancel: null,
            });
            window.NekoUI.smoothInlineSize(sizeBtn, () => {
                sizeBtn.textContent = 'Much Longer Label For Fallback Cleanup';
            });
            await new Promise((r) => setTimeout(r, 260));
            const fallbackCleaned = sizeBtn.style.width === '' && sizeBtn.style.overflow === '';
            sizeBtn.animate = origAnimate;
            sizeBtn.remove();

            return {
                dangerActiveContrasts,
                dotAnim,
                hasHandleApi,
                leaveCallbackFired,
                cancelResolved,
                leaveClassRemoved,
                fallbackCleaned,
            };
        }"""
    )
    for surface, ratio in global_checks["dangerActiveContrasts"].items():
        assert ratio >= 4.5, f"Starlight danger:active contrast too low on {surface}: {ratio}"
    assert global_checks["dotAnim"] == "none"
    assert global_checks["hasHandleApi"] is True
    assert global_checks["leaveCallbackFired"] is False
    assert global_checks["cancelResolved"] is False
    assert global_checks["leaveClassRemoved"] is True
    assert global_checks["fallbackCleaned"] is True

    neko_ui_css = (ROOT / "static" / "css" / "neko-ui.css").read_text(encoding="utf-8")
    assert ':not([data-theme="dark"]) .nk-btn--tonal' not in neko_ui_css
    assert "@keyframes nk-panel-reveal" in neko_ui_css
    reveal_rule = neko_ui_css.split("@keyframes nk-panel-reveal", 1)[1].split("}", 1)[0]
    assert "--nk-rise-shift" in reveal_rule


@pytest.mark.frontend
def test_theater_slow_active_reveals_story_immediately_and_cloudsave_warnings_use_hairline(page: Page) -> None:
    """1) In /theater, a slow /active API response must not hold the right detail pane blank/inert:
       the newly selected story title and premise render right after leave while only the actions
       bar shows a loading state until /active resolves; End button stays secondary even when
       continuation_allowed is false.
    2) In /cloudsave_manager, warnings use a neutral surface with a 3px --nk-warn left hairline
       (no --nk-warn-soft yellow background fill), and recovery guidance is a neutral collapsible
       panel without warning tint."""
    # Part 1: Theater slow /active story switch
    _mount_page(page, "theater", theme="light", viewport=(1180, 820))
    page.evaluate(
        """() => {
            const origFetch = window.fetch.bind(window);
            window.__releaseActive = null;
            window.fetch = (input, init) => {
                const url = typeof input === 'string' ? input : (input && input.url) || '';
                if (url.includes('/api/theater-numeric/session/active')) {
                    return new Promise((resolve) => {
                        window.__releaseActive = () => resolve(new Response(JSON.stringify({
                            ok: true,
                            resumed: true,
                            session: {
                                session_id: 'sess-slow-2',
                                story_package_id: 'midnight_observatory',
                                revision: 1,
                                lifecycle_revision: 1,
                                status: 'active',
                                continuation_allowed: false,
                            },
                        }), { status: 200, headers: { 'Content-Type': 'application/json' } }));
                    });
                }
                return origFetch(input, init);
            };
        }"""
    )
    page.locator(".theater-story-card").nth(1).click()
    # Even while /active is still unresolved, story 2 title & premise must appear promptly and interactively.
    page.wait_for_function(
        """() => {
            const detail = document.getElementById('theater-detail-content');
            const title = document.getElementById('theater-detail-title');
            const bg = document.getElementById('theater-detail-background');
            const actions = document.querySelector('.theater-detail-actions');
            return Boolean(
                window.__releaseActive
                && title && title.textContent.includes('午夜天文台')
                && bg && bg.textContent.includes('停电的山顶天文台里，只有星图仪还在缓慢转动。')
                && detail && !detail.inert && !detail.classList.contains('is-leaving')
                && parseFloat(getComputedStyle(detail).opacity) >= 0.99
                && actions && actions.classList.contains('is-session-loading')
                && actions.getAttribute('aria-busy') === 'true'
            );
        }""",
        timeout=3000,
    )
    # Resolve /active with continuation_allowed=false: loading clears and End button stays secondary (not danger).
    page.evaluate("() => window.__releaseActive()")
    page.wait_for_function(
        """() => {
            const actions = document.querySelector('.theater-detail-actions');
            const endBtn = document.getElementById('theater-end-btn');
            return actions && !actions.classList.contains('is-session-loading')
                && endBtn && !endBtn.hidden;
        }""",
        timeout=3000,
    )
    after_active = page.evaluate(
        """() => {
            const endBtn = document.getElementById('theater-end-btn');
            const dangerIds = Array.from(document.querySelectorAll('.nk-btn--danger'))
                .filter((el) => !el.hidden && el.getBoundingClientRect().width > 0)
                .map((el) => el.id);
            return {
                endSecondary: endBtn.classList.contains('nk-btn--secondary'),
                endDanger: endBtn.classList.contains('nk-btn--danger'),
                dangerCount: dangerIds.length,
            };
        }"""
    )
    assert after_active == {"endSecondary": True, "endDanger": False, "dangerCount": 2}

    # Part 2: Cloudsave warning hairline & neutral recovery guidance panel (no muddy --nk-warn-soft fill)
    warning_summary = json.loads(json.dumps(CLOUDSAVE_SUMMARY))
    warning_summary["items"] = [
        {
            **CLOUDSAVE_SUMMARY["items"][1],
            "relation_state": "diverged",
            "local_exists": True,
            "cloud_exists": True,
            "local_asset_source": "local_import",
            "local_asset_state": "import_required",
            "cloud_asset_source": "steam_workshop",
            "cloud_asset_state": "present",
            "local_origin_source": "local_import",
            "cloud_origin_source": "local_import",
            "warnings": ["LOCAL_CONTAINS_CUSTOM_RESOURCES", "LOCAL_MISSING_RESOURCES"],
            "resource_sources": ["local_import", "steam_workshop"],
        }
    ]
    _mount_page(
        page,
        "cloudsave_manager",
        theme="light",
        viewport=(1180, 860),
        cloudsave_summary=warning_summary,
    )
    page.locator(".cloudsave-item-header").first.click()
    page.wait_for_selector(".cloudsave-item.is-open .cloudsave-warning")
    cloud_audit = page.evaluate(
        """() => {
            const resolveBg = (expr) => {
                const probe = document.createElement('div');
                probe.style.backgroundColor = expr;
                document.body.appendChild(probe);
                const c = getComputedStyle(probe).backgroundColor;
                probe.remove();
                return c;
            };
            const warnSoft = resolveBg('var(--nk-warn-soft)');
            const warnColor = resolveBg('var(--nk-warn)');
            const surfaceSolid = resolveBg('var(--nk-surface-solid)');
            const warningEl = document.querySelector('.cloudsave-warning');
            const warnCs = getComputedStyle(warningEl);
            const warnBeforeCs = getComputedStyle(warningEl, '::before');
            const warnTitle = warningEl.querySelector('.cloudsave-warning-title');
            const warnBody = warningEl.querySelector('.cloudsave-warning-body');
            const guidancePanel = document.querySelector('details.cloudsave-guidance-panel');
            const guidanceItem = document.querySelector('.cloudsave-guidance');
            const guidancePanelBg = guidancePanel ? getComputedStyle(guidancePanel).backgroundColor : null;
            const guidanceItemBg = guidanceItem ? getComputedStyle(guidanceItem).backgroundColor : null;
            const refreshBtn = document.getElementById('refresh-cloudsave-btn');
            return {
                warnBgIsNotWarnSoft: warnCs.backgroundColor !== warnSoft,
                warnBgMatchesSurfaceSolid: warnCs.backgroundColor === surfaceSolid,
                warnLeftBorderWidth: warnCs.borderLeftWidth,
                warnLeftBorderColorMatchesWarn: warnCs.borderLeftColor === warnColor,
                warnHasStatusDot: warnBeforeCs.backgroundColor === warnColor && parseFloat(warnBeforeCs.width) >= 6,
                warnHasTitleAndBody: Boolean(
                    warnTitle && warnTitle.textContent.trim().length > 0
                    && getComputedStyle(warnTitle).color === warnColor
                    && warnBody && warnBody.textContent.trim().length > 0
                ),
                hasGuidanceDetails: Boolean(guidancePanel),
                guidanceBgNotWarnSoft: guidancePanelBg !== warnSoft && guidanceItemBg !== warnSoft,
                refreshIsGhost: refreshBtn.classList.contains('nk-btn--ghost'),
            };
        }"""
    )
    assert cloud_audit == {
        "warnBgIsNotWarnSoft": True,
        "warnBgMatchesSurfaceSolid": True,
        "warnLeftBorderWidth": "3px",
        "warnLeftBorderColorMatchesWarn": True,
        "warnHasStatusDot": True,
        "warnHasTitleAndBody": True,
        "hasGuidanceDetails": True,
        "guidanceBgNotWarnSoft": True,
        "refreshIsGhost": True,
    }


@pytest.mark.frontend
def test_voice_identity_star_title_paw_stepper_clean_enrollment_and_factory_controls(page: Page) -> None:
    """Verify /voice_identity uses a Star header mark (no pink cat paw), unified --nk-type-card
    headings, NekoUI factory controls, static status dot, a >= 28px lit cat-paw completed stepper,
    and a clean enrollment card without stacked explanation paragraphs above the reading sentence."""
    # Part 1: Ready/enrolled state -> star mark, unified serif card titles, factory switch/check/slider, static dot
    _mount_page(
        page,
        "voice_identity",
        theme="light",
        viewport=(1120, 860),
        voice_resources={
            "can_enroll": True,
            "wake_enabled": False,
            "resources": {
                "campp": {"required": True, "state": "ready"},
                "silero": {"required": True, "state": "ready"},
                "noise_reduction": {"required": False, "state": "ready"},
            },
        },
    )
    ready_audit = page.evaluate(
        """() => {
            const firstFont = (v) => String(v).split(',')[0].trim().replace(/["']/g, '');
            const displayFont = firstFont(getComputedStyle(document.documentElement).getPropertyValue('--nk-font-display'));
            const cardTitles = ['#voice-filter-title', '#voice-resource-title', '#voice-input-title'];
            const allCardTitlesDisplay = cardTitles.every((sel) => {
                const el = document.querySelector(sel);
                return el && firstFont(getComputedStyle(el).fontFamily) === displayFont;
            });
            const guideBtn = document.getElementById('voice-identity-guide-open');
            const inputSettingsBtn = document.getElementById('voice-identity-input-settings');
            const filterHelp = document.getElementById('voice-filter-help').textContent.trim();
            return {
                hasBrandStar: Boolean(document.querySelector('.voice-identity-header .brand-star.nk-star')),
                noBrandCatPaw: document.querySelector('.brand-cat-paw') === null,
                noCardCatPaw: document.querySelector('.card-cat-paw') === null,
                allCardTitlesDisplay,
                statusDotStatic: getComputedStyle(document.getElementById('voice-identity-status-dot')).animationName === 'none',
                filterSwitchIsNk: Boolean(document.querySelector('#voice-identity-filter.nk-switch')),
                wakeCheckIsNk: Boolean(document.querySelector('label.nk-check .nk-pawmark')),
                gainSliderIsNk: Boolean(document.querySelector('#voice-identity-gain.nk-slider')),
                micSelectIsNk: Boolean(document.querySelector('#voice-identity-microphone.nk-select')),
                guideBtnGhost: Boolean(guideBtn && guideBtn.classList.contains('nk-btn--ghost')),
                inputSettingsSecondary: Boolean(inputSettingsBtn && inputSettingsBtn.classList.contains('nk-btn--secondary')),
                filterHelpNoPeriodOrJargon: !filterHelp.endsWith('。') && !filterHelp.includes('后端') && !filterHelp.includes('检测器'),
            };
        }"""
    )
    assert ready_audit == {
        "hasBrandStar": True,
        "noBrandCatPaw": True,
        "noCardCatPaw": True,
        "allCardTitlesDisplay": True,
        "statusDotStatic": True,
        "filterSwitchIsNk": True,
        "wakeCheckIsNk": True,
        "gainSliderIsNk": True,
        "micSelectIsNk": True,
        "guideBtnGhost": True,
        "inputSettingsSecondary": True,
        "filterHelpNoPeriodOrJargon": True,
    }

    # Part 2: Mid-enrollment (step 2 of 4) -> lit >= 28px circle with cat paw mask on completed step 1,
    # number on current step 2, and clean enrollment card (eyebrow + step-body hidden).
    _mount_page(
        page,
        "voice_identity",
        theme="light",
        viewport=(1120, 860),
        ready_selector="#voice-identity-enrollment:not([hidden])",
        voice_status={
            **VOICE_IDENTITY_STATUS,
            "has_profile": False,
            "requested_enabled": False,
            "effective_enabled": False,
            "enrollment_active": True,
            "enrollment": {
                "enrollment_id": "enr-paw-test",
                "profile_id": "owner-paw-test",
                "next_segment_index": 2,
                "accepted_segments": 1,
                "required_segments": 4,
                "phase": "collecting_reference",
                "remaining_seconds": 40,
            },
        },
        voice_resources={
            "can_enroll": True,
            "wake_enabled": False,
            "resources": {
                "campp": {"required": True, "state": "ready"},
                "silero": {"required": True, "state": "ready"},
                "noise_reduction": {"required": False, "state": "ready"},
            },
        },
    )
    enrolling_audit = page.evaluate(
        """() => {
            const step1 = document.querySelector('.segment-progress span[data-step="1"]');
            const step2 = document.querySelector('.segment-progress span[data-step="2"]');
            const s1Rect = step1.getBoundingClientRect();
            const s1Cs = getComputedStyle(step1);
            const s1After = getComputedStyle(step1, '::after');
            const s1Mask = (s1After.maskImage && s1After.maskImage !== 'none')
                || (s1After.webkitMaskImage && s1After.webkitMaskImage !== 'none');
            const eyebrow = document.getElementById('voice-identity-eyebrow');
            const stepBody = document.getElementById('voice-identity-step-body');
            return {
                step1Completed: step1.classList.contains('completed'),
                step1EmptyText: step1.textContent.trim() === '',
                step1SizeAtLeast28: s1Rect.width >= 28 && s1Rect.height >= 28,
                step1LitGradient: s1Cs.backgroundImage.includes('linear-gradient'),
                step1HasPawMask: Boolean(s1Mask),
                step2Current: step2.classList.contains('current') || step2.classList.contains('active'),
                step2ShowsNumber: step2.textContent.trim() === '2',
                eyebrowHidden: Boolean(eyebrow && eyebrow.hidden),
                stepBodyHidden: Boolean(stepBody && stepBody.hidden),
            };
        }"""
    )
    assert enrolling_audit == {
        "step1Completed": True,
        "step1EmptyText": True,
        "step1SizeAtLeast28": True,
        "step1LitGradient": True,
        "step1HasPawMask": True,
        "step2Current": True,
        "step2ShowsNumber": True,
        "eyebrowHidden": True,
        "stepBodyHidden": True,
    }


@pytest.mark.frontend
def test_voice_identity_flow_narrative_hairlines_and_maintenance_tucking(page: Page) -> None:
    """Verify 1.2 /voice_identity Option A flow rework & Owner Round 2 #6.5:
    1) Un-enrolled + healthy resources: maintenance buttons tuck into <details>, mic trial panel
       auto-opens with the sole .nk-nudge on #voice-identity-test, wake download stays hidden while off,
       and zero nested bordered boxes live inside .resource-card.
    2) Enrolled + healthy resources: mic trial starts collapsed while #voice-identity-input-settings
       stays reachable in header, optional missing wake_model is not painted danger red, zero nudges
       at rest, and clicking #voice-identity-reenroll expands mic trial and nudges #voice-identity-test.
    3) Missing required model: repair button surfaces in primary slot with sole .nk-nudge, mic trial
       stays hidden, and component list avoids repeating generic repair fallback on every row."""
    healthy_with_optional_wake_missing = {
        "can_enroll": True,
        "wake_enabled": False,
        "wake_configured": False,
        "resources": {
            "campp": {"required": True, "state": "ready"},
            "silero": {"required": True, "state": "ready"},
            "noise_reduction": {"required": True, "state": "ready"},
            "wake_model": {"required": False, "state": "missing", "reason": "WAKE_WORD_MODEL_MISSING"},
            "wake_runtime": {"required": False, "state": "ready"},
        },
    }

    # 1. Un-enrolled + healthy resources
    _mount_page(
        page,
        "voice_identity",
        theme="light",
        viewport=(1120, 860),
        ready_selector="#voice-identity-enrollment:not([hidden])",
        voice_status={
            **VOICE_IDENTITY_STATUS,
            "has_profile": False,
            "requested_enabled": False,
            "effective_enabled": False,
            "effective_reason": "no_profile",
        },
        voice_resources=healthy_with_optional_wake_missing,
    )
    unenrolled = page.evaluate(
        """() => {
            const resourcesList = document.getElementById('voice-identity-resources');
            const wakePanel = document.getElementById('voice-identity-wake-section');
            const profileCard = document.getElementById('voice-identity-profile-controls');
            const resCs = getComputedStyle(resourcesList);
            const primarySlot = document.getElementById('voice-identity-resource-primary-slot');
            const maintenanceSlot = document.getElementById('voice-identity-resource-maintenance-slot');
            const actions = document.getElementById('voice-identity-resource-actions');
            const inputSetup = document.getElementById('voice-identity-input-setup');
            const closeBtn = document.getElementById('voice-identity-input-close');
            const headerActions = closeBtn ? closeBtn.closest('.resource-header-actions') : null;
            const wakeDlGroup = document.getElementById('voice-identity-wake-download-group');
            const guideLead = document.querySelector('.voice-identity-guide-lead').textContent;
            const nudges = Array.from(document.querySelectorAll('.nk-nudge')).map((n) => n.id);
            return {
                inputSetupVisible: Boolean(inputSetup && !inputSetup.hidden),
                closeBtnVisibleSecondaryInHeader: Boolean(
                    closeBtn && !closeBtn.hidden && closeBtn.classList.contains('nk-btn--secondary') && headerActions
                ),
                primarySlotHidden: Boolean(primarySlot && primarySlot.hidden),
                actionsInMaintenance: Boolean(maintenanceSlot && actions && actions.parentElement === maintenanceSlot),
                wakeInsideHiddenProfileCard: Boolean(profileCard && profileCard.hidden && profileCard.contains(wakePanel)),
                wakeDownloadHidden: Boolean(wakeDlGroup && wakeDlGroup.hidden),
                guideLeadClean: !guideLead.includes('附近其他声音'),
                nudges,
                noNestedResourcesBox: resCs.borderTopWidth === '0px' && resCs.backgroundColor === 'rgba(0, 0, 0, 0)',
            };
        }"""
    )
    assert unenrolled == {
        "inputSetupVisible": True,
        "closeBtnVisibleSecondaryInHeader": True,
        "primarySlotHidden": True,
        "actionsInMaintenance": True,
        "wakeInsideHiddenProfileCard": True,
        "wakeDownloadHidden": True,
        "guideLeadClean": True,
        "nudges": ["voice-identity-test"],
        "noNestedResourcesBox": True,
    }

    # The setup opens by itself with an animation: measure the collapse from its full height, not from halfway up.
    page.wait_for_function(
        """() => {
            const setup = document.getElementById('voice-identity-input-setup');
            return !setup.hidden && setup.getAnimations().length === 0;
        }""",
        timeout=5000,
    )
    # Clicking the in-place header collapse button smoothly collapses mic setup (no flex min-block-size snap jump)
    # and swaps in-place to Microphone settings.
    collapse_trace = page.evaluate(
        """() => new Promise((resolve) => {
            const setup = document.getElementById('voice-identity-input-setup');
            const heights = [setup.getBoundingClientRect().height];
            const t0 = performance.now();
            document.getElementById('voice-identity-input-close').click();
            const step = () => {
                heights.push(setup.getBoundingClientRect().height);
                if (performance.now() - t0 < 500) requestAnimationFrame(step);
                else resolve({
                    heights,
                    inputSetupHidden: setup.hidden,
                    closeBtnHidden: document.getElementById('voice-identity-input-close').hidden,
                    settingsBtnVisible: !document.getElementById('voice-identity-input-settings').hidden,
                });
            };
            requestAnimationFrame(step);
        })"""
    )
    heights = collapse_trace["heights"]
    assert heights[0] > 150 and heights[-1] == 0, f"unexpected collapse endpoints: {heights[:3]} ... {heights[-3:]}"
    mid_heights = [h for h in heights if 10 < h < heights[0] - 40]
    assert len(mid_heights) >= 3, f"mic setup snapped instead of smoothly interpolating block-size: {heights}"
    assert collapse_trace["inputSetupHidden"] is True
    assert collapse_trace["closeBtnHidden"] is True
    assert collapse_trace["settingsBtnVisible"] is True

    # 2. Enrolled + healthy resources (matching live desktop state)
    _mount_page(
        page,
        "voice_identity",
        theme="dark",
        viewport=(1120, 860),
        voice_resources=healthy_with_optional_wake_missing,
    )
    enrolled = page.evaluate(
        """() => {
            const dangerColor = getComputedStyle(document.documentElement).getPropertyValue('--nk-danger').trim();
            const probe = document.createElement('span');
            probe.style.color = dangerColor;
            document.body.appendChild(probe);
            const dangerRgb = getComputedStyle(probe).color;
            probe.remove();
            const optionalItem = document.querySelector('#voice-identity-resources li[data-required="false"][data-state="missing"]');
            const wakePanel = document.getElementById('voice-identity-wake-section');
            const wakeCs = getComputedStyle(wakePanel);
            const profileCard = document.getElementById('voice-identity-profile-controls');
            const profileManage = document.getElementById('voice-identity-profile-manage');
            return {
                inputSetupHidden: document.getElementById('voice-identity-input-setup').hidden,
                inputSettingsVisible: !document.getElementById('voice-identity-input-settings').hidden,
                primarySlotHidden: document.getElementById('voice-identity-resource-primary-slot').hidden,
                profileManageCollapsed: Boolean(profileManage && !profileManage.hidden && !profileManage.open),
                reenrollEnabled: !document.getElementById('voice-identity-reenroll').disabled,
                nudges: Array.from(document.querySelectorAll('.nk-nudge')).map((n) => n.id),
                optionalWakeNotDangerRed: Boolean(optionalItem && getComputedStyle(optionalItem).color !== dangerRgb),
                wakeVisibleInProfileHairlineOnly: Boolean(
                    profileCard && !profileCard.hidden && profileCard.contains(wakePanel)
                    && wakeCs.borderLeftWidth === '0px'
                    && wakeCs.borderRightWidth === '0px'
                    && wakeCs.borderBottomWidth === '0px'
                    && wakeCs.borderTopWidth === '1px'
                    && wakeCs.backgroundColor === 'rgba(0, 0, 0, 0)'
                ),
            };
        }"""
    )
    assert enrolled == {
        "inputSetupHidden": True,
        "inputSettingsVisible": True,
        "primarySlotHidden": True,
        "profileManageCollapsed": True,
        "reenrollEnabled": True,
        "nudges": [],
        "optionalWakeNotDangerRed": True,
        "wakeVisibleInProfileHairlineOnly": True,
    }

    # Expand folded manage section, then click "重新录入" while trial not yet done: opens mic setup and nudges test.
    page.locator("#voice-identity-profile-manage > summary").click()
    page.locator("#voice-identity-reenroll").click()
    after_reenroll_click = page.evaluate(
        """() => ({
            inputSetupVisible: !document.getElementById('voice-identity-input-setup').hidden,
            nudges: Array.from(document.querySelectorAll('.nk-nudge')).map((n) => n.id),
            enrollmentHidden: document.getElementById('voice-identity-enrollment').hidden,
        })"""
    )
    assert after_reenroll_click == {
        "inputSetupVisible": True,
        "nudges": ["voice-identity-test"],
        "enrollmentHidden": True,
    }

    # 2b. Enrolled + wake enabled with missing downloadable wake model: honest "not active yet" copy + sole download nudge.
    _mount_page(
        page,
        "voice_identity",
        theme="dark",
        viewport=(1120, 860),
        voice_resources={
            "can_enroll": True,
            "wake_enabled": True,
            "wake_configured": False,
            "resources": {
                "campp": {"required": True, "state": "ready"},
                "silero": {"required": True, "state": "ready"},
                "noise_reduction": {"required": True, "state": "ready"},
                "wake_model": {"required": True, "state": "missing", "reason": "WAKE_WORD_MODEL_MISSING"},
                "wake_runtime": {"required": True, "state": "ready"},
            },
        },
    )
    wake_pending = page.evaluate(
        """() => {
            const summary = document.getElementById('voice-identity-wake-summary').textContent;
            const dlBtn = document.getElementById('voice-identity-download');
            const card = document.getElementById('voice-identity-resource-card');
            return {
                honestNotActiveCopy: summary.includes('尚未生效') && !summary.includes('已启用'),
                downloadPrimaryNudge: dlBtn.classList.contains('nk-btn--primary') && dlBtn.classList.contains('nk-nudge'),
                nextAction: card.getAttribute('data-next-action'),
                nudges: Array.from(document.querySelectorAll('.nk-nudge')).map((n) => n.id),
            };
        }"""
    )
    assert wake_pending == {
        "honestNotActiveCopy": True,
        "downloadPrimaryNudge": True,
        "nextAction": "wake-download",
        "nudges": ["voice-identity-download"],
    }

    # 3. Missing required models (un-enrolled): repair surfaces in primary slot, no mic setup, no repeated generic repair text
    _mount_page(
        page,
        "voice_identity",
        theme="light",
        viewport=(1120, 860),
        ready_selector="#voice-identity-enrollment:not([hidden])",
        voice_status={
            **VOICE_IDENTITY_STATUS,
            "has_profile": False,
            "requested_enabled": False,
            "effective_enabled": False,
            "effective_reason": "no_profile",
        },
        voice_resources={
            "can_enroll": False,
            "wake_enabled": True,
            "wake_configured": False,
            "resources": {
                "campp": {"required": True, "state": "missing", "reason": "UNKNOWN_CUSTOM_REASON"},
                "silero": {"required": True, "state": "missing"},
                "noise_reduction": {"required": True, "state": "ready"},
                "wake_model": {"required": True, "state": "missing", "reason": "WAKE_WORD_MODEL_MISSING"},
                "wake_runtime": {"required": True, "state": "missing", "reason": "WAKE_WORD_RUNTIME_MISSING"},
            },
        },
    )
    broken = page.evaluate(
        """() => {
            const items = Array.from(document.querySelectorAll('#voice-identity-resources li')).map((li) => li.textContent);
            const startHint = document.getElementById('voice-identity-start-hint');
            const dlGroup = document.getElementById('voice-identity-wake-download-group');
            const dlHelp = document.getElementById('voice-identity-download-help');
            return {
                primarySlotVisible: !document.getElementById('voice-identity-resource-primary-slot').hidden,
                inputSetupHidden: document.getElementById('voice-identity-input-setup').hidden,
                nudges: Array.from(document.querySelectorAll('.nk-nudge')).map((n) => n.id),
                startHintNotAskingTrial: !startHint.textContent.includes('试录'),
                startHintDeduped: startHint.classList.contains('is-duplicate-hint'),
                noGenericRepairSpamInList: items.every((txt) => !txt.includes('需重新检查或修复')),
                wakeDownloadVisibleWhenEnabled: !dlGroup.hidden && !dlHelp.hidden && dlHelp.textContent.includes('运行组件'),
            };
        }"""
    )
    assert broken == {
        "primarySlotVisible": True,
        "inputSetupHidden": True,
        "nudges": ["voice-identity-repair"],
        "startHintNotAskingTrial": True,
        "startHintDeduped": True,
        "noGenericRepairSpamInList": True,
        "wakeDownloadVisibleWhenEnabled": True,
    }

    # 4. Enrolled + voice activation OFF + wake components ready: no CSS order override and wake summary stays accurate
    _mount_page(
        page,
        "voice_identity",
        theme="light",
        viewport=(1120, 860),
        voice_status={
            **VOICE_IDENTITY_STATUS,
            "has_profile": True,
            "requested_enabled": False,
            "effective_enabled": False,
            "effective_reason": "disabled",
        },
        voice_resources={
            "can_enroll": True,
            "wake_enabled": True,
            "wake_configured": True,
            "resources": {
                "campp": {"required": True, "state": "ready"},
                "silero": {"required": True, "state": "ready"},
                "noise_reduction": {"required": True, "state": "ready"},
                "wake_model": {"required": True, "state": "ready"},
                "wake_runtime": {"required": True, "state": "ready"},
            },
        },
    )
    wake_ready_while_disabled = page.evaluate(
        """() => {
            const wakeSummary = document.getElementById('voice-identity-wake-summary').textContent;
            const cards = Array.from(document.querySelectorAll('.voice-identity-content > section'));
            const cssOrders = cards.map((el) => getComputedStyle(el).order);
            return {
                wakeSummaryQualified: wakeSummary.includes('已就绪') && wakeSummary.includes('开启声纹激活时生效'),
                noCssOrderOverride: cssOrders.every((v) => v === '0'),
            };
        }"""
    )
    assert wake_ready_while_disabled == {
        "wakeSummaryQualified": True,
        "noCssOrderOverride": True,
    }

    # 5. Keyboard focus preservation when resource check succeeds and moves actions into collapsed <details>,
    # plus remote-host audio disclosure preserved in privacyBody.
    resources_ready = {"value": False}

    def handle_resources(route) -> None:
        ready = resources_ready["value"]
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(
                {
                    "can_enroll": ready,
                    "wake_enabled": False,
                    "wake_configured": False,
                    "resources": {
                        "campp": {"required": True, "state": "ready" if ready else "unchecked"},
                        "silero": {"required": True, "state": "ready"},
                        "noise_reduction": {"required": True, "state": "ready"},
                        "wake_model": {"required": False, "state": "missing"},
                        "wake_runtime": {"required": False, "state": "ready"},
                    },
                }
            ),
        )

    def handle_ops(route) -> None:
        url = route.request.url
        if url.endswith("/resources/operations"):
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"operation_id": "op-focus-1"}))
            return
        if url.endswith("/start"):
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"state": "running"}))
            return
        resources_ready["value"] = True
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"state": "succeeded", "progress": 1}))

    _mount_page(
        page,
        "voice_identity",
        theme="light",
        viewport=(1120, 860),
        voice_status=VOICE_IDENTITY_STATUS,
        voice_resources={
            "can_enroll": False,
            "wake_enabled": False,
            "wake_configured": False,
            "resources": {
                "campp": {"required": True, "state": "unchecked"},
                "silero": {"required": True, "state": "ready"},
                "noise_reduction": {"required": True, "state": "ready"},
                "wake_model": {"required": False, "state": "missing"},
                "wake_runtime": {"required": False, "state": "ready"},
            },
        },
    )
    page.route("**/api/voice-identity/resources", handle_resources)
    page.route("**/api/voice-identity/resources/operations**", handle_ops)

    page.locator("#voice-identity-prepare").focus()
    page.keyboard.press("Enter")
    page.wait_for_function("() => Boolean(document.getElementById('voice-identity-resource-complete')?.open)", timeout=5000)
    page.keyboard.press("Enter")
    page.wait_for_function("() => !document.getElementById('voice-identity-resource-complete')?.open", timeout=3000)

    focus_and_privacy = page.evaluate(
        """() => {
            const details = document.getElementById('voice-identity-resource-details');
            const summary = details ? details.querySelector('summary') : null;
            const actions = document.getElementById('voice-identity-resource-actions');
            const maintenanceSlot = document.getElementById('voice-identity-resource-maintenance-slot');
            const guideLead = document.querySelector('.voice-identity-guide-lead').textContent;
            return {
                detailsCollapsed: Boolean(details && !details.open),
                actionsInMaintenance: Boolean(actions && maintenanceSlot && actions.parentElement === maintenanceSlot),
                focusNotBody: document.activeElement !== document.body,
                focusOnSummary: document.activeElement === summary,
                privacyRemoteHostKept: guideLead.includes('另一台电脑'),
                privacyNoNearbyVoices: !guideLead.includes('附近其他声音'),
            };
        }"""
    )
    assert focus_and_privacy == {
        "detailsCollapsed": True,
        "actionsInMaintenance": True,
        "focusNotBody": True,
        "focusOnSummary": True,
        "privacyRemoteHostKept": True,
        "privacyNoNearbyVoices": True,
    }


@pytest.mark.frontend
def test_voice_clone_import_table_no_overflow_single_line_seg_star_radio_and_dark_placeholder(
    page: Page,
) -> None:
    """Verify PR #4629 /voice_clone fixes:
    1) Import modal table has zero horizontal scroll and visible status column header at 700x750
       in en, ja, and ru (plus star radio mark and monospace letter-spacing: 0).
    2) .nk-seg segmented controls stay on a single line in ja and ru at 700x750 and 1180x820.
    3) Import modal search input placeholder keeps >= 4.5 contrast in dark theme."""
    dense_remote_voices = {
        "success": True,
        "provider": "cosyvoice",
        "voices": [
            {
                "voice_id": "cosyvoice-v2-demo-01",
                "name": "晴空星语示例音色0",
                "created_at": "2026-11-13T13:13:21Z",
                "status": "ready",
                "imported": False,
            },
            {
                "voice_id": "cosyvoice-v2-stellar-very-long-identifier-001",
                "name": "晴空星语示例音色1",
                "created_at": "2026-11-13T13:13:21Z",
                "status": "processing",
                "imported": True,
            },
            *[
                {
                    "voice_id": f"cosyvoice-v2-stellar-very-long-identifier-00{i}",
                    "name": f"晴空星语示例音色{i}",
                    "created_at": "2026-11-13T13:13:21Z",
                    "status": "ready",
                    "imported": False,
                }
                for i in range(2, 6)
            ],
        ],
        "next_cursor": "cursor-next",
    }

    _mount_page(page, "voice_clone", theme="light", viewport=(700, 750))
    page.unroute("**/api/characters/remote_voices")
    page.route(
        "**/api/characters/remote_voices*",
        lambda r: r.fulfill(
            status=200,
            content_type="application/json; charset=utf-8",
            body=json.dumps(dense_remote_voices, ensure_ascii=False),
        ),
    )

    # Part 1: 700x750 import table zero horizontal overflow + visible status header across en, ja, ru
    for lang in ("en", "ja", "ru"):
        page.evaluate(
            "(lng) => window.changeLanguage ? window.changeLanguage(lng) : (window.i18next && window.i18next.changeLanguage(lng))",
            lang,
        )
        page.wait_for_function("(lng) => document.documentElement.lang === lng || (window.i18next && window.i18next.language === lng)", arg=lang, timeout=5000)
        page.wait_for_timeout(100)
        page.evaluate("() => window.RemoteVoiceManager.openImport()")
        page.wait_for_selector(".remote-voice-table tbody tr", timeout=5000)
        page.wait_for_function(
            "() => document.querySelector('.remote-voice-dialog')?.getAttribute('aria-busy') === 'false'",
            timeout=5000,
        )
        table_audit = page.evaluate(
            """() => {
                const wrap = document.querySelector('.remote-voice-table-scroll');
                const wrapRect = wrap.getBoundingClientRect();
                const ths = Array.from(document.querySelectorAll('.remote-voice-table thead th'));
                const lastTh = ths[ths.length - 1];
                const lastThRect = lastTh.getBoundingClientRect();
                const firstRadio = document.querySelector('.remote-voice-table tbody input[type="radio"]');
                firstRadio.checked = true;
                const radioCs = getComputedStyle(firstRadio);
                const radioAfter = getComputedStyle(firstRadio, '::after');
                const starMask = (radioAfter.maskImage && radioAfter.maskImage !== 'none')
                    || (radioAfter.webkitMaskImage && radioAfter.webkitMaskImage !== 'none');
                const remoteId = document.querySelector('.remote-voice-id');
                const idCells = Array.from(document.querySelectorAll('.remote-voice-table tbody td.remote-voice-id'));
                const commonIdCell = idCells[0];
                const commonHead = commonIdCell && commonIdCell.querySelector('.remote-voice-id-head');
                const longIdCell = idCells[1];
                const longTail = longIdCell && longIdCell.querySelector('.remote-voice-id-tail');
                const longCellRect = longIdCell ? longIdCell.getBoundingClientRect() : null;
                const longTailRect = longTail ? longTail.getBoundingClientRect() : null;
                const statusTexts = Array.from(document.querySelectorAll('.remote-voice-table tbody .remote-voice-status-text'));
                const maxStatusHeight = statusTexts.reduce(
                    (acc, node) => Math.max(acc, Math.round(node.getBoundingClientRect().height)),
                    0,
                );
                const cardVoiceId = document.querySelector('.voice-id');
                const moreBtn = document.querySelector('.remote-voice-more');
                return {
                    scrollWidth: wrap.scrollWidth,
                    clientWidth: wrap.clientWidth,
                    lastThRight: lastThRect.right,
                    wrapRight: wrapRect.right,
                    radioLit: radioCs.backgroundImage.includes('linear-gradient'),
                    radioStarMask: Boolean(starMask),
                    remoteIdTrack: remoteId ? getComputedStyle(remoteId).letterSpacing : '0px',
                    cardVoiceIdTrack: cardVoiceId ? getComputedStyle(cardVoiceId).letterSpacing : '0px',
                    moreIsSecondary: Boolean(moreBtn && moreBtn.classList.contains('nk-btn--secondary')),
                    commonIdUntruncated: Boolean(
                        commonIdCell
                        && commonIdCell.textContent === 'cosyvoice-v2-demo-01'
                        && (!commonHead || commonHead.scrollWidth <= commonHead.clientWidth + 1)
                    ),
                    longIdKeepsTail: Boolean(
                        longIdCell
                        && longIdCell.title === 'cosyvoice-v2-stellar-very-long-identifier-001'
                        && longTail
                        && longTail.textContent.includes('001')
                        && longTailRect && longTailRect.width > 0
                        && longCellRect && longTailRect.right <= longCellRect.right + 1
                    ),
                    maxStatusHeight,
                };
            }"""
        )
        assert table_audit["scrollWidth"] <= table_audit["clientWidth"] + 1, (
            f"Import table overflowed horizontally at 700x750 in {lang}: {table_audit}"
        )
        assert table_audit["lastThRight"] <= table_audit["wrapRight"] + 1, (
            f"Status column header clipped at 700x750 in {lang}: {table_audit}"
        )
        assert table_audit["radioLit"] is True and table_audit["radioStarMask"] is True, table_audit
        assert table_audit["remoteIdTrack"] in ("0px", "normal")
        assert table_audit["cardVoiceIdTrack"] in ("0px", "normal")
        assert table_audit["moreIsSecondary"] is True
        assert table_audit["commonIdUntruncated"] is True, f"Common Voice ID truncated in {lang}: {table_audit}"
        assert table_audit["longIdKeepsTail"] is True, f"Long Voice ID did not keep tail in {lang}: {table_audit}"
        assert table_audit["maxStatusHeight"] <= 46, f"Status cell wrapped past 2 lines in {lang}: {table_audit}"
        page.evaluate("() => window.RemoteVoiceManager.close()")

    # Part 2: .nk-seg keeps generous width in zh-CN (>= 240px) and stays strictly single-line
    # and aligned across zh-CN, ja, and ru at 700x750 and 1180x820.
    for width, height in ((700, 750), (1180, 820)):
        page.set_viewport_size({"width": width, "height": height})
        for lang in ("zh-CN", "ja", "ru"):
            page.evaluate(
                "(lng) => window.changeLanguage ? window.changeLanguage(lng) : (window.i18next && window.i18next.changeLanguage(lng))",
                lang,
            )
            page.wait_for_timeout(120)
            seg_audit = page.evaluate(
                """() => {
                    const segs = Array.from(document.querySelectorAll('.clone-method-toggle.nk-seg'));
                    const [source, method] = segs.map(s => s.getBoundingClientRect());
                    return {
                        alignedAcrossGrid: segs.length === 2 && method.top >= source.bottom
                            && Math.abs((source.left + source.right - method.left - method.right) / 2) <= 2,
                        items: segs.map((seg) => {
                            const rect = seg.getBoundingClientRect();
                            const btns = Array.from(seg.querySelectorAll('button')).filter((b) => !b.hidden && b.getBoundingClientRect().width > 0);
                            const tops = btns.map((b) => Math.round(b.getBoundingClientRect().top));
                            const heights = btns.map((b) => Math.round(b.getBoundingClientRect().height));
                            return {
                                width: Math.round(rect.width),
                                count: btns.length,
                                sameRow: tops.length > 0 && Math.max(...tops) - Math.min(...tops) <= 2,
                                singleLineHeight: heights.every((h) => h <= 42),
                                noOverflow: seg.scrollWidth <= seg.clientWidth + 2,
                            };
                        }),
                    };
                }"""
            )
            assert len(seg_audit["items"]) >= 2
            assert seg_audit["alignedAcrossGrid"] is True, f".nk-seg misaligned in {lang} at {width}x{height}: {seg_audit}"
            for entry in seg_audit["items"]:
                assert entry["sameRow"] is True, f".nk-seg wrapped to 2 lines in {lang} at {width}x{height}: {entry}"
                assert entry["singleLineHeight"] is True, f".nk-seg button text wrapped in {lang} at {width}x{height}: {entry}"
                assert entry["noOverflow"] is True, f".nk-seg overflowed in {lang} at {width}x{height}: {entry}"
                if lang == "zh-CN":
                    assert entry["width"] >= 240, f"zh-CN .nk-seg too narrow at {width}x{height}: {entry}"

    # Part 3: Dark-theme import search placeholder contrast >= 4.5
    _mount_page(page, "voice_clone", theme="dark", viewport=(700, 750))
    page.evaluate("() => window.RemoteVoiceManager.openImport()")
    page.wait_for_selector(".remote-voice-toolbar input[type='search']", timeout=5000)
    placeholder_contrast = page.evaluate(
        """() => {
            const parseRgba = (str) => {
                const m = /^rgba?\\(([^)]+)\\)$/.exec(str);
                if (m) {
                    const p = m[1].split(/[,/\\s]+/).filter(Boolean).map(Number);
                    return [p[0], p[1], p[2], p.length > 3 ? p[3] : 1];
                }
                const s = /^color\\(srgb\\s+([^)]+)\\)$/.exec(str);
                if (s) {
                    const p = s[1].split(/[/\\s]+/).filter(Boolean).map(Number);
                    return [p[0] * 255, p[1] * 255, p[2] * 255, p.length > 3 ? p[3] : 1];
                }
                return null;
            };
            const over = (bot, top) => {
                const a = top[3];
                return [0, 1, 2].map((i) => top[i] * a + bot[i] * (1 - a)).concat(1);
            };
            const lum = (c) => {
                const [r, g, b] = c.slice(0, 3).map((v) => {
                    const u = v / 255;
                    return u <= 0.03928 ? u / 12.92 : Math.pow((u + 0.055) / 1.055, 2.4);
                });
                return 0.2126 * r + 0.7152 * g + 0.0722 * b;
            };
            const contrast = (a, b) => {
                const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x);
                return (hi + 0.05) / (lo + 0.05);
            };
            const input = document.querySelector('.remote-voice-toolbar input[type="search"]');
            const ph = getComputedStyle(input, '::placeholder');
            const dialogBg = parseRgba(getComputedStyle(document.querySelector('.remote-voice-dialog')).backgroundColor) || [23, 22, 59, 1];
            const inputBgRaw = parseRgba(getComputedStyle(input).backgroundColor) || [0, 0, 0, 0];
            const inputBg = over([23, 22, 59, 1], over(dialogBg, inputBgRaw));
            const phRaw = parseRgba(ph.color);
            const phAlpha = (phRaw ? phRaw[3] : 1) * parseFloat(ph.opacity || '1');
            const phFg = over(inputBg, [phRaw[0], phRaw[1], phRaw[2], phAlpha]);
            return Math.round(contrast(phFg, inputBg) * 100) / 100;
        }"""
    )
    assert placeholder_contrast >= 4.5, f"Dark search placeholder contrast too low: {placeholder_contrast}"
    page.evaluate("() => window.RemoteVoiceManager.close()")


def _open_api_key_screen(page: Page, view: str) -> None:
    page.evaluate("(view) => window.nekoAiServiceHome.show(view, { instant: true })", view)
    page.wait_for_selector(f'#ai-main[data-view="{view}"]', timeout=5000)
    page.wait_for_timeout(120)


@pytest.mark.frontend
@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("view", ["key", "plans", "advanced"])
def test_api_key_inner_screens_follow_stellar_typography_and_theme_tokens(page: Page, theme: str, view: str) -> None:
    """The screens behind the home screen hold the existing form; they follow the same tokens."""
    _mount_page(page, "api_key", theme=theme, viewport=(1240, 940), api_key_api=_api_key_page_api(custom=True))
    _open_api_key_screen(page, view)
    if view == "advanced":
        page.click("#key-book-toggle-btn")
        page.click("#custom-api-toggle-btn")
        page.evaluate("() => toggleModelConfig('conversation')")
        page.wait_for_selector("#conversation-model-content.expanded", timeout=5000)
        page.wait_for_timeout(450)
    result = _audit_typography_and_theme(page, theme=theme, title_selector=PAGE_SPECS["api_key"]["title_selector"])
    assert result["bodyFontMatches"] is True
    assert result["maxWeight"] <= 500
    assert result["fontIssues"] == []
    assert result["colorIssues"] == []


@pytest.mark.frontend
def test_api_key_home_reports_only_what_is_known(page: Page) -> None:
    """Free line: the seal is lit and the status says no key is needed, not that it works.
    A saved key that was never tested: the seal is not lit and the status says so."""
    _mount_page(page, "api_key", viewport=(1240, 940))
    free = page.evaluate(
        """() => ({
            kind: document.querySelector('.nk-statepill').dataset.kind,
            status: document.querySelector('.nk-statepill__status').dataset.kind,
            statusKey: document.querySelector('.nk-statepill__status > span:last-child').dataset.i18n,
            current: document.querySelector('.nk-plancard[aria-current="true"]')?.id,
            saveVisible: getComputedStyle(document.querySelector('.ai-savebar')).display !== 'none',
            visibleBlocks: Array.from(document.querySelectorAll('#ai-main > *')).filter((el) => el.getClientRects().length).length,
        })"""
    )
    assert free == {
        "kind": "ok", "status": "", "statusKey": "api.ai.status.free", "current": "ai-plan-free",
        "saveVisible": False, "visibleBlocks": 1,
    }

    _mount_page(page, "api_key", viewport=(1240, 940), api_key_api=_api_key_page_api(own_key=True))
    saved = page.evaluate(
        """() => ({
            kind: document.querySelector('.nk-statepill').dataset.kind,
            statusKey: document.querySelector('.nk-statepill__status > span:last-child').dataset.i18n,
            current: document.querySelector('.nk-plancard[aria-current="true"]')?.id,
        })"""
    )
    assert saved == {"kind": "idle", "statusKey": "api.ai.status.saved", "current": "ai-plan-own"}
    # A saved key comes back masked and cannot be tested from the page: say so instead of pretending.
    page.click("#ai-state-action")
    page.wait_for_timeout(200)
    after = page.evaluate(
        """() => ({
            kind: document.querySelector('.nk-statepill').dataset.kind,
            say: document.querySelector('.nk-guide__say').dataset.i18n,
        })"""
    )
    assert after == {"kind": "idle", "say": "api.ai.say.masked"}

    def pill_now():
        return page.evaluate(
            """() => ({
                kind: document.querySelector('.nk-statepill').dataset.kind,
                statusKey: document.querySelector('.nk-statepill__status > span:last-child').dataset.i18n,
                action: document.querySelector('#ai-state-action span')?.dataset.i18n,
            })"""
        )

    # A fresh install: a provider is picked and its key is empty. Say a key is missing.
    _mount_page(page, "api_key", viewport=(1240, 940), api_key_api=_api_key_page_api(key_missing=True))
    assert pill_now() == {"kind": "wait", "statusKey": "api.ai.status.missing", "action": "api.ai.action.fillKey"}
    page.click("#ai-state-action")
    page.wait_for_selector('#ai-main[data-view="key"]', timeout=5000)
    assert page.evaluate("() => document.activeElement && document.activeElement.id") == "apiKeyInput"

    # Both main providers free and per-feature models on: a feature may talk to somewhere else,
    # so the page neither claims "no key needed" nor lights the seal.
    free_custom = _api_key_page_api(custom=True)
    free_custom["/api/config/core_api"].update(coreApi="free", effectiveCoreApi="free", assistApi="free", api_key="free-access")
    _mount_page(page, "api_key", viewport=(1240, 940), api_key_api=free_custom)
    assert pill_now() == {"kind": "idle", "statusKey": "api.ai.status.custom", "action": "api.ai.action.look"}
    sign = "() => window.nekoAiServiceHome.getState().icon"
    assert page.evaluate(sign) == "key", "a tick would say it works"

    # A subscription that has taken over a feature is the same kind of "somewhere else".
    def with_subscription(**config) -> dict:
        api = _api_key_page_api(subscriptions=True)
        api["/api/config/core_api"].update(config)
        answer = api["/api/config/subscriptions"]
        plan = answer["plans"][0]["id"]
        answer["state"]["plans"][plan]["enabled"] = True
        answer["tiers"]["conversation"] = {"assigned_to": plan, "claimed_by": plan, "effective": plan, "own_setting": False}
        return api

    subscribed = {"kind": "idle", "statusKey": "api.ai.status.subscription", "action": "api.ai.action.look"}
    _mount_page(page, "api_key", viewport=(1240, 940), api_key_api=with_subscription())
    assert pill_now() == subscribed
    assert page.evaluate(sign) == "ticket"
    page.click("#ai-state-action")
    page.wait_for_selector('#ai-main[data-view="plans"]', timeout=5000)
    # The general key may be empty on purpose then; voice never runs on a subscription, so its key still counts.
    _mount_page(page, "api_key", viewport=(1240, 940), api_key_api=with_subscription(assistApi="qwen", assistApiKeyQwen=""))
    assert pill_now() == subscribed
    _mount_page(page, "api_key", viewport=(1240, 940), api_key_api=with_subscription(api_key="", coreApi="qwen", effectiveCoreApi="qwen", assistApiKeyQwen=""))
    assert pill_now()["statusKey"] == "api.ai.status.missing"

    # With per-feature models switched on, an empty main key can be a complete setup:
    # the page cannot tell, so it does not claim a key is missing.
    _mount_page(page, "api_key", viewport=(1240, 940), api_key_api=_api_key_page_api(custom=True, key_missing=True))
    assert pill_now() == {"kind": "idle", "statusKey": "api.ai.status.custom", "action": "api.ai.action.look"}
    page.click("#ai-state-action")
    page.wait_for_selector('#ai-main[data-view="advanced"]', timeout=5000)


@pytest.mark.frontend
def test_api_key_screens_switch_without_touching_the_form_and_track_unsaved_edits(page: Page) -> None:
    posts: list[str] = []
    page.on("request", lambda request: posts.append(request.url) if request.method != "GET" and "/api/config/" in request.url else None)
    _mount_page(page, "api_key", viewport=(1240, 940), api_key_api=_api_key_page_api(own_key=True))
    before = page.evaluate("() => [document.getElementById('coreApiSelect').value, document.getElementById('assistApiSelect').value]")

    page.click("#ai-plan-free")
    page.wait_for_selector('#ai-main[data-view="key"]', timeout=5000)
    # A plan card is an entry: it opens the screen and never picks a provider for the user.
    assert page.evaluate("() => [document.getElementById('coreApiSelect').value, document.getElementById('assistApiSelect').value]") == before
    assert page.evaluate("() => document.body.dataset.aiDirty") == "false"
    assert page.is_visible("#save-settings-btn")

    # An edit that is not saved keeps the save bar on the home screen and is called out there.
    page.click("#apiKeyInput")
    page.keyboard.type("sk-demo-0000-not-a-real-key")
    assert page.evaluate("() => document.body.dataset.aiDirty") == "true"
    page.click("#ai-back")
    page.wait_for_selector('#ai-main[data-view="home"]', timeout=5000)
    assert page.is_visible("#save-settings-btn")
    assert page.evaluate("() => document.querySelector('.nk-statepill__status > span:last-child').dataset.i18n") == "api.ai.status.dirty"

    # Key-book deep links live on the advanced screen and still open the book.
    page.evaluate("() => expandAndScrollToKeyBook()")
    page.wait_for_selector('#ai-main[data-view="advanced"]', timeout=5000)
    assert page.evaluate("() => document.getElementById('key-book-options').style.display") == "block"
    # ...except the MiMo Token Plan key, which sits beside the general provider on the key screen.
    page.evaluate("() => expandAndScrollToKeyBook({ providerKey: MIMO_TOKEN_PLAN_PROVIDER_KEY, instant: true })")
    page.wait_for_selector('#ai-main[data-view="key"]', timeout=5000)
    page.evaluate("() => expandAndScrollToKeyBook({ providerKey: 'qwen', instant: true })")
    page.wait_for_selector('#ai-main[data-view="advanced"]', timeout=5000)
    assert page.evaluate("() => document.activeElement && document.activeElement.id") == "keyBookInput_qwen"
    assert posts == []


@pytest.mark.frontend
def test_api_key_open_model_card_lights_its_header_but_nested_cards_stay_plain(page: Page) -> None:
    _mount_page(page, "api_key", viewport=(1240, 940), api_key_api=_api_key_page_api(custom=True))
    _open_api_key_screen(page, "advanced")
    page.click("#custom-api-toggle-btn")
    page.evaluate("() => { toggleModelConfig('game'); toggleModelConfig('game-main'); }")
    page.wait_for_selector("#game-main-model-content.expanded", timeout=5000)
    page.wait_for_timeout(500)
    looks = page.evaluate(
        """() => {
            const header = (id) => getComputedStyle(document.getElementById(id).previousElementSibling);
            const probe = document.createElement('i');
            probe.style.cssText = 'position:absolute;border:1px solid var(--nk-primary)';
            document.body.appendChild(probe);
            const primary = getComputedStyle(probe).borderTopColor;
            probe.remove();
            return {
                primary,
                outerBorder: header('game-model-content').borderTopColor,
                outerShadow: header('game-model-content').boxShadow,
                nestedBorder: header('game-main-model-content').borderTopColor,
                nestedShadow: header('game-main-model-content').boxShadow,
            };
        }"""
    )
    assert looks["outerBorder"] == looks["primary"] and looks["outerShadow"] != "none"
    assert looks["nestedShadow"] == "none" and looks["nestedBorder"] != looks["primary"]


@pytest.mark.frontend
@pytest.mark.parametrize("viewport", [(1440, 900), (1240, 940), (1000, 700), (720, 560)])
def test_api_key_home_keeps_clear_of_the_guide_and_fits_the_window(page: Page, viewport: tuple[int, int]) -> None:
    _mount_page(page, "api_key", viewport=viewport, api_key_api=_api_key_page_api(own_key=True))
    box = page.evaluate(
        """() => {
            const rect = (selector) => {
                const el = document.querySelector(selector);
                const r = el && el.getClientRects().length ? el.getBoundingClientRect() : null;
                return r ? { left: r.left, right: r.right, top: r.top, bottom: r.bottom } : null;
            };
            return {
                width: innerWidth, height: innerHeight, pageWidth: document.documentElement.scrollWidth,
                pill: rect('.nk-statepill'), lastCard: rect('#ai-plan-sub'), more: rect('#ai-open-advanced'),
                bubble: rect('.nk-guide__bubble'), pet: rect('.nk-guide__pet'), header: rect('.nk-page-header'),
            };
        }"""
    )
    assert box["pageWidth"] == box["width"]
    assert box["pill"]["right"] <= box["width"] and box["lastCard"]["right"] <= box["width"]
    assert box["more"]["bottom"] <= box["height"] and box["pill"]["top"] >= box["header"]["bottom"]
    if box["pet"] is not None:
        # She stands beside the content, with room between.
        assert box["lastCard"]["right"] + 12 <= min(box["bubble"]["left"], box["pet"]["left"])
        assert box["pill"]["right"] + 12 <= box["bubble"]["left"]
        # The pill and the cards sit centred between the header and the quiet entry.
        above = box["pill"]["top"] - box["header"]["bottom"]
        below = box["more"]["top"] - box["lastCard"]["bottom"]
        assert abs(above - below) <= 2
    else:
        # Small window: only her line is left, below the cards and clear of the quiet entry.
        assert box["bubble"]["top"] >= box["lastCard"]["bottom"]
        assert box["bubble"]["left"] >= box["more"]["right"]


@pytest.mark.frontend
@pytest.mark.parametrize("lang", ["zh-CN", "ru"])
def test_api_key_screen_swap_never_changes_the_scroll_range(page: Page, lang: str) -> None:
    """Swapping screens floats the whole column a few pixels (nk-swap-leaving / nk-swap-enter).

    That drift has to land in the scroll area's own bottom padding. If the column carries
    the padding instead, the scroll range grows by the drift for the length of the animation:
    a screen that fits counts as scrollable for that moment (the floating scrollbar treats
    anything over one pixel as scrollable, and the form script reads the range as well).
    """
    page.emulate_media(reduced_motion="no-preference")
    # Russian has the longest help bubbles: hidden ones must not stretch the range while the column is displaced.
    _mount_page(page, "api_key", viewport=(1240, 940), lang=lang, api_key_api=_api_key_page_api(own_key=True))
    sample = """async (view) => {
        const stage = document.querySelector('.container-content');
        const main = document.getElementById('ai-main');
        const range = () => stage.scrollHeight - stage.clientHeight;
        const drift = () => {
            const match = /^\\S+\\s+(-?[\\d.]+)px/.exec(getComputedStyle(main).translate);
            return match ? Math.abs(parseFloat(match[1])) : 0;
        };
        const before = range();
        let whileLeaving = before, whileEntering = 0, moved = 0, swapped = false;
        window.nekoAiServiceHome.show(view);
        const start = performance.now();
        while (performance.now() - start < 1500) {
            await new Promise(resolve => requestAnimationFrame(resolve));
            moved = Math.max(moved, drift());
            if (main.dataset.view === view) {
                swapped = true;
                whileEntering = Math.max(whileEntering, range());
            } else {
                whileLeaving = Math.max(whileLeaving, range());
            }
        }
        return { before, whileLeaving, whileEntering, settled: range(), moved, swapped };
    }"""
    fits = 0
    for view in ("advanced", "key", "home", "plans"):
        result = page.evaluate(sample, view)
        assert result["swapped"] is True, (view, result)
        # The column really drifted, so the two checks below are not vacuous.
        assert result["moved"] >= 1, (view, result)
        assert result["whileLeaving"] == result["before"], (view, result)
        assert result["whileEntering"] == result["settled"], (view, result)
        fits += result["settled"] == 0
    # At least one of the screens fits the window: that is the case a stray range would turn scrollable.
    assert fits >= 1


_API_KEY_FORM_LAYOUT = """() => {
    const box = (el) => {
        if (!el || !el.getClientRects().length) return null;
        const r = el.getBoundingClientRect();
        return { left: r.left, right: r.right, top: r.top, bottom: r.bottom };
    };
    const stage = document.querySelector('.container-content');
    const keyInput = document.getElementById('apiKeyInput');
    const action = document.querySelector('.nk-guide__action');
    const steps = document.getElementById('ai-host-steps');
    const cards = [...document.querySelectorAll('#ai-main > .api-key-info')];
    return {
        scrollRange: stage.scrollHeight - stage.clientHeight,
        clip: stage.getAttribute('data-ai-clip'),
        stage: box(stage),
        head: box(document.getElementById('ai-screenhead')),
        lastCard: box(cards[cards.length - 1]),
        coreSelect: box(document.getElementById('coreApiSelect-dropdown-trigger')),
        coreKey: box(keyInput),
        coreLight: box(keyInput.closest('.connectivity-input-row').querySelector('.connectivity-light')),
        coreTest: box(keyInput.closest('.connectivity-input-row').querySelector('.connectivity-mini-test-btn')),
        assistSelect: box(document.getElementById('assistApiSelect-dropdown-trigger')),
        assistKey: box(document.getElementById('assistApiKeyInput')),
        keyLabel: box(document.querySelector('label[for="apiKeyInput"]')),
        keyHow: box(document.getElementById('api-quick-start-button')),
        hostRow: box(document.getElementById('bailianWorkspaceRow')),
        hostInput: box(document.getElementById('bailianWorkspaceIdInput')),
        hostHint: box(document.getElementById('bailianWorkspaceIdHint')),
        hostHow: box(document.getElementById('ai-host-how')),
        hostHowExpanded: document.getElementById('ai-host-how').getAttribute('aria-expanded'),
        steps: steps.hidden ? null : box(steps),
        say: document.querySelector('.nk-guide__say').dataset.i18n,
        action: action && !action.hidden && action.getClientRects().length ? action.dataset.i18n : null,
        placeholderFont: getComputedStyle(keyInput, '::placeholder').fontFamily === getComputedStyle(document.body).fontFamily,
        keyFontIsMono: getComputedStyle(keyInput).fontFamily !== getComputedStyle(document.body).fontFamily,
    };
}"""


@pytest.mark.parametrize(("height", "opens_up"), [(940, False), (700, True)], ids=["default-window", "low-window"])
def test_api_key_provider_menu_stays_inside_the_scroll_area(page: Page, height: int, opens_up: bool) -> None:
    """The long general-model list opens inside the visible area instead of being cut at its edge.

    It takes the room below the field and scrolls in itself; in a low window it opens upwards.
    Opening it never gives the page something more to scroll.
    """
    _mount_page(page, "api_key", viewport=(1240, height), api_key_api=_api_key_page_api(key_missing=True))
    page.click("#ai-home-state .nk-statepill__action .nk-btn")
    page.wait_for_selector('#ai-main[data-view="key"]', timeout=5000)
    page.wait_for_timeout(700)
    measure = """() => {
        const stage = document.querySelector('.ai-stage'), wrapper = document.querySelector('#assistApiSelect').closest('.api-provider-dropdown');
        const box = (el) => { const r = el.getBoundingClientRect(); return { top: r.top, bottom: r.bottom, height: r.height }; };
        const list = wrapper.querySelector('.api-provider-dropdown-menu-scroll');
        return { stage: box(stage), range: stage.scrollHeight - stage.clientHeight, field: box(wrapper),
                 menu: box(wrapper.querySelector('.api-provider-dropdown-menu')), listScrolls: list.scrollHeight > list.clientHeight,
                 // How much of the last visible row shows, 0 to 1: a list cut between two rows looks complete.
                 lastRowShown: (() => {
                     const edge = list.getBoundingClientRect().bottom;
                     const row = [...list.children].map((el) => el.getBoundingClientRect()).find((r) => r.top < edge && r.bottom > edge);
                     return row ? (edge - row.top) / row.height : 0;
                 })(),
                 options: list.children.length, up: wrapper.classList.contains('opens-up') };
    }"""
    before = page.evaluate(measure)
    page.click("#assistApiSelect-dropdown-trigger")
    page.wait_for_timeout(200)
    opened = page.evaluate(measure)
    assert opened["options"] > 12 and opened["listScrolls"] is True, opened
    assert opened["menu"]["height"] >= 150, opened
    assert 0.3 <= opened["lastRowShown"] <= 0.7, opened
    assert opened["stage"]["top"] <= opened["menu"]["top"] and opened["menu"]["bottom"] <= opened["stage"]["bottom"], opened
    assert opened["range"] == before["range"], (before, opened)
    assert opened["up"] is opens_up, opened
    if opens_up:
        assert opened["menu"]["bottom"] <= opened["field"]["top"], opened
    else:
        assert opened["menu"]["top"] >= opened["field"]["bottom"], opened


@pytest.mark.frontend
def test_api_key_form_fits_the_default_window_and_she_leads_to_the_key_guide(page: Page) -> None:
    """A newcomer with no key: the whole form, Host included, is on screen, and the way to a key is offered twice.

    Provider and key share a row so that the default window needs no scrolling. The entry to
    the quick-start dialog is a link in the label row of the key field, and while no key is
    saved she offers the same thing as a button in her bubble.
    """
    _mount_page(page, "api_key", viewport=(1240, 940), api_key_api=_api_key_page_api(key_missing=True))
    page.click("#ai-home-state .nk-statepill__action .nk-btn")
    page.wait_for_selector('#ai-main[data-view="key"]', timeout=5000)
    page.wait_for_timeout(700)
    form = page.evaluate(_API_KEY_FORM_LAYOUT)

    # Nothing to scroll, so neither edge fades; the last card ends inside the visible area.
    assert form["scrollRange"] <= 1 and form["clip"] == "", form
    assert form["lastCard"]["bottom"] <= form["stage"]["bottom"], form
    assert form["hostRow"] and form["hostRow"]["bottom"] <= form["stage"]["bottom"], form
    assert form["hostInput"]["top"] >= form["stage"]["top"], form
    # Back and title sit above the scroll area, not in it.
    assert form["head"] and form["head"]["bottom"] <= form["stage"]["top"], form
    # Provider on the left, its key on the right, both controls on one line.
    for select, key in ((form["coreSelect"], form["coreKey"]), (form["assistSelect"], form["assistKey"])):
        assert abs(select["top"] - key["top"]) <= 1 and abs(select["bottom"] - key["bottom"]) <= 1, form
        assert select["right"] < key["left"], form
    # The two cards line up with each other.
    assert abs(form["coreSelect"]["left"] - form["assistSelect"]["left"]) <= 1, form
    assert abs(form["coreKey"]["left"] - form["assistKey"]["left"]) <= 1, form
    # The status light sits inside the key input, so the input starts where its label starts.
    light, key = form["coreLight"], form["coreKey"]
    assert key["left"] < light["left"] and light["right"] < key["right"] and key["top"] < light["top"] and light["bottom"] < key["bottom"], form
    assert abs(form["keyLabel"]["left"] - key["left"]) <= 1, form
    # A placeholder is a sentence in the interface font; only a typed key is monospaced.
    assert form["placeholderFont"] is True and form["keyFontIsMono"] is True, form
    # The guide entry: in the label row, at its right end, above the test button.
    how = form["keyHow"]
    assert how["bottom"] <= key["top"] and how["left"] > form["keyLabel"]["right"], form
    assert abs(how["right"] - form["coreTest"]["right"]) <= 8, form
    assert form["hostHow"]["bottom"] <= form["hostInput"]["top"], form
    assert abs(form["hostHow"]["right"] - form["hostInput"]["right"]) <= 8, form

    # She leads: one sentence and one button, which opens the same quick-start dialog.
    assert form["say"] == "api.ai.say.keyMissing" and form["action"] == "api.ai.how.key", form
    page.click(".nk-guide__action")
    page.wait_for_selector("#api-quick-start-dialog[open]", timeout=5000)
    page.keyboard.press("Escape")
    page.wait_for_selector("#api-quick-start-dialog:not([open])", state="attached", timeout=5000)
    page.click("#api-quick-start-button")
    page.wait_for_selector("#api-quick-start-dialog[open]", timeout=5000)
    page.keyboard.press("Escape")
    page.wait_for_selector("#api-quick-start-dialog:not([open])", state="attached", timeout=5000)

    # The Host entry folds its steps in and out under the Host input and its one-line hint.
    assert form["steps"] is None and form["hostHowExpanded"] == "false", form
    page.click("#ai-host-how")
    opened = page.evaluate(_API_KEY_FORM_LAYOUT)
    assert opened["hostHowExpanded"] == "true", opened
    assert opened["hostInput"]["bottom"] <= opened["hostHint"]["top"] and opened["hostHint"]["bottom"] <= opened["steps"]["top"], opened
    page.click("#ai-host-how")
    assert page.evaluate(_API_KEY_FORM_LAYOUT)["steps"] is None


@pytest.mark.frontend
@pytest.mark.parametrize("lang", ["zh-CN", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"])
def test_api_key_form_fits_the_default_window_in_every_language(page: Page, lang: str) -> None:
    """Both cards, down to the bottom edge of the second one, are on screen at 1240x940 in all eight languages."""
    _mount_page(page, "api_key", viewport=(1240, 940), lang=lang, api_key_api=_api_key_page_api(key_missing=True))
    page.click("#ai-home-state .nk-statepill__action .nk-btn")
    page.wait_for_selector('#ai-main[data-view="key"]', timeout=5000)
    page.wait_for_timeout(700)
    assert page.evaluate("() => document.documentElement.lang || localStorage.getItem('i18nextLng')").lower().startswith(lang.lower()[:2])
    form = page.evaluate(_API_KEY_FORM_LAYOUT)
    assert form["scrollRange"] <= 1 and form["clip"] == "", (lang, form)
    assert form["lastCard"]["bottom"] <= form["stage"]["bottom"], (lang, form)
    assert form["hostRow"] and form["hostHint"]["bottom"] <= form["lastCard"]["bottom"], (lang, form)


@pytest.mark.frontend
def test_api_key_saved_key_makes_her_lead_to_the_host_instead(page: Page) -> None:
    _mount_page(page, "api_key", viewport=(1240, 940), api_key_api=_api_key_page_api(own_key=True))
    _open_api_key_screen(page, "key")
    page.wait_for_timeout(300)
    saved = page.evaluate(_API_KEY_FORM_LAYOUT)
    # The key is there; what is still empty is the Host, so that is what she offers.
    assert saved["say"] == "api.ai.say.hostEmpty" and saved["action"] == "api.ai.how.host", saved
    assert saved["keyHow"] is not None, "the key guide stays reachable from its label row"
    page.click(".nk-guide__action")
    page.wait_for_timeout(450)
    led = page.evaluate(_API_KEY_FORM_LAYOUT)
    assert led["hostHowExpanded"] == "true" and led["steps"] is not None, led
    # With the steps open she stops repeating the offer: a different line, no button.
    assert led["say"] == "api.ai.say.hostOpen" and led["action"] is None, led
    # The whole Host field is brought into view, clear of an edge that fades.
    assert led["hostRow"]["bottom"] <= led["stage"]["bottom"], led
    if "down" in (led["clip"] or ""):
        assert led["hostRow"]["bottom"] <= led["stage"]["bottom"] - 28, led

    # Once the Host holds something she goes back to her plain line; cleared, the open steps speak again.
    page.click("#bailianWorkspaceIdInput")
    page.keyboard.type("ws-demo0000.cn-beijing.maas.aliyuncs.com")
    filled = page.evaluate(_API_KEY_FORM_LAYOUT)
    assert filled["say"] == "api.ai.say.key" and filled["action"] is None, filled
    page.keyboard.press("Control+A")
    page.keyboard.press("Delete")
    assert page.evaluate(_API_KEY_FORM_LAYOUT)["say"] == "api.ai.say.hostOpen"
    page.click("#ai-host-how")
    folded = page.evaluate(_API_KEY_FORM_LAYOUT)
    assert folded["steps"] is None and folded["say"] == "api.ai.say.hostEmpty" and folded["action"] == "api.ai.how.host", folded


_API_KEY_EDGES = """() => {
    const stage = document.querySelector('.container-content');
    const head = document.getElementById('ai-screenhead').getBoundingClientRect();
    const style = getComputedStyle(stage);
    const top = document.elementFromPoint(head.left + 40, head.top + head.height / 2);
    return {
        clip: stage.getAttribute('data-ai-clip'),
        up: style.getPropertyValue('--ai-clip-up').trim(),
        down: style.getPropertyValue('--ai-clip-down').trim(),
        masked: /gradient/.test(style.maskImage || style.webkitMaskImage || ''),
        range: stage.scrollHeight - stage.clientHeight,
        scrollTop: stage.scrollTop,
        headTop: Math.round(head.top),
        headShown: head.height > 0 && !!top && !!top.closest('#ai-screenhead'),
        rule: getComputedStyle(document.querySelector('.ai-savebar')).borderTopWidth,
    };
}"""


@pytest.mark.frontend
def test_api_key_screen_head_stays_and_edges_fade_only_where_content_is_cut(page: Page) -> None:
    """In a window too small for the form: back and title never scroll away, and an edge fades only while content is cut there."""
    page.emulate_media(reduced_motion="reduce")
    _mount_page(page, "api_key", viewport=(720, 560), api_key_api=_api_key_page_api(key_missing=True))
    page.click("#ai-home-state .nk-statepill__action .nk-btn")
    page.wait_for_selector('#ai-main[data-view="key"]', timeout=5000)
    page.wait_for_timeout(500)
    at_top = page.evaluate(_API_KEY_EDGES)
    assert at_top["range"] > 100 and at_top["masked"] is True, at_top
    assert at_top["clip"] == "down" and at_top["up"] == "0" and at_top["down"] == "1", at_top
    assert at_top["headShown"] is True and at_top["rule"] == "0px", at_top

    page.evaluate("() => { document.querySelector('.container-content').scrollTop = 80; }")
    page.wait_for_function("() => document.querySelector('.container-content').getAttribute('data-ai-clip') === 'up down'", timeout=5000)
    page.wait_for_timeout(120)
    middle = page.evaluate(_API_KEY_EDGES)
    assert middle["up"] == "1" and middle["down"] == "1", middle
    assert middle["headShown"] is True and middle["headTop"] == at_top["headTop"], (at_top, middle)

    page.evaluate("() => { const stage = document.querySelector('.container-content'); stage.scrollTop = stage.scrollHeight; }")
    page.wait_for_function("() => document.querySelector('.container-content').getAttribute('data-ai-clip') === 'up'", timeout=5000)
    page.wait_for_timeout(120)
    at_end = page.evaluate(_API_KEY_EDGES)
    assert at_end["up"] == "1" and at_end["down"] == "0", at_end
    assert at_end["headShown"] is True and at_end["headTop"] == at_top["headTop"], (at_top, at_end)

    # Scrolled all the way down, the way back is still one click away.
    page.click("#ai-back")
    page.wait_for_selector('#ai-main[data-view="home"]', timeout=5000)
    home = page.evaluate("() => ({ clip: document.querySelector('.container-content').getAttribute('data-ai-clip'), head: document.getElementById('ai-screenhead').getClientRects().length })")
    assert home == {"clip": "", "head": 0}, home


@pytest.mark.frontend
def test_api_key_form_stacks_in_a_narrow_window_and_the_bubble_drops_its_button(page: Page) -> None:
    _mount_page(page, "api_key", viewport=(720, 560), api_key_api=_api_key_page_api(key_missing=True))
    page.click("#ai-home-state .nk-statepill__action .nk-btn")
    page.wait_for_selector('#ai-main[data-view="key"]', timeout=5000)
    page.wait_for_timeout(700)
    form = page.evaluate(_API_KEY_FORM_LAYOUT)
    # One column: the key goes under its provider.
    assert form["coreKey"]["top"] >= form["coreSelect"]["bottom"], form
    assert abs(form["coreKey"]["left"] - form["coreSelect"]["left"]) <= 1, form
    # Only her line is left down here; the entry in the label row is the way in.
    assert form["say"] == "api.ai.say.keyMissing" and form["action"] is None, form
    assert form["keyHow"] is not None


@pytest.mark.frontend
def test_api_key_bubble_breaks_its_line_at_punctuation(page: Page) -> None:
    """Her sentence wraps after the comma, not in the middle of a word."""
    _mount_page(page, "api_key", viewport=(1240, 940), api_key_api=_api_key_page_api(key_missing=True))
    lines = page.evaluate(
        """() => {
            const say = document.querySelector('.nk-guide__say');
            const node = say.firstChild;
            const text = node.textContent;
            const range = document.createRange();
            const tops = [];
            for (let i = 0; i < text.length; i += 1) {
                range.setStart(node, i);
                range.setEnd(node, i + 1);
                const rect = range.getClientRects()[0];
                tops.push(rect ? Math.round(rect.top) : null);
            }
            const out = [];
            let start = 0;
            for (let i = 1; i <= text.length; i += 1) {
                if (i === text.length || (tops[i] !== null && tops[i - 1] !== null && tops[i] !== tops[i - 1])) {
                    out.push(text.slice(start, i));
                    start = i;
                }
            }
            return { key: say.dataset.i18n, lines: out, wordBreak: getComputedStyle(say).wordBreak };
        }"""
    )
    assert lines["key"] == "api.ai.say.missing" and lines["wordBreak"] == "keep-all", lines
    assert len(lines["lines"]) == 2 and lines["lines"][0].rstrip().endswith("，"), lines


@pytest.mark.frontend
def test_api_key_plans_screen_dresses_the_generated_controls_in_library_style(page: Page) -> None:
    """The subscription cards are generated by their own script with native controls; only their look is changed.

    The use-this-plan checkbox becomes the library switch, each feature checkbox gets the
    library paw mark beside it, the native selects lose the system chrome, and the cards are
    first-level cards instead of cards inside a card. A re-render by the script is dressed again.
    """
    _mount_page(page, "api_key", viewport=(1240, 940), api_key_api=_api_key_page_api(own_key=True, subscriptions=True))
    _open_api_key_screen(page, "plans")
    page.wait_for_selector("#subscription-cards .subscription-card", timeout=5000)
    page.wait_for_timeout(300)
    probe = """() => {
        const cards = document.getElementById('subscription-cards');
        const switches = [...cards.querySelectorAll('.subscription-switch > input[type="checkbox"]')];
        const tiers = [...cards.querySelectorAll('.subscription-tier-label > input[type="checkbox"]')];
        const selects = [...cards.querySelectorAll('select')];
        const outer = getComputedStyle(document.getElementById('subscriptions-settings'));
        const card = getComputedStyle(cards.querySelector('.subscription-card'));
        const firstTier = tiers[0];
        return {
            cards: cards.querySelectorAll('.subscription-card').length,
            switches: switches.length, switchesDressed: switches.filter((box) => box.classList.contains('nk-switch')).length,
            tiers: tiers.length,
            tiersDressed: tiers.filter((box) => box.nextElementSibling && box.nextElementSibling.classList.contains('nk-pawmark')).length,
            nativeBoxHidden: firstTier ? getComputedStyle(firstTier).opacity : null,
            markSize: firstTier ? Math.round(firstTier.nextElementSibling.getBoundingClientRect().width) : null,
            selects: selects.length, selectsPlain: selects.filter((select) => getComputedStyle(select).appearance === 'none').length,
            outerBackground: outer.backgroundImage + ' ' + outer.backgroundColor, outerShadow: outer.boxShadow, outerPadding: outer.paddingTop,
            cardShadow: card.boxShadow !== 'none',
        };
    }"""
    dressed = page.evaluate(probe)
    assert dressed["cards"] >= 2 and dressed["switches"] == dressed["cards"], dressed
    assert dressed["switchesDressed"] == dressed["switches"], dressed
    assert dressed["tiers"] >= 4 and dressed["tiersDressed"] == dressed["tiers"], dressed
    assert dressed["nativeBoxHidden"] == "0" and dressed["markSize"] == 20, dressed
    assert dressed["selects"] >= 2 and dressed["selectsPlain"] == dressed["selects"], dressed
    assert dressed["outerBackground"] == "none rgba(0, 0, 0, 0)" and dressed["outerShadow"] == "none" and dressed["outerPadding"] == "0px", dressed
    assert dressed["cardShadow"] is True, dressed

    # The feature checkbox still is the control: clicking its label checks the real input and lights the mark.
    state = page.evaluate(
        """() => {
            const box = document.querySelector('#subscription-cards .subscription-tier-label > input[type="checkbox"]:not(:disabled)');
            const before = box.checked;
            box.closest('label').querySelector('span').click();
            return { before, after: box.checked };
        }"""
    )
    assert state["after"] is (not state["before"]), state

    # The subscription script replaces these nodes whenever it renders; a fresh one is dressed too.
    page.evaluate(
        """() => {
            const label = document.querySelector('#subscription-cards .subscription-tier-label');
            const box = document.createElement('input');
            box.type = 'checkbox';
            const text = document.createElement('span');
            text.textContent = 'demo';
            label.replaceChildren(box, text);
        }"""
    )
    page.wait_for_function(
        "() => { const box = document.querySelector('#subscription-cards .subscription-tier-label > input'); return !!box.nextElementSibling && box.nextElementSibling.classList.contains('nk-pawmark'); }",
        timeout=5000,
    )


@pytest.mark.frontend
def test_api_key_plan_selects_stay_inside_their_card_in_a_narrow_window(page: Page) -> None:
    """A long model name makes the select shrink instead of pushing it out of the card."""
    _mount_page(page, "api_key", viewport=(390, 800), api_key_api=_api_key_page_api(own_key=True, subscriptions=True))
    _open_api_key_screen(page, "plans")
    page.wait_for_selector("#subscription-cards select.subscription-model", timeout=5000)
    outside = page.evaluate(
        """() => [...document.querySelectorAll("#subscription-cards select")].filter((select) => {
            select.add(new Option("kimi-for-coding-highspeed-with-a-long-name", "long", true, true));
            const card = select.closest(".subscription-card");
            const inner = card.getBoundingClientRect().right - parseFloat(getComputedStyle(card).paddingRight);
            return select.getBoundingClientRect().right > inner + 1;
        }).map((select) => select.className + " " + Math.round(select.getBoundingClientRect().right))"""
    )
    assert outside == [], outside


@pytest.mark.frontend
@pytest.mark.parametrize("viewport", [(1240, 940), (720, 560)])
def test_api_key_fill_key_lands_on_the_field_the_general_provider_really_uses(page: Page, viewport: tuple[int, int]) -> None:
    """With the MiMo Token Plan on, the ordinary key field is locked: the missing key goes into the plan's own field."""
    api = _api_key_page_api()
    api["/api/config/core_api"].update(assistApi="mimo", useMimoTokenPlan=True, assistApiKeyMimoTokenPlan="")
    _mount_page(page, "api_key", viewport=viewport, api_key_api=api)
    assert page.evaluate("() => document.querySelector('#ai-state-action span').dataset.i18n") == "api.ai.action.fillKey"
    page.click("#ai-state-action")
    page.wait_for_selector('#ai-main[data-view="key"]', timeout=5000)
    page.wait_for_timeout(700)
    landed = page.evaluate(
        """() => {
            const field = document.activeElement.getBoundingClientRect();
            const stage = document.querySelector('.container-content').getBoundingClientRect();
            return {
                id: document.activeElement.id,
                locked: document.getElementById('assistApiKeyInput').disabled,
                onScreen: field.height > 0 && field.top >= stage.top && field.bottom <= stage.bottom,
            };
        }"""
    )
    assert landed == {"id": "mimoTokenPlanKeyInput", "locked": True, "onScreen": True}, landed


@pytest.mark.frontend
def test_api_key_going_back_returns_the_keyboard_to_where_it_left_the_home_screen(page: Page) -> None:
    _mount_page(page, "api_key", viewport=(1240, 940), api_key_api=_api_key_page_api(key_missing=True))

    def focused() -> str:
        return page.evaluate("() => document.activeElement ? document.activeElement.id : ''")

    for opener, view in (("ai-open-advanced", "advanced"), ("ai-plan-free", "key"), ("ai-plan-sub", "plans"), ("ai-state-action", "key")):
        page.focus(f"#{opener}")
        page.keyboard.press("Enter")
        page.wait_for_selector(f'#ai-main[data-view="{view}"]', timeout=5000)
        page.wait_for_timeout(120)
        page.focus("#ai-back")
        page.keyboard.press("Enter")
        page.wait_for_selector('#ai-main[data-view="home"]', timeout=5000)
        page.wait_for_function("(id) => document.activeElement && document.activeElement.id === id", arg=opener, timeout=5000)

    # A deep link did not start from a control on the home screen: land on the entry of the screen being left.
    page.evaluate("() => { document.activeElement.blur(); expandAndScrollToKeyBook(); }")
    page.wait_for_selector('#ai-main[data-view="advanced"]', timeout=5000)
    page.focus("#ai-back")
    page.keyboard.press("Enter")
    page.wait_for_selector('#ai-main[data-view="home"]', timeout=5000)
    page.wait_for_function("() => document.activeElement && document.activeElement.id === 'ai-open-advanced'", timeout=5000)
    assert focused() == "ai-open-advanced"


@pytest.mark.frontend
def test_api_key_a_provider_picked_with_a_long_press_is_still_an_unsaved_edit(page: Page) -> None:
    _mount_page(page, "api_key", viewport=(1240, 940), api_key_api=_api_key_page_api(own_key=True))
    _open_api_key_screen(page, "key")
    page.click("#assistApiSelect-dropdown-trigger")
    option = page.locator("#assistApiSelect").locator("xpath=ancestor::*[contains(@class,'api-provider-dropdown')][1]").locator('.api-provider-dropdown-option[data-value="openai"]')
    option.scroll_into_view_if_needed()
    option.hover()
    page.mouse.down()
    page.wait_for_timeout(1700)
    page.mouse.up()
    page.wait_for_function("() => document.getElementById('assistApiSelect').value === 'openai'", timeout=5000)
    assert page.evaluate("() => document.body.dataset.aiDirty") == "true"
    page.click("#ai-back")
    page.wait_for_selector('#ai-main[data-view="home"]', timeout=5000)
    assert page.is_visible("#save-settings-btn")


@pytest.mark.frontend
def test_api_key_model_cards_open_from_the_keyboard_and_keep_folded_fields_out_of_the_tab_order(page: Page) -> None:
    _mount_page(page, "api_key", viewport=(1240, 940), api_key_api=_api_key_page_api(custom=True))
    _open_api_key_screen(page, "advanced")
    page.click("#custom-api-toggle-btn")
    page.wait_for_timeout(200)

    def spot() -> dict:
        return page.evaluate(
            """() => {
                const el = document.activeElement;
                const content = el.closest('.model-content');
                return { header: el.matches('.model-header') ? el.getAttribute('aria-controls') : null, inside: content ? content.id : null };
            }"""
        )

    page.focus('.model-header[aria-controls="conversation-model-content"]')
    page.keyboard.press("Tab")
    assert spot() == {"header": "memory-model-content", "inside": None}, spot()

    page.keyboard.press("Enter")
    page.wait_for_selector("#memory-model-content.expanded", timeout=5000)
    page.wait_for_timeout(400)
    page.keyboard.press("Tab")
    assert spot() == {"header": None, "inside": "memory-model-content"}, spot()

    # With the fold still playing: folded and probed in one call, so the animation cannot end in between.
    folding = page.evaluate(
        """() => {
            const content = document.getElementById('memory-model-content');
            const header = content.previousElementSibling;
            const field = content.querySelector('.api-provider-dropdown-trigger');
            field.focus();
            const before = document.activeElement === field;
            header.focus();
            header.click();
            field.focus();
            return { before, playing: content.classList.contains('is-collapsing'), after: document.activeElement === field };
        }"""
    )
    assert folding == {"before": True, "playing": True, "after": False}, folding
    page.wait_for_selector("#memory-model-content:not(.expanded):not(.is-collapsing)", state="attached", timeout=5000)
    page.focus('.model-header[aria-controls="memory-model-content"]')
    page.keyboard.press("Tab")
    assert spot()["inside"] is None and spot()["header"], spot()

    # Every one of the twelve cards and the three nested ones folds the same way.
    folded = page.evaluate(
        """() => Array.from(document.querySelectorAll('.model-content')).map((content) => ({
            id: content.id,
            header: content.previousElementSibling.tagName,
            reachable: Array.from(content.querySelectorAll('input, select, button, a, textarea')).filter((el) => !el.closest('[inert]')).length,
        }))"""
    )
    assert len(folded) >= 15, folded
    assert [item for item in folded if item["header"] != "BUTTON" or item["reachable"]] == []


@pytest.mark.frontend
def test_api_key_help_bubbles_open_from_the_keyboard(page: Page) -> None:
    _mount_page(page, "api_key", viewport=(1240, 940), api_key_api=_api_key_page_api(own_key=True))
    _open_api_key_screen(page, "key")
    page.focus("#ai-back")

    def bubble(index: int) -> dict:
        return page.evaluate(
            """(index) => {
                const tip = document.querySelectorAll('.tooltip-content')[index];
                const icon = document.querySelectorAll('.tooltip-icon')[index];
                const style = getComputedStyle(tip);
                const named = (attr) => document.getElementById(icon.getAttribute(attr));
                const box = tip.getBoundingClientRect();
                const mark = icon.getBoundingClientRect();
                return {
                    clear: box.height > 40 && (box.top >= mark.bottom || box.bottom <= mark.top),
                    shown: style.visibility === 'visible' && Number(style.opacity) > 0.9,
                    focused: document.activeElement === icon,
                    named: !!named('aria-labelledby') && tip.contains(named('aria-describedby')),
                };
            }""",
            index,
        )

    # The helper above leaves the screen still coming in: the bubble must not be placed against a moving parent.
    page.keyboard.press("Tab")
    page.wait_for_timeout(700)
    assert bubble(0) == {"clear": True, "shown": True, "focused": True, "named": True}, bubble(0)
    # The pointer passing by does not close a bubble the keyboard is still on.
    page.hover(".tooltip-icon >> nth=0")
    page.mouse.move(1200, 900)
    page.wait_for_timeout(500)
    assert bubble(0)["shown"] is True and bubble(0)["focused"] is True, bubble(0)
    page.keyboard.press("Tab")
    page.wait_for_timeout(500)
    assert bubble(0)["shown"] is False and bubble(0)["focused"] is False, bubble(0)

    # In a small window the second bubble opens over the screen head. The scroll area fades its own
    # edges with a mask, so a bubble painted inside it would lose whatever sticks out.
    page.set_viewport_size({"width": 720, "height": 560})
    page.evaluate("() => document.getElementById('ai-assist-title').scrollIntoView({ block: 'center' })")
    page.wait_for_timeout(300)
    page.hover(".tooltip-icon >> nth=1")
    page.wait_for_timeout(500)
    over = page.evaluate(
        """() => {
            const tip = document.querySelectorAll('.tooltip-content')[1];
            const box = tip.getBoundingClientRect();
            const head = document.getElementById('ai-screenhead').getBoundingClientRect();
            const hit = (y) => tip.contains(document.elementFromPoint(box.left + box.width / 2, y));
            return { overlapsHead: box.top < head.bottom, onTop: [box.top + 6, box.top + box.height / 2, box.bottom - 6].map(hit), topLayer: tip.matches(':popover-open') };
        }"""
    )
    assert over == {"overlapsHead": True, "onTop": [True, True, True], "topLayer": True}, over
    page.mouse.move(700, 540)
    page.wait_for_timeout(500)
    assert page.evaluate("() => document.querySelectorAll('.tooltip-content:popover-open').length") == 0
    page.set_viewport_size({"width": 1240, "height": 940})
    page.wait_for_timeout(300)

    # With the pointer in the bubble (selecting text, say), losing the focus does not close it.
    page.click(".tooltip-icon >> nth=0")
    page.wait_for_timeout(300)
    page.hover("#ai-core-tip")
    page.mouse.down()
    page.mouse.up()
    page.wait_for_timeout(500)
    assert bubble(0)["shown"] is True, bubble(0)


@pytest.mark.frontend
def test_api_key_error_hints_can_be_selected_and_copied(page: Page) -> None:
    _mount_page(page, "api_key", viewport=(1240, 940), api_key_api=_api_key_page_api(own_key=True))
    selectable = page.evaluate(
        """() => ['bailianWorkspaceIdError', 'legacyVisionNoticeText', 'bailianWorkspaceRow']
            .map((id) => getComputedStyle(document.getElementById(id)).userSelect)"""
    )
    assert selectable == ["text", "text", "none"], selectable


@pytest.mark.frontend
def test_guide_button_shows_the_label_that_goes_with_its_action(page: Page) -> None:
    """Before the language pack arrives two calls can share a key and differ only in the fallback label."""
    _mount_page(page, "api_key", viewport=(1240, 940))
    shown = page.evaluate(
        """() => {
            const guide = NekoUI.createGuide({});
            document.body.appendChild(guide.element);
            const button = guide.element.querySelector('.nk-guide__action');
            const ran = [];
            const out = [];
            for (const label of ['first', 'second']) {
                guide.say('same line', 'demo.notLoaded.line', { label, labelKey: 'demo.notLoaded.action', onClick: () => ran.push(label) });
                button.click();
                out.push([button.textContent, ran[ran.length - 1]]);
            }
            guide.element.remove();
            return out;
        }"""
    )
    assert shown == [["first", "first"], ["second", "second"]], shown


def _pick_provider(page: Page, select_id: str, value: str) -> None:
    """Pick an option of one of the drawn dropdowns the way a person does."""
    page.click(f"#{select_id}-dropdown-trigger")
    page.evaluate(
        """([id, value]) => {
            const menu = document.getElementById(id).closest('.api-provider-dropdown').querySelector('.api-provider-dropdown-menu');
            const option = Array.from(menu.querySelectorAll('.api-provider-dropdown-option')).find((item) => item.dataset.value === value);
            option.scrollIntoView({ block: 'nearest' });
            option.setAttribute('data-test-pick', '');
        }""",
        [select_id, value],
    )
    page.click("[data-test-pick]")
    page.evaluate("() => document.querySelectorAll('[data-test-pick]').forEach((item) => item.removeAttribute('data-test-pick'))")


@pytest.mark.frontend
def test_api_key_edits_made_by_the_script_itself_are_unsaved_edits_too(page: Page) -> None:
    """Three edits write values without an input or change event; the home screen must still offer to save them."""

    def dirty() -> str:
        return page.evaluate("() => document.body.dataset.aiDirty")

    def home_offers_to_save() -> None:
        page.click("#ai-back")
        page.wait_for_selector('#ai-main[data-view="home"]', timeout=5000)
        assert page.is_visible("#save-settings-btn")
        assert page.evaluate("() => document.querySelector('.nk-statepill__status > span:last-child').dataset.i18n") == "api.ai.status.dirty"

    # Clearing the per-feature models, confirmed in a dialog outside the form.
    _mount_page(page, "api_key", viewport=(1240, 940), api_key_api=_api_key_page_api(custom=True))
    _open_api_key_screen(page, "advanced")
    page.click("#custom-api-toggle-btn")
    page.click(".clear-custom-api-wrapper button")
    assert dirty() == "false", "asking is not an edit yet"
    page.click('button[onclick="confirmClearCustomApi()"]')
    assert dirty() == "true"
    home_offers_to_save()

    # Another GPT-SoVITS voice; the one already chosen does not count.
    _mount_page(page, "api_key", viewport=(1240, 940), api_key_api=_api_key_page_api(custom=True))
    _open_api_key_screen(page, "advanced")
    page.evaluate("() => selectGsvVoice(document.getElementById('gptsovitsVoiceId').value)")
    assert dirty() == "false"
    page.evaluate("() => selectGsvVoice('demo-voice')")
    assert dirty() == "true"
    home_offers_to_save()

    # Dropping the retired vision model.
    _mount_page(page, "api_key", viewport=(1240, 940), api_key_api=_api_key_page_api(custom=True))
    _open_api_key_screen(page, "advanced")
    page.evaluate("() => document.getElementById('legacyVisionStopBtn').onclick()")
    assert dirty() == "true"
    home_offers_to_save()


@pytest.mark.frontend
@pytest.mark.parametrize(
    "case",
    ["host", "core_key", "gptsovits_url", "gptsovits_url_switch_off", "asr_url"],
)
def test_api_key_a_blocked_save_takes_the_user_to_the_field_on_its_own_screen(page: Page, case: str) -> None:
    posts: list[str] = []
    page.on("request", lambda request: posts.append(request.url) if request.method != "GET" and request.url.endswith("/api/config/core_api") else None)
    api = {
        "host": _api_key_page_api(own_key=True),
        "core_key": _api_key_page_api(key_missing=True),
        "gptsovits_url": _api_key_page_api(custom=True),
        "gptsovits_url_switch_off": _api_key_page_api(own_key=True),
        "asr_url": _api_key_page_api(custom=True),
    }[case]
    _mount_page(page, "api_key", viewport=(1240, 700), api_key_api=api)
    if case == "host":
        _open_api_key_screen(page, "key")
        page.fill("#bailianWorkspaceIdInput", "not a host !")
        page.click("#ai-back")
        page.wait_for_selector('#ai-main[data-view="home"]', timeout=5000)
    elif case == "core_key":
        _open_api_key_screen(page, "advanced")
    else:
        field, select, value, text = {
            "gptsovits_url": ("gptsovitsApiUrl", "ttsModelProvider", "gptsovits", "ftp://demo"),
            "gptsovits_url_switch_off": ("gptsovitsApiUrl", "ttsModelProvider", "gptsovits", "ftp://demo"),
            "asr_url": ("asrModelUrl", "asrModelProvider", "custom", "demo"),
        }[case]
        page.evaluate(
            """([field, select, value, text]) => {
                const provider = document.getElementById(select);
                provider.value = value;
                provider.dispatchEvent(new Event('change', { bubbles: true }));
                document.getElementById(field).value = text;
            }""",
            [field, select, value, text],
        )
        _open_api_key_screen(page, "key")
    page.click("#save-settings-btn")
    view, focused = {
        "host": ("key", "bailianWorkspaceIdInput"),
        "core_key": ("key", "apiKeyInput"),
        "gptsovits_url": ("advanced", "gptsovitsApiUrl"),
        "gptsovits_url_switch_off": ("advanced", "gptsovitsApiUrl"),
        "asr_url": ("advanced", "asrModelUrl"),
    }[case]
    page.wait_for_selector(f'#ai-main[data-view="{view}"]', timeout=5000)
    page.wait_for_timeout(1200)
    landed = page.evaluate(
        """() => {
            const box = document.activeElement.getBoundingClientRect();
            const stage = document.querySelector('.container-content').getBoundingClientRect();
            const status = document.getElementById('status');
            return {
                id: document.activeElement.id,
                onScreen: box.height > 0 && box.top >= stage.top && box.bottom <= stage.bottom,
                told: getComputedStyle(status).display !== 'none' && status.classList.contains('error'),
            };
        }"""
    )
    assert landed == {"id": focused, "onScreen": True, "told": True}, landed
    # Showing the card is not the same as switching the per-feature models on for the user.
    assert page.evaluate("() => document.getElementById('enableCustomApi').checked") is (case in ("gptsovits_url", "asr_url"))
    assert posts == []


@pytest.mark.frontend
def test_api_key_home_provider_name_follows_the_language(page: Page) -> None:
    _mount_page(page, "api_key", viewport=(1240, 940), api_key_api=_api_key_page_api(own_key=True))
    shown = "() => document.querySelector('.nk-statepill__title').textContent.trim()"
    option = "() => Array.from(document.getElementById('assistApiSelect').options).find((item) => item.value === 'qwen').textContent.trim()"
    before = page.evaluate(shown)
    assert before and page.evaluate(option).startswith(before)
    page.evaluate("() => window.changeLanguage('en')")
    page.wait_for_function("(old) => document.querySelector('.nk-statepill__title').textContent.trim() !== old", arg=before, timeout=5000)
    after = page.evaluate(shown)
    assert after != before and page.evaluate(option).startswith(after), (before, after)


@pytest.mark.frontend
def test_api_key_choosing_a_provider_again_is_no_edit_and_her_line_follows_the_new_one(page: Page) -> None:
    api = _api_key_page_api(own_key=True)
    api["/api/config/core_api"].update(
        coreApi="openai", effectiveCoreApi="openai", assistApi="openai", assistApiKeyOpenai="__NEKO_SECRET_MASKED__",
    )
    _mount_page(page, "api_key", viewport=(1240, 940), api_key_api=api)
    _open_api_key_screen(page, "key")
    page.wait_for_timeout(300)
    say = "() => document.querySelector('.nk-guide__say').dataset.i18n"
    assert page.evaluate(say) == "api.ai.say.key"

    _pick_provider(page, "assistApiSelect", "openai")
    page.wait_for_timeout(120)
    assert page.evaluate("() => document.body.dataset.aiDirty") == "false"

    # The same choice again can still change something else: "custom" empties the key next to it.
    custom = _api_key_page_api(custom=True)
    custom["/api/config/core_api"].update(conversationModelProvider="custom", conversationModelUrl="http://192.168.1.20:11434/v1")
    _mount_page(page, "api_key", viewport=(1240, 940), api_key_api=custom)
    _open_api_key_screen(page, "advanced")
    page.click("#custom-api-toggle-btn")
    page.evaluate("() => toggleModelConfig('conversation')")
    page.wait_for_timeout(450)
    assert page.evaluate("() => [document.getElementById('conversationModelProvider').value, document.getElementById('conversationModelApiKey').value !== '', document.body.dataset.aiDirty]") == ["custom", True, "false"]
    _pick_provider(page, "conversationModelProvider", "custom")
    page.wait_for_timeout(120)
    assert page.evaluate("() => [document.getElementById('conversationModelApiKey').value, document.body.dataset.aiDirty]") == ["", "true"]

    # Moving to Alibaba brings the Host field in; she notices at once, not at the next edit.
    _mount_page(page, "api_key", viewport=(1240, 940), api_key_api=api)
    _open_api_key_screen(page, "key")
    page.wait_for_timeout(300)
    _pick_provider(page, "assistApiSelect", "qwen")
    page.wait_for_timeout(120)
    assert page.evaluate("() => document.body.dataset.aiDirty") == "true"
    assert page.evaluate("() => document.getElementById('bailianWorkspaceRow').style.display") != "none"
    assert page.evaluate(say) == "api.ai.say.hostEmpty"


@pytest.mark.frontend
def test_api_key_provider_menu_is_never_cut_in_a_very_low_window(page: Page) -> None:
    """Wherever the field has been scrolled to, the list it opens ends inside the visible area."""
    page.emulate_media(reduced_motion="reduce")
    _mount_page(page, "api_key", viewport=(1000, 420), api_key_api=_api_key_page_api(key_missing=True))
    _open_api_key_screen(page, "key")
    page.wait_for_timeout(300)
    rows = page.evaluate(
        """async () => {
            const stage = document.querySelector('.container-content');
            const out = [];
            const settle = () => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)));
            for (const id of ['coreApiSelect', 'assistApiSelect']) {
                const wrapper = document.getElementById(id).closest('.api-provider-dropdown');
                const trigger = document.getElementById(`${id}-dropdown-trigger`);
                for (let top = 0; top <= stage.scrollHeight - stage.clientHeight; top += 30) {
                    stage.scrollTop = top;
                    await settle();
                    const area = stage.getBoundingClientRect();
                    const field = wrapper.getBoundingClientRect();
                    if (field.top < area.top || field.bottom > area.bottom) continue;
                    trigger.click();
                    await settle();
                    const menu = wrapper.querySelector('.api-provider-dropdown-menu').getBoundingClientRect();
                    out.push({ id, top, inside: menu.top >= area.top && menu.bottom <= area.bottom, height: Math.round(menu.height) });
                    trigger.click();
                    await settle();
                }
            }
            return out;
        }"""
    )
    assert len(rows) >= 6, rows
    # At this height the area has room for a row and a half; the rest is a scroll away.
    assert [row for row in rows if not row["inside"] or row["height"] < 60] == [], rows
