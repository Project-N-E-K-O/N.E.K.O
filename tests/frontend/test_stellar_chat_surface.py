"""Browser and static contract tests for the Stellar chat surface overhaul.

Verifies the upgraded full chat window shell, topbar, message stream,
export history and preview panel, NekoPower ask cards, mini-game invite
cards, music and proactive recommendation cards, task outcome cards, and
HTML plugin cards across Sunlit Window (light), Starlight (dark), and
Blackgold (dark + data-nk-palette="blackgold") themes without a backend.
"""

from __future__ import annotations

import json
import mimetypes
import os
import re
from pathlib import Path
from urllib.parse import urlparse

import pytest
from playwright.sync_api import Page, expect

from tests.chat_styles import read_chat_styles

ROOT = Path(__file__).resolve().parents[2]
BUNDLE_JS = ROOT / "static/react/neko-chat/neko-chat-window.iife.js"
BUNDLE_CSS = ROOT / "static/react/neko-chat/neko-chat-window.css"
ORIGIN = "http://stellar-chat.test"

STELLAR_START = "===== full 聊天窗主体与功能卡：晴窗 / 星辉（开始） ====="
STELLAR_END = "===== full 聊天窗主体与功能卡：晴窗 / 星辉（结束） ====="

ALLOWED_FONT_SIZES = {12, 13, 15, 17, 22, 30, 42}

COLOR_LITERAL_RE = re.compile(
    r"(?:#[0-9a-fA-F]{3,8}\b|\brgba?\s*\(|\bhsla?\s*\()",
    re.IGNORECASE,
)
BOLD_WEIGHT_RE = re.compile(r"font-weight\s*:\s*(?:600|700|800|900|bold|bolder)\b", re.IGNORECASE)
SHORTHAND_BOLD_RE = re.compile(r"font\s*:\s*(?:600|700|800|900|bold)\b", re.IGNORECASE)


def _extract_stellar_block() -> str:
    text = read_chat_styles()
    start_marker = text.index(STELLAR_START)
    banner_end = text.index("*/", start_marker) + 2
    end = text.index(STELLAR_END, banner_end)
    return text[banner_end:end]


def _strip_css_comments(css: str) -> str:
    return re.sub(r"/\*[\s\S]*?\*/", "", css)


def test_stellar_chat_surface_css_static_guards():
    """Ensure the new Stellar CSS block obeys token, dark-mode, weight, and isolation rules."""
    block = _strip_css_comments(_extract_stellar_block())
    assert '[data-theme="dark"]' not in block
    assert "[data-theme='dark']" not in block
    assert "avatar-tool-" not in block
    assert not COLOR_LITERAL_RE.search(block), (
        f"Hardcoded color literal found in Stellar block: {COLOR_LITERAL_RE.findall(block)}"
    )
    assert not BOLD_WEIGHT_RE.search(block), (
        f"Disallowed bold font-weight found: {BOLD_WEIGHT_RE.findall(block)}"
    )
    assert not SHORTHAND_BOLD_RE.search(block), (
        f"Disallowed bold font shorthand found: {SHORTHAND_BOLD_RE.findall(block)}"
    )
    assert "var(--nk-lit)" in block
    assert "var(--nk-paw-mask)" in block
    assert "var(--nk-star-mask)" in block
    assert "var(--nk-font-voice-hand)" in block
    assert "var(--nk-font-voice-round)" in block
    assert "var(--neko-chat-opacity-factor" in block
    assert "@media (prefers-reduced-motion: reduce)" in block
    assert "@media (max-width: 768px)" in block
    # Section 2.1 Rule 6: --nk-pink is reserved for paw marks, corner stars, and lit endpoints only.
    pink_refs = re.findall(r"--nk-pink\b", block)
    assert len(pink_refs) == 1, f"Unexpected --nk-pink usage outside paw mark: {len(pink_refs)}"
    assert "color-mix" not in "\n".join(line for line in block.splitlines() if "--nk-pink" in line)
    # Section 3.2: motion durations must use --nk-t-* tokens instead of hardcoded ms literals.
    raw_ms = re.findall(r"\b\d+ms\b", block)
    assert not raw_ms, f"Hardcoded ms duration found in Stellar block: {raw_ms}"
    # Section 2.4: the shared tooltip lives outside the Stellar overrides.
    assert "backdrop-filter: blur(" not in block
    tooltip = re.search(r"(?m)^\.neko-chat-tooltip\s*\{([^{}]*)\}", _strip_css_comments(read_chat_styles()))
    assert tooltip, "Missing the shared chat tooltip rule"
    assert "background: var(--nk-surface-solid);" in tooltip[1]
    assert not re.search(r"backdrop-filter\s*:\s*(?!none\s*;)[^;\s]", tooltip[1])
    # Tool bubbles follow system font preset and compact history preserves --nts-font-size / --nts-line-height.
    assert (
        ':root[data-neko-chat-font-preset="system"] :is(#react-chat-window-root, .app-shell) '
        ".chat-window.chat-surface-mode-full .message-bubble-tool > :is(.message-block-text, .message-block-markdown)"
    ) in block
    assert block.count("font-size: var(--nts-font-size, var(--nk-fs-md));") >= 5
    assert "line-height: var(--nts-line-height, 1.58);" in block
    assert "line-height: var(--nts-line-height, 1.55);" in block


def _route_local_assets(page: Page) -> None:
    """Serve static assets directly from the repository with zero backend dependency."""

    def handle_route(route):
        parsed = urlparse(route.request.url)
        path = parsed.path
        if path == "/static/react/neko-chat/neko-chat-window.css":
            if BUNDLE_CSS.exists():
                route.fulfill(path=BUNDLE_CSS, content_type="text/css; charset=utf-8")
            else:
                route.fulfill(body=read_chat_styles(), content_type="text/css; charset=utf-8")
            return
        if path.startswith("/static/"):
            rel = path.lstrip("/")
            candidate = ROOT / rel
            if candidate.exists() and candidate.is_file():
                ctype, _ = mimetypes.guess_type(str(candidate))
                route.fulfill(path=candidate, content_type=ctype or "application/octet-stream")
                return
        if path.startswith("/api/"):
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({"ok": True, "result": {"message": "已同步到桌面端"}}),
            )
            return
        route.continue_()

    page.route(f"{ORIGIN}/**", handle_route)


def _build_host_html(
    *,
    surface_mode: str = "full",
    theme: str = "light",
    palette: str = "",
    compact_shell: bool = False,
) -> str:
    theme_attr = ' data-theme="dark"' if theme == "dark" else ""
    palette_attr = f' data-nk-palette="{palette}"' if palette else ""
    body_class = "subtitle-web-host nk nk-dialogs"
    shell_style = (
        "position:fixed;inset:0;width:100vw;height:100vh;left:0;top:0;transform:none;"
        if compact_shell
        else "position:fixed;left:50%;top:50%;transform:translate(-50%,-50%);"
             "width:min(760px,calc(100vw - 48px));height:min(740px,calc(100vh - 48px));"
             "overflow:hidden;"
    )
    backdrop_bg = (
        "linear-gradient(155deg, #0b1026 0%, #17163b 52%, #241b47 100%)"
        if theme == "dark"
        else "linear-gradient(155deg, #dceeff 0%, #eef5fc 55%, #f9e8f4 100%)"
    )
    return f"""<!doctype html>
<html lang="zh-CN"{theme_attr}{palette_attr}>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>N.E.K.O Chat Stellar Harness</title>
<link rel="stylesheet" href="/static/css/neko-ui.css">
<link rel="stylesheet" href="/static/css/index.css">
<link rel="stylesheet" href="/static/react/neko-chat/neko-chat-window.css">
<link rel="stylesheet" href="/static/css/dark-mode.css">
<style>
  html, body {{
    width: 100%;
    height: 100%;
    margin: 0;
    background: {backdrop_bg};
    overflow: hidden;
  }}
  #react-chat-window-overlay {{
    position: fixed;
    inset: 0;
    display: block;
    background: transparent;
  }}
  #react-chat-window-shell[data-chat-surface-mode="full"] {{
    {shell_style}
  }}
  @media (max-width: 768px) {{
    #react-chat-window-shell[data-chat-surface-mode="full"] {{
      left: 0 !important;
      top: 0 !important;
      right: 0 !important;
      bottom: 0 !important;
      width: 100vw !important;
      height: 100vh !important;
      max-width: 100vw !important;
      max-height: 100vh !important;
      transform: none !important;
      border-radius: 0 !important;
    }}
  }}
</style>
</head>
<body class="{body_class}">
  <div id="react-chat-window-overlay">
    <div id="react-chat-window-shell" role="dialog" aria-modal="true"
         aria-labelledby="react-chat-window-title" data-chat-surface-mode="{surface_mode}">
      <div id="react-chat-window-drag-handle" aria-hidden="true"></div>
      <div id="react-chat-window-header-actions">
        <button id="avatarPreviewHeaderButton" type="button" aria-label="头像" title="头像">
          <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M12 12a3.75 3.75 0 1 0 0-7.5 3.75 3.75 0 0 0 0 7.5Z" />
            <path d="M5.5 19.25a6.5 6.5 0 0 1 13 0" />
          </svg>
        </button>
        <button id="exportConversationButton" type="button" aria-label="导出对话" title="导出对话">
          <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M12 4v11m0-11-4 4m4-4 4 4M5 15v4h14v-4" />
          </svg>
        </button>
        <button id="reactChatWindowMinimizeButton" type="button" aria-label="收起聊天框" title="收起聊天框">
          <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true">
            <path d="M5 12h14" />
          </svg>
        </button>
        <button id="reactChatWindowCloseButton" type="button" aria-label="关闭聊天框" title="关闭聊天框">×</button>
      </div>
      <div id="react-chat-window-root"></div>
    </div>
  </div>
  <script src="/static/theme-manager.js"></script>
  <script src="/static/neko-ui.js"></script>
  <script src="/static/avatar/avatar-ui-icons.js"></script>
  <script src="/static/react/neko-chat/neko-chat-window.iife.js"></script>
</body>
</html>"""


def _full_showcase_messages() -> list[dict]:
    """Build realistic dialogue fixtures covering every upgraded chat surface card."""
    return [
        {
            "id": "m-user-1",
            "role": "user",
            "author": "你",
            "time": "20:14",
            "status": "sent",
            "reaction": {"author": "小八", "emoji": "✨"},
            "blocks": [
                {"type": "text", "text": "小八，把今天的项目清单和晚间放松安排都整理出来吧！"},
            ],
        },
        {
            "id": "m-assistant-1",
            "role": "assistant",
            "author": "小八",
            "time": "20:14",
            "status": "sent",
            "blocks": [
                {
                    "type": "text",
                    "text": (
                        "收到啦～我已经把待办按轻重理顺了，直接照着下面这句命令验证就行：\n\n"
                        "```bash\nuv run pytest tests/frontend/test_stellar_chat_surface.py -q\n```\n\n"
                        "顺手帮你把 `neko-ui.css` 的双主题变量也核对了一遍，日夜切起来都很柔和。"
                    ),
                },
            ],
        },
        {
            "id": "m-audio-1",
            "role": "user",
            "author": "你",
            "time": "20:15",
            "status": "sent",
            "blocks": [
                {
                    "type": "audio_message",
                    "durationMs": 7200,
                    "audioUrl": "data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0YQAAAAA=",
                    "transcript": "太好了，顺便帮我看看使魔那边的构建任务跑完没。",
                },
            ],
        },
        {
            "id": "m-topic-hint",
            "role": "system",
            "author": "小八",
            "time": "20:15",
            "blocks": [{"type": "topic-hint", "author": "小八"}],
        },
        {
            "id": "m-task-done",
            "role": "system",
            "author": "使魔 · 架构猫",
            "time": "20:16",
            "blocks": [
                {
                    "type": "task_outcome",
                    "commissionId": "c_stellar_01",
                    "status": "completed",
                    "title": "整理晴窗与星辉前端自检报告",
                    "familiar": {
                        "title": "架构猫",
                        "preset": "coder",
                        "level": 4,
                        "leveled": True,
                        "reached": 5,
                    },
                    "highlights": ["全部 8 组组件完成切换", "零硬编码旧色残留", "双主题对比度达标"],
                    "artifacts": [
                        {
                            "url": "/console/commissions/c_stellar_01/artifacts/a1/content",
                            "caption": "design-audit-summary.md",
                            "mime": "text/markdown",
                        },
                    ],
                    "detailRef": {
                        "page": "commission",
                        "commission": "c_stellar_01",
                        "familiar": "sess_coder",
                        "tab": "overview",
                    },
                },
            ],
        },
        {
            "id": "m-task-failed",
            "role": "system",
            "author": "使魔 · 测试猫",
            "time": "20:16",
            "blocks": [
                {
                    "type": "task_outcome",
                    "commissionId": "c_stellar_02",
                    "status": "failed",
                    "title": "拉取远端字体镜像校验",
                    "familiar": {"title": "测试猫", "preset": "verifier", "level": 3},
                    "highlights": ["本地离线模式下已跳过远端拉取"],
                    "errorPreview": "ConnectionError: offline sandbox\nFallback: local system fonts active",
                    "detailRef": {
                        "page": "commission",
                        "commission": "c_stellar_02",
                        "tab": "trace",
                    },
                },
            ],
        },
        {
            "id": "m-ask-1",
            "role": "system",
            "author": "NekoPower",
            "time": "20:17",
            "blocks": [
                {
                    "type": "nekopower_ask",
                    "taskId": "c_ask_01",
                    "questionId": "q_perm_1",
                    "title": "应用视觉配置微调",
                    "state": "pending",
                    "question": {
                        "kind": "permission",
                        "id": "q_perm_1",
                        "domain": "self_settings",
                        "category": "self_setting",
                        "options": ["once", "deny"],
                        "line": "调整聊天窗背景不透明度与字体风格",
                        "detail": {
                            "setting_key": "chat_appearance",
                            "risk": "medium",
                            "diffs": [
                                {"field": "chat_opacity", "before": "85%", "after": "94%"},
                                {"field": "voice_font", "before": "system", "after": "hand"},
                            ],
                            "conflict_warnings": [
                                {
                                    "code": "restart_hint",
                                    "message": "调整后将立即刷新当前聊天窗的玻璃层次。",
                                }
                            ],
                        },
                    },
                },
            ],
        },
        {
            "id": "m-proactive-1",
            "role": "assistant",
            "author": "小八",
            "time": "20:18",
            "blocks": [
                {
                    "type": "proactive_recommendation",
                    "recommendationId": "023bf0f3-77ac-433a-8138-5ba7dc6da15f",
                    "category": "news",
                    "state": "pending",
                    "content": {
                        "title": "今晚有双子座流星雨极大期，天晴时抬眼就能看到",
                        "source": "天文观察日记",
                        "url": "https://example.com/geminids",
                    },
                },
            ],
        },
        {
            "id": "m-music-1",
            "role": "assistant",
            "author": "小八",
            "time": "20:18",
            "blocks": [
                {
                    "type": "music_recommendation",
                    "recommendationId": "19f3bbca-a275-43d4-923d-1b2ceee91943",
                    "state": "pending",
                    "track": {
                        "name": "星降る窓辺で",
                        "artist": "N.E.K.O Acoustic Trio",
                        "url": "https://example.com/track.mp3",
                        "cover": "",
                    },
                },
            ],
        },
        {
            "id": "m-html-card",
            "role": "system",
            "author": "桌面天气插件",
            "time": "20:19",
            "blocks": [
                {
                    "type": "html_card",
                    "cardId": "weather-card-1",
                    "pluginId": "weather",
                    "targetLanlan": "小八",
                    "summary": "今夜晴朗 · 18°C · 适宜观星",
                    "html": (
                        "<div style='display:flex;align-items:center;justify-content:space-between;gap:12px'>"
                        "<div><div style='font-size:15px;font-weight:500'>今夜晴朗 · 18°C</div>"
                        "<div style='font-size:12px;opacity:.75;margin-top:2px'>东北微风 2 级 · 湿度 52% · 能见度极佳</div></div>"
                        "<button data-neko-action='refresh' style='padding:6px 12px;border-radius:999px;"
                        "border:1px solid currentColor;background:transparent;color:inherit;cursor:pointer;font:inherit;font-size:12px'>刷新实况</button>"
                        "</div>"
                    ),
                    "css": "",
                    "actions": {"refresh": {"entry": "refresh_weather", "args": {}}},
                },
            ],
        },
    ]


def _mount_full_surface(
    page: Page,
    *,
    theme: str = "light",
    palette: str = "",
    viewport: dict[str, int] | None = None,
) -> None:
    if viewport:
        page.set_viewport_size(viewport)
    _route_local_assets(page)
    page.route(
        f"{ORIGIN}/full",
        lambda route: route.fulfill(
            body=_build_host_html(surface_mode="full", theme=theme, palette=palette),
            content_type="text/html; charset=utf-8",
        ),
    )
    page.goto(f"{ORIGIN}/full", wait_until="networkidle")
    page.evaluate(
        """([theme, palette]) => {
            if (theme === 'dark') {
                document.documentElement.setAttribute('data-theme', 'dark');
                document.documentElement.classList.add('dark');
            } else {
                document.documentElement.removeAttribute('data-theme');
                document.documentElement.classList.remove('dark');
            }
            if (palette) {
                document.documentElement.setAttribute('data-nk-palette', palette);
            } else {
                document.documentElement.removeAttribute('data-nk-palette');
            }
        }""",
        [theme, palette],
    )
    messages = _full_showcase_messages()
    choice_prompt = {
        "source": "mini_game_invite",
        "sessionId": "inv-stellar-1",
        "gameType": "soccer",
        "options": [
            {"choice": "accept", "label": "好呀，来一局"},
            {"choice": "later", "label": "待会儿"},
            {"choice": "decline", "label": "先不了"},
        ],
    }
    page.evaluate(
        """([messages, choicePrompt]) => {
            window.__stellarActions = [];
            window.__stellarChoices = [];
            window.__stellarDetails = [];
            const root = document.getElementById('react-chat-window-root');
            window.NekoChatWindow.mountChatWindow(root, {
                title: '小八 · 晴窗对话',
                userName: '你',
                assistantName: '小八',
                chatSurfaceMode: 'full',
                messages,
                choicePrompt,
                visitBar: {
                    tone: 'active',
                    badge: '串门中',
                    detail: '和隔壁小猫喝茶聊天',
                    actions: [
                        { id: 'invite', label: '招呼进来', variant: 'secondary' },
                        { id: 'leave', label: '结束串门', variant: 'danger' },
                    ],
                },
                onMessageAction: (msg, action) => window.__stellarActions.push({ id: msg.id, action }),
                onChoiceSelect: (opt, src) => window.__stellarChoices.push({ opt, src }),
                onOpenPowerDetail: (ref) => window.__stellarDetails.push(ref),
                onComposerSubmit: () => {},
            });
        }""",
        [messages, choice_prompt],
    )
    page.wait_for_selector(".chat-window.chat-surface-mode-full .window-topbar")
    page.wait_for_selector(".nekopower-ask")
    page.wait_for_selector(".task-outcome")
    page.wait_for_selector(".mini-game-invite")
    page.wait_for_selector(".message-block-html-card iframe")
    page.wait_for_timeout(250)


def _mount_compact_export_surface(
    page: Page,
    *,
    theme: str = "light",
    palette: str = "",
) -> None:
    page.set_viewport_size({"width": 1280, "height": 820})
    _route_local_assets(page)
    page.route(
        f"{ORIGIN}/compact-export",
        lambda route: route.fulfill(
            body=_build_host_html(
                surface_mode="compact",
                theme=theme,
                palette=palette,
                compact_shell=True,
            ),
            content_type="text/html; charset=utf-8",
        ),
    )
    page.goto(f"{ORIGIN}/compact-export", wait_until="networkidle")
    page.evaluate(
        """([theme, palette]) => {
            if (theme === 'dark') {
                document.documentElement.setAttribute('data-theme', 'dark');
                document.documentElement.classList.add('dark');
            } else {
                document.documentElement.removeAttribute('data-theme');
                document.documentElement.classList.remove('dark');
            }
            if (palette) {
                document.documentElement.setAttribute('data-nk-palette', palette);
            } else {
                document.documentElement.removeAttribute('data-nk-palette');
            }
        }""",
        [theme, palette],
    )
    messages = [
        {
            "id": "exp-user-1",
            "role": "user",
            "author": "你",
            "time": "20:10",
            "status": "sent",
            "reaction": {"author": "小八", "emoji": "✨"},
            "blocks": [{"type": "text", "text": "今晚一起整理一下最近的对话记录吧？"}],
        },
        {
            "id": "exp-assistant-1",
            "role": "assistant",
            "author": "小八",
            "time": "20:10",
            "status": "sent",
            "blocks": [{"type": "text", "text": "好呀～点一下气泡就能打上小猫爪，挑好以后就能生成纪念图或 Markdown 啦！"}],
        },
        {
            "id": "exp-visit-1",
            "role": "tool",
            "author": "隔壁橘猫",
            "time": "20:11",
            "status": "sent",
            "blocks": [{"type": "text", "text": "串门路过，我也来一起看看星辉配色下的聊天纪念册～"}],
        },
        {
            "id": "exp-assistant-2",
            "role": "assistant",
            "author": "小八",
            "time": "20:12",
            "status": "sent",
            "blocks": [{"type": "text", "text": "日间是晴窗蓝白粉，夜间是星辉紫金粉，导出预览也一并换新装了呢～"}],
        },
    ]
    page.evaluate(
        """([messages, theme]) => {
            window.localStorage.setItem('neko.reactChatWindow.compactExportHistoryOpen', 'true');
            // Export is not one of the six buttons a newcomer gets: this player hung it up themselves.
            localStorage.setItem('neko.reactChatWindow.compactToolbar', JSON.stringify(['screenshot', 'export']));
            const shell = document.getElementById('react-chat-window-shell');
            shell.style.setProperty('--compact-surface-left', '380px');
            shell.style.setProperty('--compact-surface-top', '700px');
            shell.style.setProperty('--compact-surface-width', '520px');
            shell.style.setProperty('--compact-surface-height', '58px');
            const isDark = theme === 'dark';
            const cardBg = isDark
                ? 'linear-gradient(180deg,#1d1c48,#111029)'
                : 'linear-gradient(180deg,#e9f6ff,#fdf2f9)';
            const ink = isDark ? '#eeeafa' : '#223751';
            const aiBg = isDark ? '#1d1c45' : '#ffffff';
            const aiEdge = isDark ? 'rgba(190,186,255,0.45)' : '#8ab9dd';
            const userBg = isDark ? '#2c2259' : '#e0f3ff';
            window.appChatExport = {
                buildCompactInlinePreview: async (req) => ({
                    previewKind: 'document',
                    previewDocument:
                        '<!doctype html><html><body style="margin:0;min-height:100vh;box-sizing:border-box;padding:18px;font-family:sans-serif;' +
                        'background:' + cardBg + ';color:' + ink + '">' +
                        '<div style="font-size:15px;font-weight:500;margin-bottom:10px">小八 · 对话摘录 (' +
                        req.format.toUpperCase() + ' · ' + req.imageStyle + ')</div>' +
                        '<div style="padding:10px 14px;border-radius:14px;background:' + aiBg + ';border:1px solid ' + aiEdge + ';margin-bottom:8px;font-size:13px">' +
                        '小八：日间是晴窗蓝白粉，夜间是星辉紫金粉，导出预览也一并换新装了呢～</div>' +
                        '<div style="padding:10px 14px;border-radius:14px;background:' + userBg + ';font-size:13px">' +
                        '你：这个星辉主题的配色看着好舒服。</div>' +
                        '</body></html>',
                }),
                copyCompactInlineSelection: async () => {},
                downloadCompactInlineSelection: async () => {},
            };
            const root = document.getElementById('react-chat-window-root');
            window.NekoChatWindow.mountChatWindow(root, {
                title: '小八',
                userName: '你',
                assistantName: '小八',
                chatSurfaceMode: 'compact',
                compactChatState: 'input',
                messages,
                onComposerSubmit: () => {},
            });
        }""",
        [messages, theme],
    )
    page.wait_for_selector(".compact-export-history-anchor")
    # Let the buttons out via the plus on the round button and trigger Export controls.
    page.locator(".compact-input-tool-toggle").click()
    page.wait_for_selector('[data-compact-tool-id="export"]')
    page.locator('[data-compact-tool-id="export"]').click()
    page.wait_for_selector('[data-compact-export-controls-open="true"]')
    # Let the controls strip and bubble entrance transitions settle before selecting bubbles.
    page.wait_for_timeout(500)
    # Select two bubbles to show paw badges and selection highlight.
    bubbles = page.locator(".compact-export-history-bubble[role='button']")
    bubbles.nth(1).click()
    bubbles.nth(3).click()
    page.wait_for_timeout(200)


@pytest.mark.skipif(not BUNDLE_JS.exists(), reason="Built react-neko-chat bundle not present")
def test_full_chat_tooltip_uses_solid_paper_in_each_palette(page: Page):
    _mount_full_surface(page, viewport={"width": 1280, "height": 820})
    anchor = page.locator(".chat-surface-mode-full button[data-neko-tooltip]:enabled:visible").first
    tip = page.locator('.neko-chat-tooltip[role="tooltip"]')
    for palette in ("qingchuang", "xinghui", "blackgold"):
        assert page.evaluate("id => window.nekoTheme.palettes.set(id)", palette)
        expect(page.locator("html")).to_have_attribute("data-nk-palette", palette)
        anchor.focus()
        expect(tip).to_have_css("opacity", "1")
        expect(tip).to_have_css("backdrop-filter", "none")
        expect(tip).to_have_css("background-image", "none")
        colors = tip.evaluate(
            """el => {
                const css = getComputedStyle(el);
                const ctx = document.createElement('canvas').getContext('2d');
                function rgba(value) {
                    ctx.clearRect(0, 0, 1, 1);
                    ctx.fillStyle = value;
                    ctx.fillRect(0, 0, 1, 1);
                    return Array.from(ctx.getImageData(0, 0, 1, 1).data);
                }
                const token = css.getPropertyValue('--nk-surface-solid').trim();
                if (!CSS.supports('color', token)) throw new Error('Invalid solid surface token');
                return { fill: rgba(css.backgroundColor), paper: rgba(token) };
            }"""
        )
        assert colors["fill"] == colors["paper"] and colors["fill"][3] == 255, (palette, colors)
        anchor.blur()
        expect(tip).to_have_count(0)


@pytest.mark.skipif(not BUNDLE_JS.exists(), reason="Built react-neko-chat bundle not present")
def test_full_chat_surface_three_palettes_typography_and_interactions(page: Page):
    """Verify full chat surface across light, dark, and blackgold palettes plus interactions."""
    _mount_full_surface(page, theme="light", viewport={"width": 1280, "height": 820})

    capture_dir = os.environ.get("STELLAR_CAPTURE_DIR")
    if capture_dir:
        out = Path(capture_dir)
        out.mkdir(parents=True, exist_ok=True)
        # Capture dialogue top, mid cards (task outcome + ask + proactive), and bottom cards in Day mode.
        page.evaluate("() => { document.querySelector('.message-list').scrollTop = 0; }")
        page.wait_for_timeout(150)
        page.screenshot(path=str(out / "full-chat-day-top.png"))
        page.evaluate(
            "() => { document.querySelector('.task-outcome').scrollIntoView({ block: 'center' }); }"
        )
        page.wait_for_timeout(150)
        page.screenshot(path=str(out / "full-chat-day-outcome.png"))
        page.evaluate(
            "() => { document.querySelector('.nekopower-ask').scrollIntoView({ block: 'center' }); }"
        )
        page.wait_for_timeout(150)
        page.screenshot(path=str(out / "full-chat-day-ask.png"))
        page.evaluate(
            "() => { const el = document.querySelector('.message-list'); el.scrollTop = el.scrollHeight; }"
        )
        page.wait_for_timeout(150)
        page.screenshot(path=str(out / "full-chat-day.png"))

    # Inspect typography weights (<= 500) and 7-step font sizes in real Chromium.
    audit = page.evaluate(
        """() => {
            const root = document.querySelector('.chat-window.chat-surface-mode-full');
            const heavy = [];
            const offScale = [];
            const allowed = new Set([12, 13, 15, 17, 22, 30, 42]);
            for (const el of root.querySelectorAll('*')) {
                if (el.closest('.katex, .composer-panel')) continue;
                const rect = el.getBoundingClientRect();
                if (rect.width === 0 || rect.height === 0) continue;
                const hasText = Array.from(el.childNodes).some(
                    n => n.nodeType === Node.TEXT_NODE && n.textContent.trim().length > 0
                );
                if (!hasText) continue;
                const cs = getComputedStyle(el);
                const weight = Number.parseInt(cs.fontWeight, 10) || 400;
                if (weight > 500) {
                    heavy.push({ cls: el.className, tag: el.tagName, weight });
                }
                const size = Math.round(Number.parseFloat(cs.fontSize));
                if (!allowed.has(size)) {
                    offScale.push({ cls: el.className, tag: el.tagName, size });
                }
            }
            const assistantText = getComputedStyle(
                root.querySelector('.message-bubble-assistant .message-block-markdown')
            ).fontFamily;
            const askBg = getComputedStyle(root.querySelector('.nekopower-ask')).backgroundColor;
            const taskBg = getComputedStyle(root.querySelector('.task-outcome.is-failed')).backgroundColor;
            const paperBg = getComputedStyle(document.documentElement).getPropertyValue('--nk-surface-solid').trim();
            return { heavy, offScale, assistantText, askBg, taskBg, paperBg };
        }"""
    )
    assert audit["heavy"] == [], f"Elements exceeding font-weight 500: {audit['heavy']}"
    assert audit["offScale"] == [], f"Elements outside 7-step font-size scale: {audit['offScale']}"
    assert "Neko Voice Hand" in audit["assistantText"] or "Yozai" in audit["assistantText"]
    # Neither NekoPowerAskBlock nor failed TaskOutcomeBlock uses a yellow/red full-card background wash.
    assert audit["askBg"] == "rgb(255, 255, 255)"
    assert audit["taskBg"] == "rgb(255, 255, 255)"

    # Verify PNGTuber avatar switches assistant dialogue to round voice font.
    page.evaluate("() => document.documentElement.setAttribute('data-nk-avatar', 'pngtuber')")
    round_font = page.evaluate(
        "() => getComputedStyle(document.querySelector('.message-bubble-assistant .message-block-markdown')).fontFamily"
    )
    assert "Neko Voice Round" in round_font
    page.evaluate("() => document.documentElement.removeAttribute('data-nk-avatar')")

    # Verify interactive controls inside upgraded cards.
    page.locator("[data-task-outcome-error-toggle]").click()
    assert page.locator("[data-task-outcome-error-body]").is_visible()
    page.locator("[data-ask-setting-diff='toggle']").click()
    assert page.locator("[data-ask-setting-diffs]").count() == 0
    page.locator("[data-ask-setting-diff='toggle']").click()
    assert page.locator("[data-ask-setting-diffs]").is_visible()

    # Sample colors in light, then switch to dark (Starlight) and dark + blackgold.
    def sample_theme_colors():
        return page.evaluate(
            """() => {
                const topbar = getComputedStyle(document.querySelector('.window-topbar'));
                const body = getComputedStyle(document.querySelector('.chat-body'));
                const bubble = getComputedStyle(document.querySelector('.message-bubble-assistant'));
                const ask = getComputedStyle(document.querySelector('.nekopower-ask'));
                const htmlFrame = document.querySelector('.message-block-html-card iframe');
                const htmlColor = htmlFrame?.contentDocument?.body?.style?.color || '';
                const headerBtnImgFilter = getComputedStyle(
                    document.querySelector('#react-chat-window-header-actions button')
                ).filter;
                return {
                    topbarBg: topbar.backgroundImage,
                    topbarInk: topbar.color,
                    bodyBg: body.backgroundColor,
                    bubbleBg: bubble.backgroundColor,
                    askBg: ask.backgroundColor,
                    htmlColor,
                    headerBtnImgFilter,
                };
            }"""
        )

    light_colors = sample_theme_colors()

    page.evaluate(
        """() => {
            document.documentElement.setAttribute('data-theme', 'dark');
            document.body.style.background = 'linear-gradient(155deg, #0b1026 0%, #17163b 52%, #241b47 100%)';
        }"""
    )
    page.wait_for_timeout(200)
    dark_colors = sample_theme_colors()

    assert dark_colors["topbarBg"] != light_colors["topbarBg"]
    assert dark_colors["bodyBg"] != light_colors["bodyBg"]
    assert dark_colors["bubbleBg"] != light_colors["bubbleBg"]
    assert dark_colors["askBg"] != light_colors["askBg"]
    assert dark_colors["htmlColor"] != light_colors["htmlColor"]
    assert dark_colors["headerBtnImgFilter"] == "none"
    # Also verify HTML card iframe colorScheme matches dark mode via CSS variable (not inline style),
    # and line-height is synced as a unitless ratio so larger headings never overlap when wrapping.
    iframe_metrics = page.evaluate(
        """() => {
            const frame = document.querySelector('.message-block-html-card iframe');
            const doc = frame?.contentDocument;
            const win = frame?.contentWindow;
            if (!doc || !win) return null;
            const probe = doc.createElement('h1');
            probe.style.fontSize = '28px';
            probe.textContent = 'Heading Probe';
            doc.body.appendChild(probe);
            const headingLh = Number.parseFloat(win.getComputedStyle(probe).lineHeight);
            probe.remove();
            return {
                computedScheme: win.getComputedStyle(doc.documentElement).colorScheme,
                inlineScheme: doc.documentElement.style.colorScheme,
                cssVarLineHeight: doc.documentElement.style.getPropertyValue('--neko-card-line-height').trim(),
                headingLh,
            };
        }"""
    )
    assert iframe_metrics is not None
    assert iframe_metrics["computedScheme"] == "dark"
    assert iframe_metrics["inlineScheme"] == ""
    assert not iframe_metrics["cssVarLineHeight"].endswith("px")
    assert iframe_metrics["headingLh"] >= 40.0

    if capture_dir:
        out = Path(capture_dir)
        page.evaluate("() => { document.querySelector('.message-list').scrollTop = 0; }")
        page.wait_for_timeout(150)
        page.screenshot(path=str(out / "full-chat-night-top.png"))
        page.evaluate(
            "() => { document.querySelector('.task-outcome').scrollIntoView({ block: 'center' }); }"
        )
        page.wait_for_timeout(150)
        page.screenshot(path=str(out / "full-chat-night-outcome.png"))
        page.evaluate(
            "() => { document.querySelector('.nekopower-ask').scrollIntoView({ block: 'center' }); }"
        )
        page.wait_for_timeout(150)
        page.screenshot(path=str(out / "full-chat-night-ask.png"))
        page.evaluate(
            "() => { const el = document.querySelector('.message-list'); el.scrollTop = el.scrollHeight; }"
        )
        page.wait_for_timeout(150)
        page.screenshot(path=str(out / "full-chat-night.png"))

    # Switch to Blackgold palette (data-nk-palette="blackgold" on dark).
    page.evaluate("() => document.documentElement.setAttribute('data-nk-palette', 'blackgold')")
    page.wait_for_timeout(200)
    blackgold_colors = sample_theme_colors()
    assert blackgold_colors["topbarBg"] != dark_colors["topbarBg"]
    assert blackgold_colors["bubbleBg"] != dark_colors["bubbleBg"]
    assert blackgold_colors["htmlColor"] != dark_colors["htmlColor"]


@pytest.mark.skipif(not BUNDLE_JS.exists(), reason="Built react-neko-chat bundle not present")
def test_full_chat_surface_theme_studio_priority_and_opacity_factor(page: Page):
    """Ensure Theme Studio --nts-* variables win and chat opacity scales topbar/body."""
    _mount_full_surface(page, theme="dark", viewport={"width": 1280, "height": 820})

    # Verify opacity factor scales topbar and body fill cleanly.
    page.evaluate("() => window.NekoUiOpacityPreferences.set('chat', 50)")
    opaque_body = page.evaluate("() => getComputedStyle(document.querySelector('.chat-body')).backgroundColor")
    page.evaluate("() => window.NekoUiOpacityPreferences.set('chat', 25)")
    translucent_body = page.evaluate("() => getComputedStyle(document.querySelector('.chat-body')).backgroundColor")
    assert translucent_body != opaque_body

    # Inject Theme Studio custom variables and confirm they take priority over --nk-* defaults.
    page.add_style_tag(
        content="""
        :root {
            --nts-topbar-bg: rgb(18, 52, 86);
            --nts-ai-bubble-bg: rgb(34, 68, 102);
            --nts-user-bubble-bg: rgb(52, 86, 120);
        }
        """
    )
    page.evaluate("() => window.NekoUiOpacityPreferences.set('chat', 50)")
    page.wait_for_timeout(100)
    ai_bg = page.evaluate(
        "() => getComputedStyle(document.querySelector('.message-bubble-assistant')).backgroundColor"
    )
    user_bg = page.evaluate(
        "() => getComputedStyle(document.querySelector('.message-bubble-user')).backgroundColor"
    )
    assert ai_bg == "rgb(34, 68, 102)"
    assert user_bg == "rgb(52, 86, 120)"


@pytest.mark.skipif(not BUNDLE_JS.exists(), reason="Built react-neko-chat bundle not present")
def test_compact_export_history_and_preview_stellar(page: Page):
    """Verify CompactExportHistoryPanel selection, paw badges, preview panel, and hit regions."""
    capture_dir = os.environ.get("STELLAR_CAPTURE_DIR")

    for mode in ("light", "dark"):
        _mount_compact_export_surface(page, theme=mode)

        # Verify hit-region contract on history scroll, resize bar, bubbles, and controls.
        hit_audit = page.evaluate(
            """() => ({
                scroll: document.querySelector('.compact-export-history-scroll')?.getAttribute('data-compact-hit-region'),
                resize: document.querySelector('.compact-export-history-resize-bar')?.getAttribute('data-compact-hit-region'),
                bubble: document.querySelector('.compact-export-history-bubble')?.getAttribute('data-compact-hit-region'),
                controls: document.querySelector('.compact-export-history-controls')?.getAttribute('data-compact-hit-region'),
                selectedCount: document.querySelector('.compact-export-history-count')?.textContent?.trim(),
                heavyWeights: Array.from(document.querySelectorAll('.compact-export-history-anchor *'))
                    .filter(el => {
                        const r = el.getBoundingClientRect();
                        if (!r.width || !r.height) return false;
                        const hasText = Array.from(el.childNodes).some(n => n.nodeType === 3 && n.textContent.trim());
                        return hasText && (parseInt(getComputedStyle(el).fontWeight, 10) || 400) > 500;
                    })
                    .map(el => el.className),
            })"""
        )
        assert hit_audit["scroll"] == "true"
        assert hit_audit["resize"] == "true"
        assert hit_audit["bubble"] == "true"
        assert hit_audit["controls"] == "true"
        assert hit_audit["selectedCount"].startswith("2/")
        assert hit_audit["heavyWeights"] == []

        if capture_dir:
            out = Path(capture_dir)
            out.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(out / f"export-select-{mode}.png"))

        # Open Export Preview and verify preview region hit-region & format chips.
        page.locator(".compact-export-history-export").click()
        page.wait_for_selector(".compact-export-preview-region")
        page.wait_for_selector(".compact-export-preview-frame")
        page.wait_for_timeout(250)
        assert (
            page.locator(".compact-export-preview-region").get_attribute("data-compact-hit-region")
            == "true"
        )
        # Switch chip option to verify interactive state.
        chips = page.locator(".compact-export-preview-chip")
        assert chips.count() >= 4
        chips.nth(1).click()
        page.wait_for_timeout(250)

        if capture_dir:
            out = Path(capture_dir)
            page.screenshot(path=str(out / f"export-panel-{mode}.png"))

        # Return to selection list cleanly via back button.
        page.locator(".compact-export-preview-back").click()
        page.wait_for_selector(".compact-export-history-controls")


# Puts the compact bar at a height, the way the host page does.
PARK_BAR = """(top) => {
    for (const el of [document.documentElement, document.getElementById('react-chat-window-shell')]) {
        el.style.setProperty('--compact-surface-left', Math.round(innerWidth / 2 - 215) + 'px');
        el.style.setProperty('--compact-surface-top', top + 'px');
        el.style.setProperty('--compact-surface-width', '430px');
        el.style.setProperty('--compact-surface-height', '54px');
    }
    window.dispatchEvent(new CustomEvent('neko:compact-surface-layout-change'));
}"""

# Where the parts stand, and which of the controls cannot be brought under the pointer by scrolling.
STACK_REACH = """async (parts) => {
    const shown = [...document.querySelectorAll(parts)].filter((el) => el.getClientRects().length);
    const boxes = shown.map((el) => el.getBoundingClientRect());
    const bar = document.querySelector('.compact-chat-surface-frame').getBoundingClientRect();
    const out = { parts: shown.length, top: Math.min(...boxes.map((b) => b.top)), bottom: Math.max(...boxes.map((b) => b.bottom)),
                  win: innerHeight, bar: [bar.top, bar.bottom], missed: [], controls: 0 };
    for (const control of shown.flatMap((el) => [...el.querySelectorAll('button, .compact-export-history-bubble')])) {
        if (control.disabled || !control.getClientRects().length) continue;
        out.controls++;
        control.scrollIntoView({ block: 'center' });
        await new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)));
        const r = control.getBoundingClientRect();
        const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
        if (!hit || !control.contains(hit)) out.missed.push(control.textContent.trim().slice(0, 12));
    }
    return out;
}"""


@pytest.mark.skipif(not BUNDLE_JS.exists(), reason="Built react-neko-chat bundle not present")
@pytest.mark.parametrize("part", ["top", "middle", "bottom"])
@pytest.mark.parametrize("size", [(1280, 680), (911, 470)])
def test_what_grows_from_the_compact_bar_stays_in_a_low_window(page: Page, size, part):
    """Above the bar, or below it when the bar is parked near the top: never out of the window, every control in reach."""
    _mount_compact_export_surface(page)
    page.set_viewport_size({"width": size[0], "height": size[1]})
    page.evaluate(PARK_BAR, {"top": 60, "middle": size[1] // 2, "bottom": size[1] - 100}[part])
    page.wait_for_timeout(300)

    def check(parts: str, controls: int) -> None:
        seen = page.evaluate(STACK_REACH, parts)
        assert seen["parts"] >= 1 and seen["controls"] >= controls and seen["missed"] == [], seen
        assert seen["top"] >= 0 and seen["bottom"] <= seen["win"], seen
        below = seen["top"] >= seen["bar"][1]
        assert below if part == "top" else seen["bottom"] <= seen["bar"][0], seen

    check(".compact-export-history-scroll, .compact-export-history-controls", 6)
    page.locator(".compact-export-history-export").click()
    page.wait_for_selector(".compact-export-preview-frame")
    page.wait_for_timeout(250)
    check(".compact-export-preview-region", 8)
    assert page.locator(".compact-export-preview-stage").bounding_box()["height"] >= 118

    page.evaluate(
        """() => {
            localStorage.setItem('neko.reactChatWindow.compactExportHistoryOpen', 'false');
            const root = document.getElementById('react-chat-window-root');
            window.NekoChatWindow.unmountChatWindow?.(root);
            const question = (n) => ({ id: 'q' + n, question: '第 ' + n + ' 个问题，选一个就好？', options: [{ label: '第一种' }, { label: '第二种' }, { label: '都不要' }] });
            window.NekoChatWindow.mountChatWindow(root, {
                title: '小八', userName: '你', assistantName: '小八', chatSurfaceMode: 'compact', compactChatState: 'input',
                onMessageAction: () => {}, onComposerSubmit: () => {},
                messages: [{ id: 'ask', role: 'system', author: '喵能力', time: '20:13', status: 'sent', blocks: [{
                    type: 'nekopower_ask', taskId: 't', questionId: 'q', title: '发布相册', state: 'pending',
                    question: { kind: 'questions', id: 'q', questions: [1, 2, 3, 4].map(question) } }] }],
            });
        }"""
    )
    page.wait_for_selector(".compact-nekopower-ask-prompt")
    page.wait_for_timeout(300)
    check(".compact-nekopower-ask-prompt", 12)


@pytest.mark.skipif(not BUNDLE_JS.exists(), reason="Built react-neko-chat bundle not present")
@pytest.mark.parametrize("part", ["top", "middle", "bottom"])
def test_the_history_makes_room_for_the_buttons_hanging_from_the_bar(page: Page, part):
    """The buttons hang outside the glass: whichever side each of the two ends up on, they never share the same spot."""
    _mount_compact_export_surface(page)
    page.set_viewport_size({"width": 911, "height": 470})
    page.evaluate(PARK_BAR, {"top": 60, "middle": 235, "bottom": 370}[part])
    page.locator(".compact-input-tool-toggle").click()
    page.wait_for_selector('.compact-tool-hang[data-hang-phase="open"]', state="attached")
    page.wait_for_timeout(300)
    seen = page.evaluate(
        """() => {
            const box = (nodes) => {
                const all = [...nodes].map((el) => el.getBoundingClientRect()).filter((r) => r.height);
                return all.length ? [Math.min(...all.map((r) => r.top)), Math.max(...all.map((r) => r.bottom))] : null;
            };
            return {
                buttons: box(document.querySelectorAll('.compact-tool-hangers .compact-tool-orb')),
                history: box(document.querySelectorAll('.compact-export-history-scroll, .compact-export-history-controls')),
            };
        }"""
    )
    buttons, history = seen["buttons"], seen["history"]
    assert buttons and history, seen
    assert history[1] <= buttons[0] or history[0] >= buttons[1], seen
    for top, bottom in (buttons, history):
        assert top >= 0 and bottom <= 470, seen
    if part == "top":
        assert history[0] >= buttons[1], seen


@pytest.mark.skipif(not BUNDLE_JS.exists(), reason="Built react-neko-chat bundle not present")
def test_full_chat_surface_mobile_narrow_viewport(page: Page):
    """Verify full chat surface has zero horizontal overflow in narrow mobile mode (390x844)."""
    capture_dir = os.environ.get("STELLAR_CAPTURE_DIR")

    for mode in ("light", "dark"):
        _mount_full_surface(page, theme=mode, viewport={"width": 390, "height": 844})
        metrics = page.evaluate(
            """() => {
                const win = document.querySelector('.chat-window.chat-surface-mode-full');
                const list = document.querySelector('.message-list');
                const title = document.querySelector('.window-title').getBoundingClientRect();
                const actions = document.querySelector('#react-chat-window-header-actions').getBoundingClientRect();
                return {
                    winOverflow: win.scrollWidth - win.clientWidth,
                    listOverflow: list.scrollWidth - list.clientWidth,
                    titleRight: title.right,
                    actionsLeft: actions.left,
                };
            }"""
        )
        assert metrics["winOverflow"] <= 1, f"Window horizontal overflow: {metrics}"
        assert metrics["listOverflow"] <= 1, f"Message list horizontal overflow: {metrics}"
        assert metrics["titleRight"] <= metrics["actionsLeft"] + 1, (
            f"Topbar title overlaps header actions: {metrics}"
        )

        if capture_dir:
            out = Path(capture_dir)
            out.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(out / f"full-chat-mobile-{mode}.png"))
