"""Stellar Window (Qingchuang & Xinghui) contract tests for /watch_together.

Renders templates/watch_together.html directly with Jinja2 and serves real
static assets + mocked /api/** responses over Playwright route interception
(no live backend server required).
"""

from __future__ import annotations

import json
import mimetypes
import re
from pathlib import Path
from urllib.parse import urlparse

import jinja2
import pytest
from playwright.sync_api import Page, expect

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = jinja2.Environment(
    loader=jinja2.FileSystemLoader(str(ROOT / "templates")),
    autoescape=jinja2.select_autoescape(["html"]),
)

SVG_COVER = (
    "data:image/svg+xml;charset=utf-8,"
    "%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 640 360'%3E"
    "%3Crect width='640' height='360' fill='%232c4a6e'/%3E"
    "%3Ccircle cx='320' cy='180' r='80' fill='%23f3a45b'/%3E%3C/svg%3E"
)

MOCK_ANALYSES = [
    {
        "job": "job-cat-1",
        "version": "v1",
        "title": "橘猫半夜偷开零食柜现场被抓包，全程理直气壮！",
        "cover": SVG_COVER,
        "duration": 154,
        "reactions": 14,
        "status": "ready",
    },
    {
        "job": "job-ramen-2",
        "version": "v1",
        "title": "深夜拉面店一碗溏心蛋的诞生",
        "cover": SVG_COVER,
        "duration": 138,
        "reactions": 11,
        "status": "ready",
    },
]

MOCK_LOADED = {
    "id": "job-cat-1",
    "version": "v1",
    "bvid": "BV1GJ411x7h7",
    "title": "橘猫半夜偷开零食柜现场被抓包，全程理直气壮！",
    "cover": SVG_COVER,
    "video": "",
    "duration": 154,
    "voice": "yui-voice",
    "status": "ready",
    "warnings": [],
    "warning_keys": [],
    "usage": {
        "input_tokens": 12480,
        "output_tokens": 1120,
        "total_tokens": 13600,
        "calls": [{"input_tokens": 12480, "output_tokens": 1120, "total_tokens": 13600}],
    },
    "events": [
        {"at": 14, "duration": 3, "text": "等等，它开柜门之前居然还先回头瞅了一眼监控？！"},
        {"at": 46, "duration": 3, "text": "这爪子伸进去掏冻干的熟练度，绝对不是第一次作案！"},
    ],
}

MOCK_WATCHES = [
    {
        "job": "job-cat-1",
        "title": "橘猫半夜偷开零食柜现场被抓包，全程理直气壮！",
        "completed": True,
        "progress": 154,
        "last_watched": "2026-12-13T16:40:00Z",
    }
]


def _mime_type(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in (".js", ".mjs", ".cjs"):
        return "application/javascript; charset=utf-8"
    if ext == ".css":
        return "text/css; charset=utf-8"
    if ext == ".json":
        return "application/json; charset=utf-8"
    if ext == ".webp":
        return "image/webp"
    if ext == ".svg":
        return "image/svg+xml"
    guessed, _ = mimetypes.guess_type(str(path))
    return guessed or "application/octet-stream"


def _mount_watch_together(
    page: Page,
    *,
    theme: str = "light",
    viewport: tuple[int, int] = (1440, 900),
    lang: str = "zh-CN",
    prep_stages: list[dict] | None = None,
    analyses: list[dict] | None = None,
    discover_result: dict | None = None,
) -> dict:
    """Mount templates/watch_together.html with mocked APIs and real static assets."""
    page.set_viewport_size({"width": viewport[0], "height": viewport[1]})
    errors: list[str] = []
    failed_requests: list[str] = []
    discover_payloads: list[dict] = []
    prep_queue = list(prep_stages or [])
    history_rows = list(MOCK_ANALYSES if analyses is None else analyses)

    page.on("pageerror", lambda err: errors.append(str(err)))
    page.on(
        "console",
        lambda msg: errors.append(f"console.{msg.type}: {msg.text}")
        if msg.type == "error"
        else None,
    )

    page.add_init_script(
        f"""
        localStorage.setItem('neko-dark-mode', {json.dumps('true' if theme == 'dark' else 'false')});
        localStorage.setItem('neko-ui-language', {json.dumps(lang)});
        """
    )

    html = TEMPLATES.get_template("watch_together.html").render(
        static_asset_version="test-wt",
    )

    def handle_route(route):
        req = route.request
        parsed = urlparse(req.url)
        path = parsed.path

        if path == "/watch_together":
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
            return

        if path.startswith("/static/"):
            rel = path[len("/static/") :]
            file_path = ROOT / "static" / rel
            if file_path.is_file():
                route.fulfill(
                    status=200,
                    content_type=_mime_type(file_path),
                    body=file_path.read_bytes(),
                )
            else:
                failed_requests.append(path)
                route.fulfill(status=404, body="not found")
            return

        if path == "/api/watch-together/history":
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({"analyses": history_rows, "watches": MOCK_WATCHES, "next_offset": None}),
            )
            return
        if path == "/api/watch-together/watches":
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({"watches": MOCK_WATCHES, "next_offset": None}),
            )
            return
        if path == "/api/game/watch-together/character":
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({"lanlan_name": "雪莉", "model_type": "unavailable"}),
            )
            return
        if path.startswith("/api/watch-together/jobs/"):
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(MOCK_LOADED),
            )
            return
        if path == "/api/watch-together/discover":
            if req.post_data:
                discover_payloads.append(json.loads(req.post_data))
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(discover_result if discover_result is not None else {"video": None}),
            )
            return
        if path == "/api/watch-together/prepare":
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({"id": "job-cat-1"}),
            )
            return
        if path.startswith("/api/watch-together/preparation/"):
            state = prep_queue.pop(0) if prep_queue else {"status": "ready", "persistence_complete": True}
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(state),
            )
            return
        if path.startswith("/api/"):
            route.fulfill(status=200, content_type="application/json", body="{}")
            return

        route.abort()

    page.route("**/*", handle_route)
    page.goto(
        f"http://127.0.0.1:48911/watch_together?lanlan_name=%E9%9B%AA%E8%8E%89&ui_lang={lang}",
        wait_until="domcontentloaded",
    )
    expect(page.locator("#companion-name")).to_contain_text("雪莉")
    expect(page.locator("#history")).to_have_attribute("aria-busy", "false")
    return {
        "errors": errors,
        "failed_requests": failed_requests,
        "discover_payloads": discover_payloads,
    }


@pytest.mark.frontend
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_watch_together_dual_theme_shell_typography_and_no_off_theme_colors(
    page: Page, theme: str
) -> None:
    ctx = _mount_watch_together(page, theme=theme)
    actual_theme = page.evaluate("document.documentElement.getAttribute('data-theme')")
    if theme == "dark":
        assert actual_theme == "dark"
    else:
        assert actual_theme in (None, "light")

    # Select first library card so stage head, play hero, up-next strip, and active library border are rendered.
    page.locator("#history .video-card").first.click()
    expect(page.locator("#title")).to_contain_text("橘猫半夜偷开零食柜")
    expect(page.locator("#stage")).to_have_attribute("data-state", "ready")

    # Verify registered font scale [12, 13, 15, 17, 22, 30, 42] and weight <= 500 across visible page text.
    font_violations = page.evaluate(
        """() => {
            const allowedSizes = [12, 13, 15, 17, 22, 30, 42];
            const bad = [];
            for (const node of document.querySelectorAll('body *')) {
                const rect = node.getBoundingClientRect();
                if (rect.width < 1 || rect.height < 1) continue;
                const cs = getComputedStyle(node);
                if (cs.display === 'none' || cs.visibility === 'hidden' || Number(cs.opacity) === 0) continue;
                const text = Array.from(node.childNodes)
                    .filter(n => n.nodeType === 3)
                    .map(n => n.textContent)
                    .join('')
                    .trim();
                if (!text || /^[^\\p{L}\\p{N}]+$/u.test(text)) continue;
                const size = Math.round(parseFloat(cs.fontSize) * 10) / 10;
                const weight = Number(cs.fontWeight);
                if (!allowedSizes.includes(size)) bad.push(`${node.tagName}#${node.id}: size=${size}px (${text.slice(0, 12)})`);
                if (weight > 500) bad.push(`${node.tagName}#${node.id}: weight=${weight} (${text.slice(0, 12)})`);
            }
            return bad;
        }"""
    )
    assert not font_violations, f"Font scale/weight violations in {theme}: {font_violations}"

    # Verify zero off-theme accent leaks (no sky-blue in dark Xinghui; no gold in light Qingchuang).
    off_theme = page.evaluate(
        """(isDark) => {
            const parse = (text) => (String(text).match(/rgba?\\([^)]*\\)/g) || []).map(raw => {
                const p = raw.replace(/rgba?\\(|\\)/g, '').replace(/\\//g, ' ').split(/[\\s,]+/).filter(Boolean).map(Number);
                return { r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1, raw };
            });
            const isOff = (c) => {
                if (!(c.a >= 0.15)) return false;
                const r = c.r / 255, g = c.g / 255, b = c.b / 255;
                const max = Math.max(r, g, b), min = Math.min(r, g, b), l = (max + min) / 2, d = max - min;
                if (d < 0.08) return false;
                const s = d / (1 - Math.abs(2 * l - 1));
                let h = max === r ? ((g - b) / d) % 6 : max === g ? (b - r) / d + 2 : (r - g) / d + 4;
                h = (h * 60 + 360) % 360;
                if (isDark) return h >= 183 && h <= 215 && s >= 0.4 && l >= 0.3 && l <= 0.92;
                return h >= 30 && h <= 58 && s >= 0.45 && l >= 0.35 && l <= 0.92;
            };
            const hits = [];
            for (const node of document.querySelectorAll('body *')) {
                if (node.tagName === 'IMG' || node.tagName === 'CANVAS' || node.tagName === 'VIDEO' || node.closest('dialog:not([open])')) continue;
                const rect = node.getBoundingClientRect();
                if (rect.width < 1 || rect.height < 1) continue;
                const cs = getComputedStyle(node);
                if (cs.display === 'none' || cs.visibility === 'hidden' || Number(cs.opacity) === 0) continue;
                for (const [prop, val] of [['bg', cs.backgroundColor], ['grad', cs.backgroundImage], ['border', cs.borderTopColor], ['color', cs.color]]) {
                    for (const c of parse(val)) {
                        if (isOff(c)) hits.push(`${node.tagName}#${node.id}.${node.className} ${prop}=${c.raw}`);
                    }
                }
            }
            return hits;
        }""",
        theme == "dark",
    )
    assert not off_theme, f"Off-theme colors in {theme}: {off_theme}"

    # Verify avatar drop-shadow sits on outer .wt-avatar-stage (overflow: visible) separate from #avatar mask.
    shadow_contract = page.evaluate(
        """() => {
            const stageCs = getComputedStyle(document.querySelector('.wt-avatar-stage'));
            const avatarCs = getComputedStyle(document.getElementById('avatar'));
            return {
                stageFilter: stageCs.filter,
                stageOverflow: stageCs.overflow,
                avatarFilter: avatarCs.filter,
                avatarMask: avatarCs.webkitMaskImage || avatarCs.maskImage,
            };
        }"""
    )
    assert "drop-shadow" in shadow_contract["stageFilter"]
    assert shadow_contract["stageOverflow"] == "visible"
    assert shadow_contract["avatarFilter"] == "none"
    assert "linear-gradient" in shadow_contract["avatarMask"]

    # Verify speed selector mounts its dropdown inside #stage (so fullscreen top-layer keeps it visible).
    page.locator("#rate-mount .nk-select").click()
    menu_in_stage = page.evaluate(
        """() => {
            const stage = document.getElementById('stage');
            const menu = document.querySelector('.nk-select__menu');
            return Boolean(stage && menu && stage.contains(menu));
        }"""
    )
    assert menu_in_stage, "Speed selector menu must mount inside #stage for fullscreen support"
    page.keyboard.press("Escape")

    # Verify zero horizontal overflow and zero console/asset errors.
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    assert not ctx["failed_requests"], f"Failed static assets: {ctx['failed_requests']}"
    assert not ctx["errors"], f"Console/page errors: {ctx['errors']}"


@pytest.mark.frontend
def test_watch_together_warm_loading_mystique_unified_finder_and_deep_dev_console(page: Page) -> None:
    # Match real backend polling payloads: engine.py provides title/duration/progress during
    # preparation and only exposes local cover after ready/load.
    prep_stages = [
        {
            "status": "running",
            "stage_key": "downloading",
            "progress": 32,
            "title": "橘猫半夜偷开零食柜现场被抓包，全程理直气壮！",
            "duration": 154,
        },
        {
            "status": "running",
            "stage_key": "extractingHotspots",
            "progress": 64,
            "title": "橘猫半夜偷开零食柜现场被抓包，全程理直气壮！",
            "duration": 154,
        },
        {
            "status": "running",
            "stage_key": "synthesizing",
            "progress": 88,
            "title": "橘猫半夜偷开零食柜现场被抓包，全程理直气壮！",
            "duration": 154,
        },
        {
            "status": "running",
            "stage_key": "ready",
            "progress": 100,
            "title": "橘猫半夜偷开零食柜现场被抓包，全程理直气壮！",
            "duration": 154,
        },
        {"status": "ready", "persistence_complete": True},
    ]
    ctx = _mount_watch_together(
        page,
        theme="light",
        prep_stages=prep_stages,
        discover_result={"video": None},
    )

    # 1. Unified finder input: topic vs Bilibili URL detection (wait for response before reading payload).
    url_input = page.locator("#url")
    prepare_btn = page.locator("#prepare-button")
    expect(prepare_btn).to_be_disabled()

    url_input.fill("搞笑猫咪")
    expect(prepare_btn).to_be_disabled()
    expect(page.locator("#wt-finder-detect")).to_contain_text("搞笑猫咪")
    with page.expect_response("**/api/watch-together/discover"):
        page.locator("#discover-button").click()
    assert ctx["discover_payloads"][-1] == {"topic": "搞笑猫咪", "exclude": []}

    url_input.fill("https://www.bilibili.com:443/video/BV1GJ411x7h7")
    expect(prepare_btn).to_be_enabled()
    expect(prepare_btn).to_have_class(re.compile(r"\bnk-btn--primary\b"))

    # 2. Submit URL preparation and verify warm-up 4-step cat-paw journey & zero engineering jargon.
    prepare_btn.click()
    expect(page.locator("#prep-card")).to_be_visible()
    expect(page.locator("#prep-steps .wt-step")).to_have_count(4)
    expect(page.locator("#prep-thumb-wrap")).not_to_be_visible()
    expect(page.locator("#bubble")).not_to_be_empty()

    # Check visible main-page text during warm-up contains zero engineering jargon.
    visible_text = page.locator("main.wt").inner_text()
    for forbidden in ("抽取视频帧", "弹幕热点", "写好反应", "合成反应语音", "条弹幕/分钟", "处反应"):
        assert forbidden not in visible_text, f"Engineering jargon leaked onto stage: {forbidden}"

    # Wait until the final mocked poll finishes and loads the video into ready state.
    expect(page.locator("#stage")).to_have_attribute("data-state", "ready", timeout=10000)
    expect(page.locator("#cue-count")).to_contain_text("2:34")
    assert "处反应" not in page.locator("main.wt").inner_text()

    # 3. Developer console is deeply hidden by default and opens cleanly via two-step gate.
    expect(page.locator("#dev-console-dialog")).not_to_be_visible()
    expect(page.locator("#events")).not_to_be_visible()
    expect(page.locator("#watches")).not_to_be_visible()
    expect(page.locator("#usage")).not_to_be_visible()

    gate_opacity = page.evaluate("parseFloat(getComputedStyle(document.getElementById('wt-dev-gate')).opacity)")
    assert gate_opacity < 0.5, f"Developer gate should be muted by default, got {gate_opacity}"

    page.locator("#wt-dev-gate > summary").click()
    expect(page.locator("#btn-open-dev-console")).to_be_visible()
    page.locator("#btn-open-dev-console").click()
    expect(page.locator("#dev-console-dialog")).to_be_visible()
    expect(page.locator("#events button")).to_have_count(2)

    # Switch Developer Console tabs: watches & usage.
    page.locator('[data-dev-tab="watches"]').click()
    expect(page.locator("#watches")).to_be_visible()
    expect(page.locator("#watches")).to_contain_text("橘猫半夜偷开零食柜")

    page.locator('[data-dev-tab="usage"]').click()
    expect(page.locator("#usage")).to_be_visible()
    expect(page.locator("#usage")).to_contain_text("12480")
    expect(page.locator("#voice-label")).to_contain_text("yui-voice")

    page.locator("#btn-close-dev-console").click()
    expect(page.locator("#dev-console-dialog")).not_to_be_visible()

    # 4. Narrow screen layout has zero horizontal overflow.
    page.set_viewport_size({"width": 820, "height": 900})
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    assert not ctx["errors"], f"Console/page errors: {ctx['errors']}"
