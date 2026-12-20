"""Task HUD (agent HUD) motion contracts, on a real browser page.

The HUD's look and motion were settled on a design page (2026-12-09) and moved into the product
(static/agent-hud/agent-hud-view.js, static/css/agent-task-hud.css, static/common-ui-hud.js).
These tests load those files as the home page does, with no backend (the page is served from
the repository through Playwright's routing, and the answer endpoint is answered locally), and
check what people see while it moves:

- there is one bubble, and sweeping the pointer along the cats does not make it blink;
- the shell changes shape continuously: one stroke, of one width, from the sill to the panel;
- an answered question folds away over time, and the rows below it move up without a jump;
- a press right after an answer does not answer the next question that slid under the pointer;
- rows show up in order of their distance from the sill, in both themes, opening down and up;
- with reduced motion everything is in place at once;
- a notice meant for the HUD alone is said in the one bubble and leaves; with no task it comes
  out by itself to say it, without changing whether the user keeps the panel open;
- the #agent-task-hud frame holds every visible part (the desktop shell reads only its box),
  takes no pointer itself, and is gone when no task is left.

Styles are read property by property (no shorthands). Run with the bundled Chromium and with
the system Chrome (``--browser-channel chrome``).
"""

import json
import mimetypes
import time
from pathlib import Path
from urllib.parse import urlparse

import pytest
from playwright.sync_api import Page

ROOT = Path(__file__).resolve().parents[2]
ORIGIN = "http://hud.test"

PAGE_HTML = """<!doctype html>
<html lang="zh-CN"%THEME%>
<head>
<meta charset="utf-8">
<link rel="stylesheet" href="/static/css/neko-ui.css">
<link rel="stylesheet" href="/static/css/neko-avatar-menu.css">
<link rel="stylesheet" href="/static/css/agent-task-hud.css">
<style>html, body { margin: 0; width: 100%; height: 100%; background: #ffffff; overflow: hidden; }</style>
</head>
<body class="nk-dialogs">
<script>
  try { localStorage.clear(); localStorage.setItem('agent-task-hud-collapsed-v2', '%COLLAPSED%'); } catch (_) {}
  window.showConfirm = async () => true;
</script>
<script src="/static/avatar/avatar-ui-icons.js"></script>
<script src="/static/neko-ui.js"></script>
<script src="/static/dist/app-shell/neko-agent-hud.iife.js"></script>
<script src="/static/dist/app-shell/init.js" data-init-domain="app-nekopower-ask"></script>
<script src="/static/agent-hud/agent-hud-view.js"></script>
<script src="/static/common-ui-hud.js"></script>
</body>
</html>
"""


def _ago(seconds):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - seconds))


def _familiar(preset):
    return {"session_id": "fam-" + preset, "preset": preset, "title": "", "level": 3}


def _ask_task(task_id, preset, title, question):
    return {"id": task_id, "type": "task_agent", "status": "waiting_user", "start_time": _ago(40),
            "params": {"description": title}, "familiar": _familiar(preset), "question": question}


def _run_task(task_id, preset, title, doing="正在做", milestone=""):
    return {"id": task_id, "type": "task_agent", "status": "running", "start_time": _ago(90),
            "params": {"description": title}, "familiar": _familiar(preset), "doing": doing, "milestone": milestone}


def _options_question(qid, text, options):
    return {"id": qid, "kind": "questions", "questions": [{"question": text, "options": [{"label": o} for o in options]}]}


ASK_A = _ask_task("w1", "messenger", "设一个明天的喝水提醒", _options_question("q-w1", "明天的提醒定在几点？", ["早上 8 点", "中午 12 点", "晚上 8 点"]))
ASK_B = _ask_task("m3", "worker", "清理桌面上的截图",
                  {"id": "q-m3", "kind": "permission", "options": ["always", "session", "once", "deny"], "line": "删除 8 张一个月前的截图"})
RUN_A = _run_task("a1", "general", "整理下载文件夹", "正在按文件类型分组", "已经找出 23 个重复的安装包")
RUN_B = _run_task("m2", "scout", "查一下明天的天气", "正在对比三个天气网站", "两个网站都说多云")
PLUGIN = {"id": "p1", "type": "user_plugin", "status": "running", "start_time": _ago(12),
          "params": {"description": "查一下明天的天气", "plugin_id": "weather", "plugin_name": "天气查询"}, "step": 2, "step_total": 5}
DONE = {"id": "e6", "type": "task_agent", "status": "completed", "params": {"description": "把本周的待办整理成清单"},
        "familiar": _familiar("planner"), "outcome_brief": "清单写好了，一共 9 项"}
QUEUED = {"id": "q1", "type": "task", "status": "queued", "params": {"description": "给这周的周报列一个提纲"}}


def _open_harness(page: Page, theme="light", collapsed=True, posts=None, reduce=False, size=(1280, 800)):
    for name in ("neko-agent-hud.iife.js", "init.js"):
        assert (ROOT / "static/dist/app-shell" / name).is_file(), (
            f"Missing static/dist/app-shell/{name}: run npm ci and npm run build in frontend/app-shell first")
    page.set_viewport_size({"width": size[0], "height": size[1]})
    if reduce:
        page.emulate_media(reduced_motion="reduce")
    html = PAGE_HTML.replace("%THEME%", ' data-theme="dark"' if theme == "dark" else "").replace("%COLLAPSED%", "true" if collapsed else "false")

    def route(request_route):
        request = request_route.request
        path = urlparse(request.url).path
        if path == "/":
            request_route.fulfill(content_type="text/html; charset=utf-8", body=html)
            return
        if path.startswith("/api/"):
            if request.method != "GET" and posts is not None:
                posts.append({"path": path, "body": request.post_data})
            request_route.fulfill(status=200, content_type="application/json", body=json.dumps({"success": True}))
            return
        asset = ROOT / path.lstrip("/")
        if asset.is_file():
            mime = mimetypes.guess_type(asset.name)[0] or "application/octet-stream"
            if asset.suffix == ".webp":
                mime = "image/webp"
            if mime.startswith("text/") or mime == "application/javascript":
                mime += "; charset=utf-8"
            request_route.fulfill(status=200, body=asset.read_bytes(), content_type=mime)
            return
        request_route.fulfill(status=404, body=b"")

    page.route(f"{ORIGIN}/**", route)
    page.goto(f"{ORIGIN}/", wait_until="load")
    page.wait_for_function("() => !!(window.AgentHUD && window.NekoHudView && window.NekoUI)")


def _feed(page: Page, tasks):
    page.evaluate(
        """(list) => {
            window._agentTaskMap = new Map(list.map((t) => [t.id, t]));
            const all = Array.from(window._agentTaskMap.values());
            window.AgentHUD.showAgentTaskHUD();
            window.AgentHUD.updateAgentTaskHUD({ success: true, tasks: all });
        }""",
        tasks,
    )
    page.wait_for_function("() => !!(window.AgentHUD._view && window.AgentHUD._view.isShown())")
    _settle(page)


def _settle(page: Page, ms=200):
    page.wait_for_timeout(ms)
    page.wait_for_function("() => { const v = window.AgentHUD._view; return v && !v.isMoving() && !v.isMorphing() && !v.isAnswering(); }", timeout=8000)
    page.wait_for_timeout(60)


def _seats(page: Page):
    return page.evaluate(
        """() => {
            const r = document.querySelector('.nkm').getBoundingClientRect();
            return window.AgentHUD._view.debugSeats().map((s) => ({ key: s.key, x: r.left + s.x, y: r.top - 22, ask: s.ask }));
        }"""
    )


def _start_sampler(page: Page, script: str):
    """Start sampling in the page every 20 ms; `script` is the body of a function returning one sample."""
    page.evaluate(
        """(body) => {
            const take = new Function(body);
            window.__samples = [];
            const t0 = performance.now();
            window.__sampler = setInterval(() => { try { window.__samples.push(Object.assign({ t: performance.now() - t0 }, take())); } catch (e) { window.__samples.push({ t: performance.now() - t0, error: String(e) }); } }, 20);
        }""",
        script,
    )


def _stop_sampler(page: Page):
    return page.evaluate("() => { clearInterval(window.__sampler); return window.__samples; }")


@pytest.mark.frontend
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_one_bubble_and_sweeping_along_the_cats_does_not_make_it_blink(page: Page, theme):
    _open_harness(page, theme=theme)
    _feed(page, [ASK_A, ASK_B, RUN_A, PLUGIN])
    seats = _seats(page)
    y = seats[0]["y"]
    page.mouse.move(seats[0]["x"] - 160, y)
    page.wait_for_timeout(450)
    xs = list(range(int(seats[0]["x"]) - 20, int(seats[-1]["x"]) + 21, 4))
    shown = []
    for x in xs + xs[::-1]:
        page.mouse.move(x, y)
        state = page.evaluate(
            """() => {
                const d = window.AgentHUD._view.debugBubble();
                return { bubbles: document.querySelectorAll('.nkm-bub').length, shown: d.shown && d.v['--bv'] > .05,
                         visiblePages: d.pages.filter((p) => p.pv > .05).length };
            }"""
        )
        assert state["bubbles"] == 1
        # Two pages only while the content cross-fades as the bubble slides to the next cat.
        assert state["visiblePages"] <= 2
        shown.append("1" if state["shown"] else "0")
    trace = "".join(shown).lstrip("0")
    # A cat asks, so the bubble is up from the start; while the pointer stays on the row of cats it
    # slides from cat to cat and is never gone in between.
    assert trace and "0" not in trace, "".join(shown)


@pytest.mark.frontend
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_the_shell_changes_shape_continuously_with_one_stroke(page: Page, theme):
    _open_harness(page, theme=theme)
    _feed(page, [RUN_A, RUN_B, PLUGIN])
    sample = """
        const wrap = document.querySelector('.nkm-panelwrap');
        const cs = getComputedStyle(wrap);
        const base = document.querySelectorAll('.nkm-edge rect.nkm-edge__base');
        const panel = document.querySelector('.nkm-panel');
        return {
            strokes: base.length,
            width: base.length ? getComputedStyle(base[0]).strokeWidth : '',
            panelBorder: getComputedStyle(panel).borderTopColor,
            frame: document.timeline.currentTime,
            ib: parseFloat(cs.getPropertyValue('--nkm-ib')),
            ir: parseFloat(cs.getPropertyValue('--nkm-ir')),
        };
    """
    for target in ("open", "close"):
        # The HUD cancels its own animations at commit, so retain the edge track on the click.
        page.evaluate(
            """() => {
                const wrap = document.querySelector('.nkm-panelwrap');
                const edge = () => parseFloat(getComputedStyle(wrap).getPropertyValue('--nkm-ib'));
                const before = edge();
                document.querySelector('.nkm-star').addEventListener('click', () => {
                    const track = wrap.getAnimations().find(a => a.effect.getKeyframes().some(k => '--nkm-ib' in k));
                    const motion = window.__shellEdge = { before, first: edge(), edge, track };
                    track.ready.then(() => { motion.start = track.startTime; });
                }, { once: true });
            }"""
        )
        _start_sampler(page, sample)
        page.click(".nkm-star")
        page.wait_for_timeout(1700)
        samples = _stop_sampler(page)
        _settle(page)
        assert all("error" not in s for s in samples), samples[:3]
        assert len(samples) > 20
        # One stroke, of one width, all the way; the panel draws no border of its own.
        assert {s["strokes"] for s in samples} == {1}
        assert len({s["width"] for s in samples}) == 1
        assert all(s["panelBorder"].replace(" ", "") in ("rgba(0,0,0,0)", "transparent") for s in samples)
        live = [s["ib"] for s in samples]
        travel = max(live) - min(live)
        assert travel > 100
        # Fill gaps left by a busy timer with the actual animation at 20 ms intervals.
        # Check the curve alone and with the live frames, so an override during playback still fails.
        paths = page.evaluate(
            """(live) => {
                const { before, first, edge, track, start } = window.__shellEdge;
                if (!Number.isFinite(start)) throw new Error('HUD shell animation never started');
                const after = edge();
                const timed = [];
                try {
                    for (let t = 0; t < 1700; t += 20) {
                        track.currentTime = t * track.playbackRate;
                        timed.push({ frame: start + t, ib: edge() });
                    }
                } finally {
                    track.cancel();
                    delete window.__shellEdge;
                }
                const path = points => [before, first, ...points.map(p => p.ib), after];
                return [path(timed), path(timed.concat(live).sort((a, b) => a.frame - b.frame))];
            }""",
            samples,
        )
        for values in paths:
            steps = [abs(b - a) for a, b in zip(values, values[1:])]
            assert max(steps) < travel * 0.45, (target, max(steps), travel)
            moving = [d for d in steps if d > 0.5]
            assert len(moving) >= 5
    assert page.evaluate("() => document.querySelector('.nkm').dataset.state") == "closed"


@pytest.mark.frontend
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_an_answered_question_folds_away_and_the_rows_below_move_up_smoothly(page: Page, theme):
    posts = []
    _open_harness(page, theme=theme, collapsed=False, posts=posts)
    _feed(page, [ASK_A, RUN_A, RUN_B])
    page.mouse.move(5, 5)
    button = page.evaluate(
        """() => {
            const view = window.AgentHUD._view;
            const nextRow = () => document.querySelector('.nkh-item[data-task-id="a1"] .nkh-row');
            const before = nextRow().getBoundingClientRect().top;
            const button = document.querySelector('.nkh-ask .nkh-askbox .nk-btn');
            const rect = button.getBoundingClientRect();
            view.setDebugHook(({ anims }) => {
                view.setDebugHook(null);
                const row = nextRow();
                const tracks = anims.filter(a => a.effect.target.contains(row));
                window.__answerFold = {
                    before, tracks, started: performance.now(),
                    lit: button.classList.contains('is-chosen'),
                    first: row.getBoundingClientRect().top,
                };
            });
            return [rect.left + rect.width / 2, rect.top + rect.height / 2];
        }"""
    )
    page.mouse.move(button[0], button[1], steps=4)
    page.mouse.click(button[0], button[1])
    page.wait_for_function(
        """() => window.__answerFold && !window.AgentHUD._view.isMorphing()
            && !window.AgentHUD._view.isAnswering() && !document.querySelector('.nkh-ask')""",
        timeout=8000,
    )
    assert len([p for p in posts if p["path"].endswith("/answer")]) == 1
    # Let the browser finish the real fold first. A timer can miss several frames under load.
    # Seek the original Web Animations on the settled row at exact 20 ms playback intervals.
    fold = page.evaluate(
        """() => {
            const { before, first, tracks, started, lit } = window.__answerFold;
            const elapsed = performance.now() - started;
            const row = document.querySelector('.nkh-item[data-task-id="a1"] .nkh-row');
            const after = row.getBoundingClientRect().top;
            const end = Math.max(0, ...tracks.map(a => a.effect.getComputedTiming().endTime / a.playbackRate));
            if (!Number.isFinite(end)) throw new Error('Invalid HUD fold duration');
            const samples = [{ t: 0, top: before }];
            try {
                for (let t = 0; t < end; t += 20) {
                    for (const a of tracks) a.currentTime = t * a.playbackRate;
                    samples.push({ t, top: row.getBoundingClientRect().top });
                }
            } finally {
                tracks.forEach(a => a.cancel());
                delete window.__answerFold;
            }
            samples.push({ t: end, top: after });
            return { before, first, after, lit, elapsed, samples };
        }"""
    )
    assert fold["lit"] and abs(fold["first"] - fold["before"]) <= 0.3
    travel = fold["before"] - fold["after"]
    assert travel > 40
    samples = fold["samples"]
    steps = [(abs(b["top"] - a["top"]), b["t"] - a["t"]) for a, b in zip(samples, samples[1:])]
    largest = max(distance for distance, _ in steps)
    assert largest < travel * 0.45, (largest, travel)
    assert sum(dt for distance, dt in steps if distance > 0.3) >= 150
    assert fold["elapsed"] >= 150


@pytest.mark.frontend
def test_a_press_right_after_an_answer_does_not_answer_the_next_question(page: Page):
    posts = []
    _open_harness(page, posts=posts)
    _feed(page, [ASK_A, ASK_B, RUN_A])
    seats = _seats(page)
    asking = [s for s in seats if s["ask"]]
    page.mouse.move(asking[0]["x"], asking[0]["y"])
    page.wait_for_timeout(500)
    first = page.evaluate(
        """() => { const b = document.querySelector('.nkm-bub__page:not(.is-leaving) .nkh-askbox .nk-btn'); const r = b.getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2, q: b.closest('.nkh-askbox').dataset.qid }; }"""
    )
    page.mouse.move(first["x"], first["y"], steps=6)
    page.mouse.click(first["x"], first["y"])
    # The bubble slides to the next cat that asks: press its first answer as soon as it is there.
    page.wait_for_function(
        """(q) => { const b = document.querySelector('.nkm-bub__page:not(.is-leaving) .nkh-askbox'); return b && b.dataset.qid !== q; }""",
        arg=first["q"], timeout=3000,
    )
    second = page.evaluate(
        """() => { const b = document.querySelector('.nkm-bub__page:not(.is-leaving) .nkh-askbox .nk-btn'); const r = b.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }"""
    )
    page.mouse.move(second[0], second[1])
    page.mouse.click(second[0], second[1])
    page.wait_for_timeout(200)
    answers = [p for p in posts if p["path"].endswith("/answer")]
    assert [a["path"] for a in answers] == ["/api/agent/commissions/w1/answer"]
    # Once the moment has passed, the next question is answered as usual.
    page.wait_for_timeout(900)
    page.mouse.move(second[0] + 1, second[1])
    page.mouse.click(second[0], second[1])
    page.wait_for_timeout(600)
    answers = [p for p in posts if p["path"].endswith("/answer")]
    assert [a["path"] for a in answers] == ["/api/agent/commissions/w1/answer", "/api/agent/commissions/m3/answer"]


@pytest.mark.frontend
@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("direction", ["down", "up"])
def test_rows_show_up_in_order_of_their_distance_from_the_sill(page: Page, theme, direction):
    _open_harness(page, theme=theme)
    _feed(page, [RUN_A, RUN_B, PLUGIN, DONE, QUEUED])
    if direction == "up":
        page.evaluate("() => window.AgentHUD._view.place(700, window.innerHeight - 40)")
    else:
        page.evaluate("() => window.AgentHUD._view.place(700, 80)")
    _settle(page)
    _start_sampler(page, """
        const out = {};
        document.querySelectorAll('#agent-task-list > .nkh-item').forEach((item) => {
            const main = item.querySelector('.nkh-main');
            out[item.dataset.taskId] = parseFloat(getComputedStyle(main).opacity);
        });
        return { rows: out, state: document.querySelector('.nkm').dataset.state };
    """)
    page.click(".nkm-star")
    page.wait_for_timeout(1800)
    samples = _stop_sampler(page)
    _settle(page)
    assert page.evaluate("() => window.AgentHUD._view.debugPlace().dir") == direction
    sill = page.evaluate("() => { const r = document.querySelector('.nkm').getBoundingClientRect(); return r.top; }")
    distance = page.evaluate(
        """(sill) => Object.fromEntries([...document.querySelectorAll('#agent-task-list > .nkh-item')].map((item) => {
            const r = item.getBoundingClientRect();
            return [item.dataset.taskId, Math.min(Math.abs(r.top - sill), Math.abs(r.bottom - sill))];
        }))""",
        sill,
    )
    # Only from the moment the shell starts to open: while closed the list is hidden as a whole, and the rows
    # inside it read as fully there.
    moving = [i for i, sample in enumerate(samples) if sample.get("state") == "moving"]
    assert moving, "the shell never moved"
    first_seen = {}
    for sample in samples[moving[0]:]:
        for key, opacity in sample["rows"].items():
            if key not in first_seen and opacity > 0.5:
                first_seen[key] = sample["t"]
    assert set(first_seen) == set(distance)
    by_distance = sorted(distance, key=lambda key: distance[key])
    times = [first_seen[key] for key in by_distance]
    # Nearer first; one sampling step of slack. And not all at once: the farthest comes clearly after the nearest.
    assert all(b >= a - 20 for a, b in zip(times, times[1:])), list(zip(by_distance, times))
    assert times[-1] - times[0] >= 60, list(zip(by_distance, times))


@pytest.mark.frontend
def test_with_reduced_motion_it_is_in_place_at_once(page: Page):
    _open_harness(page, reduce=True)
    _feed(page, [ASK_A, RUN_A, PLUGIN])
    page.click(".nkm-star")
    state = page.evaluate(
        """() => ({ state: document.querySelector('.nkm').dataset.state,
                    running: document.querySelector('#agent-task-hud').getAnimations({ subtree: true }).filter((a) => a.playState === 'running').length,
                    ib: parseFloat(getComputedStyle(document.querySelector('.nkm-panelwrap')).getPropertyValue('--nkm-ib')) })"""
    )
    assert state == {"state": "open", "running": 0, "ib": 0}
    page.click(".nkh-fold")
    assert page.evaluate("() => document.querySelector('.nkm').dataset.state") == "closed"


@pytest.mark.frontend
def test_the_frame_holds_every_visible_part_takes_no_pointer_and_goes_with_the_last_task(page: Page):
    _open_harness(page)
    _feed(page, [ASK_A, RUN_A, PLUGIN])
    check = """() => {
        const hud = document.getElementById('agent-task-hud');
        const box = hud.getBoundingClientRect();
        const parts = [...hud.querySelectorAll('.nkm-star, .nkm-seat, .nkm-bub__glass, .nkm-tag')]
            .filter((el) => getComputedStyle(el).visibility !== 'hidden' && getComputedStyle(el).display !== 'none')
            .map((el) => el.getBoundingClientRect()).filter((r) => r.width > 0 && r.height > 0);
        if (document.querySelector('.nkm').dataset.state === 'open') parts.push(document.querySelector('.nkm-panel').getBoundingClientRect());
        const outside = parts.filter((r) => r.left < box.left - 1 || r.top < box.top - 1 || r.right > box.right + 1 || r.bottom > box.bottom + 1);
        return { outside: outside.length, parts: parts.length, pointer: getComputedStyle(hud).pointerEvents,
                 star: getComputedStyle(document.querySelector('.nkm-star')).pointerEvents, display: hud.style.display };
    }"""
    closed = page.evaluate(check)
    assert closed["parts"] >= 4 and closed["outside"] == 0, closed
    assert closed["pointer"] == "none" and closed["star"] == "auto"
    page.click(".nkm-star")
    _settle(page, 1500)
    opened = page.evaluate(check)
    assert opened["outside"] == 0, opened
    # The last task is gone: the shell goes back into the star and the frame is taken out.
    page.evaluate(
        """() => { window._agentTaskMap = new Map(); window.AgentHUD.updateAgentTaskHUD({ success: true, tasks: [] }); }"""
    )
    page.wait_for_function("() => document.getElementById('agent-task-hud').style.display === 'none'", timeout=6000)


@pytest.mark.frontend
def test_the_frame_follows_the_panel_when_its_content_grows_after_layout(page: Page):
    # Plugin pages arrive after the panel was laid out; the desktop shell only reads the frame's box.
    _open_harness(page)
    _feed(page, [RUN_A, PLUGIN])
    page.click(".nkm-star")
    _settle(page, 1500)
    page.evaluate(
        """() => {
            const view = window.AgentHUD._view;
            view.setContentMode(true);
            const tall = document.createElement('div');
            tall.style.height = '260px';
            view.slots.content.appendChild(tall);
        }"""
    )
    page.wait_for_timeout(300)
    box = page.evaluate(
        """() => {
            const hud = document.getElementById('agent-task-hud').getBoundingClientRect();
            const panel = document.querySelector('.nkm-panel').getBoundingClientRect();
            return { hudBottom: hud.bottom, panelBottom: panel.bottom, panelHeight: panel.height };
        }"""
    )
    assert box["panelHeight"] > 260, box
    assert box["panelBottom"] <= box["hudBottom"] + 1, box


@pytest.mark.frontend
def test_hiding_folds_into_the_star_without_fading_the_glass_and_showing_unfolds(page: Page):
    # Dark glass fading over a light desktop goes through gray, so hiding (switch off, goodbye) never fades:
    # the frame is cut back to the star, then taken out; showing it again unfolds from the star.
    _open_harness(page, theme="dark", collapsed=False)
    _feed(page, [RUN_A, PLUGIN])
    sample = """
        const hud = document.getElementById('agent-task-hud');
        return { display: hud.style.display, opacity: getComputedStyle(hud).opacity,
                 panel: getComputedStyle(document.querySelector('.nkm-panel')).opacity, clip: getComputedStyle(hud).clipPath };
    """
    _start_sampler(page, sample)
    page.evaluate("() => window.AgentHUD.hideAgentTaskHUD()")
    page.wait_for_function("() => document.getElementById('agent-task-hud').style.display === 'none'", timeout=4000)
    hiding = [s for s in _stop_sampler(page) if s.get("display") != "none"]
    assert hiding, "the frame was taken out at once"
    assert all(s["opacity"] == "1" and s["panel"] == "1" for s in hiding), hiding
    assert any(s["clip"] not in ("none", "") for s in hiding), hiding
    assert page.evaluate("() => document.getElementById('agent-task-hud').style.opacity") == "0"

    _start_sampler(page, sample)
    page.evaluate("() => window.AgentHUD.showAgentTaskHUD()")
    page.wait_for_timeout(900)
    showing = [s for s in _stop_sampler(page) if s.get("display") != "none"]
    assert showing and all(s["opacity"] == "1" and s["panel"] == "1" for s in showing), showing
    assert any(s["clip"] not in ("none", "") for s in showing), showing
    assert showing[-1]["clip"] in ("none", ""), showing[-1]


@pytest.mark.frontend
def test_going_away_by_itself_keeps_the_open_or_closed_the_user_chose(page: Page):
    # Opened by the user; the last task leaves, so the HUD closes and goes on its own. That close is not the
    # user's choice: it is not saved, and the next tasks come with the HUD open as the user left it.
    _open_harness(page, collapsed=False)
    _feed(page, [RUN_A])
    assert page.evaluate("() => window.AgentHUD._view.isOpen()") is True
    page.evaluate("() => { window._agentTaskMap = new Map(); window.AgentHUD.updateAgentTaskHUD({ success: true, tasks: [] }); }")
    page.wait_for_function("() => document.getElementById('agent-task-hud').style.display === 'none'", timeout=6000)
    assert page.evaluate("() => localStorage.getItem('agent-task-hud-collapsed-v2')") == "false"
    _feed(page, [RUN_B])
    assert page.evaluate("() => window.AgentHUD._view.isOpen()") is True


@pytest.mark.frontend
def test_turned_off_it_folds_away_once_while_the_tasks_keep_coming(page: Page):
    # With the switch off, every update of the tasks asks it to hide again; it goes on folding, not from the start.
    _open_harness(page, collapsed=False)
    _feed(page, [RUN_A, PLUGIN])
    page.evaluate(
        """() => {
            localStorage.setItem('neko-agent-taskhud-visible', 'false');
            window.AgentHUD.hideAgentTaskHUD();
            window.__ticks = setInterval(() => {
                const all = Array.from(window._agentTaskMap.values());
                window.AgentHUD.updateAgentTaskHUD({ success: true, tasks: all });
            }, 40);
        }"""
    )
    try:
        page.wait_for_function("() => document.getElementById('agent-task-hud').style.display === 'none'", timeout=2500)
    finally:
        page.evaluate("() => clearInterval(window.__ticks)")


@pytest.mark.frontend
def test_by_the_right_edge_the_bubble_stays_in_the_window_pointing_at_its_cat(page: Page):
    _open_harness(page)
    _feed(page, [ASK_A])
    page.evaluate("() => window.AgentHUD._view.place(window.innerWidth - 4, 300)")
    _settle(page, 400)
    box = page.evaluate(
        """() => {
            const glass = document.querySelector('.nkm-bub__glass') || document.querySelector('.nkm-bub');
            const g = glass.getBoundingClientRect();
            const cat = document.querySelector('.nkm-seat').getBoundingClientRect();
            const tail = parseFloat(document.querySelector('.nkm-bub').style.getPropertyValue('--tx'));
            const left = parseFloat(document.querySelector('.nkm-bub').style.getPropertyValue('--bx'));
            const star = document.querySelector('.nkm-star').getBoundingClientRect();
            return { right: g.right, width: innerWidth, catX: cat.left + cat.width / 2,
                     tailX: star.left + star.width / 2 + left + tail };
        }"""
    )
    assert box["right"] <= box["width"] + 1, box
    assert abs(box["tailX"] - box["catX"]) <= 24, box


@pytest.mark.frontend
def test_a_cat_on_the_sill_takes_the_keyboard(page: Page):
    _open_harness(page)
    _feed(page, [RUN_A, RUN_B])
    shown = "() => { const d = window.AgentHUD._view.debugBubble(); return !!(d.shown && d.v['--bv'] > .05); }"
    assert page.evaluate(shown) is False
    page.focus(".nkm-seat")
    page.keyboard.press("Enter")
    _settle(page, 500)
    assert page.evaluate(shown) is True


@pytest.mark.frontend
def test_a_task_done_while_it_folds_up_still_says_so_once_folded(page: Page):
    _open_harness(page, collapsed=False)
    _feed(page, [RUN_A, RUN_B])
    page.click(".nkm-star")
    page.wait_for_timeout(60)
    assert page.evaluate("() => window.AgentHUD._view.isMoving()") is True
    page.evaluate("() => window.AgentHUD._view.say('a1', 'all sorted')")
    _settle(page, 1500)
    page.wait_for_function("() => [...document.querySelectorAll('.nkm-bub .nkh-bubble__say')].some((el) => el.textContent === 'all sorted')", timeout=3000)


@pytest.mark.frontend
def test_a_task_coming_while_it_closes_to_go_away_finds_it_open_as_the_user_left_it(page: Page):
    _open_harness(page, collapsed=False)
    _feed(page, [RUN_A])
    page.evaluate("() => { window._agentTaskMap = new Map(); window.AgentHUD.updateAgentTaskHUD({ success: true, tasks: [] }); }")
    page.wait_for_function("() => window.AgentHUD._view.isMoving()", timeout=3000)
    page.evaluate(
        """(t) => {
            window._agentTaskMap = new Map([[t.id, t]]);
            window.AgentHUD.updateAgentTaskHUD({ success: true, tasks: [t] });
        }""",
        RUN_B,
    )
    _settle(page, 2500)
    assert page.evaluate("() => window.AgentHUD._view.isOpen()") is True
    assert page.evaluate("() => localStorage.getItem('agent-task-hud-collapsed-v2')") == "false"


@pytest.mark.frontend
def test_a_press_on_the_star_while_it_closes_to_go_away_does_not_open_an_empty_panel(page: Page):
    # The last task left and the HUD closes on its way out: a press on the star then has nothing to open,
    # and the HUD goes as it would have.
    _open_harness(page, collapsed=False)
    _feed(page, [RUN_A])
    page.evaluate("() => { window._agentTaskMap = new Map(); window.AgentHUD.updateAgentTaskHUD({ success: true, tasks: [] }); }")
    page.wait_for_function("() => window.AgentHUD._view.isMoving()", timeout=3000)
    page.click(".nkm-star")
    page.wait_for_function("() => document.getElementById('agent-task-hud').style.display === 'none'", timeout=6000)
    assert page.evaluate("() => localStorage.getItem('agent-task-hud-collapsed-v2')") == "false"
    _feed(page, [RUN_B])
    assert page.evaluate("() => window.AgentHUD._view.isOpen()") is True


@pytest.mark.frontend
def test_resizing_ends_when_the_window_loses_focus_mid_drag(page: Page):
    # The mouse let go in another window: the resize ends there, and the desktop shell's "dragging" mark goes.
    _open_harness(page, collapsed=False)
    _feed(page, [RUN_A, RUN_B])
    grip = page.evaluate("() => { const r = document.querySelector('.nkm-grip--r').getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }")
    page.mouse.move(grip[0], grip[1])
    page.mouse.down()
    page.mouse.move(grip[0] + 30, grip[1], steps=3)
    assert page.evaluate("() => document.body.classList.contains('neko-agent-hud-dragging')") is True
    page.evaluate("() => window.dispatchEvent(new Event('blur'))")
    assert page.evaluate("() => document.body.classList.contains('neko-agent-hud-dragging')") is False
    width = page.evaluate("() => window.AgentHUD._view.debugPlace().w")
    page.mouse.move(grip[0] + 90, grip[1], steps=3)
    assert page.evaluate("() => window.AgentHUD._view.debugPlace().w") == width
    page.mouse.up()


@pytest.mark.frontend
def test_the_bubble_grows_with_what_is_in_it(page: Page):
    # A line added inside the question in the bubble (an answer not taken says so): the bubble's glass follows.
    _open_harness(page)
    _feed(page, [ASK_A, RUN_A])
    _settle(page, 600)
    before = page.evaluate("() => parseFloat(document.querySelector('.nkm-bub').style.getPropertyValue('--bh'))")
    page.evaluate(
        """() => {
            const box = document.querySelector('.nkm-bub__page:not(.is-leaving) .nkh-askbox');
            const extra = document.createElement('div');
            extra.style.height = '48px';
            box.appendChild(extra);
        }"""
    )
    _settle(page, 900)
    after = page.evaluate(
        """() => ({ bh: parseFloat(document.querySelector('.nkm-bub').style.getPropertyValue('--bh')),
                   page: document.querySelector('.nkm-bub__page:not(.is-leaving)').offsetHeight })"""
    )
    assert after["bh"] >= before + 40, (before, after)
    assert abs(after["bh"] - after["page"]) <= 1, after


ASK_LONG = _ask_task("w9", "messenger", "周五聚餐订位", _options_question(
    "q-w9", "周五的聚餐定在哪家？我按离你家近、人均不超过一百、能坐下六个人筛了一遍，剩下这四家，选一家我就去订位。",
    ["江边那家湘菜馆（人均 78）", "商场四楼的寿喜烧（人均 95）", "老街口的潮汕牛肉火锅（人均 88）", "公司楼下的融合菜（人均 99）"]))
ASK_SETTING = _ask_task("self-settings:1", "general", "换成更安静的说话方式", {
    "id": "self-settings:q1", "kind": "permission", "domain": "self_settings", "category": "self_setting",
    "options": ["once", "deny"], "line": "改她的设置",
    "detail": {"setting_change": {"setting_key": "voice.speed", "risk": "medium", "target_name": "小满", "diffs": [
        {"field": "语速", "before": 1, "after": 0.9}, {"field": "音色", "before": "元气少女", "after": "温柔姐姐"},
        {"field": "主动搭话间隔", "before": "15 秒", "after": "60 秒"},
        {"field": "说话风格", "before": "活泼，句子短，常带语气词", "after": "安静，说完就停，不追问"},
        {"field": "晚上十点以后", "before": "照常", "after": "只在被叫到时回答"}]}}})

# The bubble as it stands, then whether each of its buttons can be brought under the pointer.
BUBBLE_REACH = """async () => {
    const page = document.querySelector('.nkm-bub__page:not(.is-leaving)');
    const g = document.querySelector('.nkm-bub__glass').getBoundingClientRect(), p = page.getBoundingClientRect();
    const out = { top: g.top, bottom: g.bottom, height: g.height, page: p.height, win: innerHeight,
                  tight: page.classList.contains('is-tight'), natural: page.scrollHeight };
    const buttons = [...page.querySelectorAll('button')].filter((b) => b.offsetParent);
    out.buttons = buttons.length;
    out.missed = [];
    for (const b of buttons) {
        const r0 = b.getBoundingClientRect();
        page.scrollTop += (r0.top + r0.height / 2) - (p.top + p.height / 2);
        // the "more below" mark goes once the page has seen the scroll
        await new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)));
        const r = b.getBoundingClientRect();
        const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
        if (!(hit && (hit === b || b.contains(hit)))) out.missed.push([b.textContent, hit && hit.className]);
    }
    page.scrollTop = 0;
    return out;
}"""


@pytest.mark.frontend
@pytest.mark.parametrize("ask", [ASK_LONG, ASK_SETTING], ids=["options", "setting"])
@pytest.mark.parametrize("size", [(1280, 680), (911, 470), (911, 360), (911, 250)])
def test_a_question_in_the_bubble_stays_in_a_low_window_with_every_answer_in_reach(page: Page, size, ask):
    # Wherever the HUD is parked: above the cat, below it, or capped to the roomier side and scrolling.
    _open_harness(page, size=size)
    _feed(page, [ask, RUN_A, RUN_B])
    for part in (0.2, 0.4, 0.5, 0.6, 0.9):
        page.evaluate("(y) => window.AgentHUD._view.place(400, y)", round(size[1] * part))
        _settle(page, 500)
        seen = page.evaluate(BUBBLE_REACH)
        assert seen["top"] >= 0 and seen["bottom"] <= seen["win"], (part, seen)
        assert seen["buttons"] >= 2 and seen["missed"] == [], (part, seen)
        assert abs(seen["height"] - seen["page"]) <= 1.5, (part, seen)


@pytest.mark.frontend
def test_a_capped_bubble_fills_its_glass_again_once_an_error_line_is_gone(page: Page):
    # The glass keeps its size when the line goes; the changes inside have to take the room it leaves.
    _open_harness(page, size=(911, 560))
    _feed(page, [ASK_SETTING, RUN_A])
    page.evaluate("() => window.AgentHUD._view.place(400, 280)")
    _settle(page, 500)
    heights = """() => { const p = document.querySelector('.nkm-bub__page:not(.is-leaving)');
        return { page: p.offsetHeight, tight: p.classList.contains('is-tight'), diffs: p.querySelector('.nkh-ask__diffs').offsetHeight,
                 glass: document.querySelector('.nkm-bub__glass').offsetHeight }; }"""
    before = page.evaluate(heights)
    assert before["tight"] is True and 60 < before["diffs"] < 150, before
    say = "(text) => { document.querySelector('.nkm-bub__page:not(.is-leaving) .nkh-ask__status').textContent = text; }"
    page.evaluate(say, "没有送到，再试一次")
    _settle(page, 300)
    page.evaluate("() => window.AgentHUD._view.place(400, 281)")
    _settle(page, 300)
    assert page.evaluate(heights)["diffs"] < before["diffs"]
    page.evaluate(say, "")
    _settle(page, 300)
    after = page.evaluate(heights)
    assert abs(after["page"] - after["glass"]) <= 1 and abs(after["diffs"] - before["diffs"]) <= 2, (before, after)


@pytest.mark.frontend
def test_the_bubble_is_shown_whole_when_there_is_room_again(page: Page):
    _open_harness(page, size=(911, 470))
    _feed(page, [ASK_SETTING, RUN_A])
    page.evaluate("() => window.AgentHUD._view.place(400, 235)")
    _settle(page, 500)
    low = page.evaluate(BUBBLE_REACH)
    assert low["tight"] is True
    page.set_viewport_size({"width": 1280, "height": 900})
    _settle(page, 600)
    tall = page.evaluate(BUBBLE_REACH)
    assert tall["tight"] is False and tall["height"] > low["height"] + 60, (low, tall)


@pytest.mark.frontend
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_a_capped_bubble_turns_into_its_card_and_back_without_leaving_the_glass(page: Page, theme):
    _open_harness(page, theme=theme, size=(1280, 470))
    _feed(page, [ASK_LONG])
    page.evaluate("() => window.AgentHUD._view.place(400, 60)")
    _settle(page, 500)
    page.evaluate("() => window.AgentHUD._view.place(400, 235)")
    _settle(page, 500)
    assert page.evaluate(BUBBLE_REACH)["tight"] is True
    sample = """
        const p = document.querySelector('.nkm-bub__page:not(.is-leaving)'), g = document.querySelector('.nkm-bub__glass');
        if (!p || document.querySelector('.nkm-bub').dataset.shown !== 'true') return {};
        return { over: p.getBoundingClientRect().bottom - g.getBoundingClientRect().bottom };
    """
    for _ in range(2):
        _start_sampler(page, sample)
        page.evaluate("() => document.querySelector('.nkm-star').click()")
        _settle(page, 300)
        over = [s["over"] for s in _stop_sampler(page) if "over" in s]
        assert over and max(abs(o) for o in over) <= 2.5, over
    assert page.evaluate(BUBBLE_REACH)["missed"] == []


NOTICE = [{"kind": "plugin", "id": "weather", "name": "天气查询"}, "今晚有大风，记得关窗"]
LONG_NOTICE = [
    {"kind": "system", "id": "low_disk", "name": ""},
    "磁盘 D: 只剩 1.2 GB，喵能力先不接新任务，定时任务也先不跑。腾到 5 GB 以上就恢复，可以去喵能力控制台「设置」里的「存储」清理。",
]


def _notify(page: Page, notice):
    page.evaluate("([source, text]) => { window.AgentHUD.showAgentTaskHUD(); window.AgentHUD.showNotice(source, text); }", notice)


def _look(page: Page):
    return page.evaluate(
        """() => {
            const v = window.AgentHUD._view, b = v && v.debugBubble();
            const pages = [...document.querySelectorAll('.nkm-bub__page:not(.is-leaving)')];
            return {
                shown: document.getElementById('agent-task-hud').style.display !== 'none',
                state: v.root.dataset.state,
                bubble: b.shown && b.v['--bv'] > .9 ? pages.map((p) => p.innerText.trim()).join('') : '',
                seats: v.debugSeats().length,
                rows: [...document.querySelectorAll('.nkh-item')].map((n) => n.dataset.taskId),
                summary: document.querySelector('.nkh-head__status').textContent,
                chosen: localStorage.getItem('agent-task-hud-collapsed-v2'),
            };
        }"""
    )


@pytest.mark.frontend
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_with_no_task_a_notice_brings_the_hud_out_to_say_it_and_it_leaves(page: Page, theme):
    _open_harness(page, theme=theme, collapsed=False)
    _notify(page, NOTICE)
    page.wait_for_function("() => window.AgentHUD._view.debugBubble().v['--bv'] > .95")
    said_at = time.monotonic()
    look = _look(page)
    # Folded with one bubble, though the user keeps the panel open; nothing is counted as a task.
    assert look["state"] == "closed"
    assert look["bubble"].split("\n") == ["天气查询 · 刚刚", "今晚有大风，记得关窗"]
    assert (look["seats"], look["summary"], look["chosen"]) == (1, "", "false")
    page.wait_for_function("() => document.getElementById('agent-task-hud').style.display === 'none'", timeout=12000)
    assert 2.5 < time.monotonic() - said_at
    # The next task finds the panel open, as the user left it.
    _feed(page, [RUN_A])
    assert (_look(page)["state"], _look(page)["rows"]) == ("open", ["a1"])


@pytest.mark.frontend
def test_a_task_coming_while_a_notice_is_said_opens_the_panel_as_the_user_left_it(page: Page):
    _open_harness(page, collapsed=False)
    _notify(page, NOTICE)
    page.wait_for_timeout(900)
    assert _look(page)["state"] == "closed"
    _feed(page, [RUN_A])
    page.wait_for_function("() => document.querySelector('.nkm').dataset.state === 'open'", timeout=8000)
    page.wait_for_function("() => document.querySelectorAll('.nkh-item').length === 2", timeout=3000)
    look = _look(page)
    assert (look["bubble"], look["summary"], look["chosen"]) == ("", "1 件在办", "false")
    assert look["rows"] == ["a1", "notice:plugin:weather"]


@pytest.mark.frontend
def test_folded_with_a_task_the_bubble_comes_and_goes_and_waits_for_the_pointer(page: Page):
    _open_harness(page)
    _feed(page, [RUN_A])
    page.mouse.move(5, 5)
    _notify(page, LONG_NOTICE)
    page.wait_for_function("() => window.AgentHUD._view.debugBubble().v['--bv'] > .95")
    look = _look(page)
    assert (look["state"], look["seats"]) == ("closed", 2)
    # The whole sentence, not cut off, inside the window.
    assert look["bubble"].replace("\n", "").endswith(LONG_NOTICE[1])
    box = page.evaluate("() => { const r = document.querySelector('.nkm-bub__page').getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; }")
    assert box[0] >= 0 and box[1] >= 0 and box[2] <= 1280 and box[3] <= 800
    # The pointer on it: it stays, and it is still the same bubble.
    page.mouse.move((box[0] + box[2]) / 2, (box[1] + box[3]) / 2, steps=5)
    page.evaluate("() => { window.AgentHUD._notices[0].left = 300; }")
    page.wait_for_timeout(1500)
    assert _look(page)["bubble"] == look["bubble"]
    page.mouse.move(5, 5)
    page.wait_for_function("() => window.AgentHUD._view.debugSeats().length === 1", timeout=5000)
    _settle(page, 600)
    assert (_look(page)["bubble"], _look(page)["shown"]) == ("", True)


@pytest.mark.frontend
def test_a_notice_does_not_take_the_bubble_from_an_answer_being_typed(page: Page):
    _open_harness(page)
    ask = _ask_task("w1", "messenger", "设一个提醒", {"id": "q-w1", "kind": "report", "question": "几点提醒你？"})
    _feed(page, [ask])
    field = page.locator(".nkm-bub .nkh-askbox input, .nkm-bub .nkh-askbox textarea").first
    field.click()
    page.keyboard.type("明早")
    page.mouse.move(5, 5)
    _notify(page, NOTICE)
    page.wait_for_timeout(1200)
    page.keyboard.type("八点")
    assert field.input_value() == "明早八点"
    assert "几点提醒你" in _look(page)["bubble"]
    # Done typing: now it is said, with its time still whole.
    page.evaluate("() => document.activeElement.blur()")
    page.wait_for_function("() => document.querySelector('.nkm-bub__page:not(.is-leaving)').innerText.includes('今晚有大风')", timeout=5000)
    assert page.evaluate("() => window.AgentHUD._notices[0].left") > 2500


@pytest.mark.frontend
def test_a_task_done_while_a_notice_is_said_tells_its_result_first_then_the_notice_goes_on(page: Page):
    _open_harness(page)
    _feed(page, [RUN_A])
    page.mouse.move(5, 5)
    _notify(page, LONG_NOTICE)
    page.wait_for_function("() => window.AgentHUD._view.debugBubble().v['--bv'] > .95")
    assert LONG_NOTICE[1] in _look(page)["bubble"]
    _feed(page, [{**RUN_A, "status": "completed", "outcome_brief": "分好了，一共 6 类"}])
    page.wait_for_timeout(400)
    look = _look(page)
    assert "分好了，一共 6 类" in look["bubble"] and LONG_NOTICE[1] not in look["bubble"]
    # Its own time does not run while the result has the bubble.
    left = page.evaluate("() => window.AgentHUD._notices[0].left")
    page.wait_for_timeout(1000)
    assert page.evaluate("() => window.AgentHUD._notices[0].left") == left > 2500
    # The result has had its four seconds: the same notice again, until its time is up.
    page.wait_for_function("(text) => { const p = document.querySelector('.nkm-bub__page:not(.is-leaving)'); return p && p.innerText.includes(text); }",
                           arg=LONG_NOTICE[1], timeout=5000)
    page.wait_for_function("() => window.AgentHUD._view.debugSeats().length === 1", timeout=15000)


@pytest.mark.frontend
@pytest.mark.parametrize("done_before", [0, 5])
def test_with_a_full_sill_a_task_done_while_a_notice_is_said_still_has_a_seat_to_tell_its_result(page: Page, done_before):
    _open_harness(page)
    tasks = [_run_task(f"t{i}", "general", f"差事 {i}") for i in range(6)]
    _feed(page, tasks)
    # Finished a while ago and still there (they brought something back): their results have been told.
    tasks = [{**t, "status": "completed", "has_artifacts": True, "outcome_brief": "早就好了"} for t in tasks[:done_before]] + tasks[done_before:]
    if done_before:
        _feed(page, tasks)
        page.wait_for_timeout(4200)
    assert page.evaluate("() => window.AgentHUD._view.debugSeats().length") == 6
    page.mouse.move(5, 5)
    _notify(page, LONG_NOTICE)
    page.wait_for_function("() => window.AgentHUD._view.debugBubble().v['--bv'] > .95")
    _feed(page, tasks[:5] + [{**tasks[5], "status": "completed", "outcome_brief": "分好了，一共 6 类"}])
    page.wait_for_function("() => { const p = document.querySelector('.nkm-bub__page:not(.is-leaving)'); return p && p.innerText.includes('分好了，一共 6 类'); }", timeout=3000)
    keys = [s["key"] for s in _seats(page)]
    assert "t:t5" in keys and "t:notice:system:low_disk" in keys and keys[-1] == "more", keys


@pytest.mark.frontend
def test_in_the_open_panel_a_notice_waits_unseen_while_text_is_being_composed(page: Page):
    _open_harness(page, collapsed=False)
    _feed(page, [_ask_task("w1", "messenger", "设一个提醒", {"id": "q-w1", "kind": "report", "question": "几点提醒你？"})])
    page.mouse.move(5, 5)
    page.evaluate("() => document.querySelector('.nkm input, .nkm textarea').dispatchEvent(new CompositionEvent('compositionstart', { bubbles: true }))")
    _notify(page, NOTICE)
    page.wait_for_timeout(1200)
    row = "notice:plugin:weather"
    left = "() => [window.AgentHUD._notices[0].rowLeft, window.AgentHUD.TERMINAL_LINGER_MS]"
    assert row not in _look(page)["rows"]
    now, whole = page.evaluate(left)
    assert now == whole
    # The text is in: the row is drawn, and its time runs from there.
    page.evaluate("() => document.querySelector('.nkm input, .nkm textarea').dispatchEvent(new CompositionEvent('compositionend', { bubbles: true }))")
    page.wait_for_function("(id) => [...document.querySelectorAll('.nkh-item')].some((n) => n.dataset.taskId === id)", arg=row, timeout=3000)
    page.wait_for_function("() => window.AgentHUD._notices[0].rowLeft < window.AgentHUD.TERMINAL_LINGER_MS", timeout=3000)
    # Newer news of the same plugin while composing again: the row still shows the old words.
    page.evaluate("() => document.querySelector('.nkm input, .nkm textarea').dispatchEvent(new CompositionEvent('compositionstart', { bubbles: true }))")
    _notify(page, [NOTICE[0], "风停了"])
    page.wait_for_timeout(1200)
    assert page.evaluate("() => document.querySelector('[data-task-id=\"notice:plugin:weather\"]').innerText").find(NOTICE[1]) >= 0
    now, whole = page.evaluate(left)
    assert now == whole


@pytest.mark.frontend
def test_a_wall_of_text_from_a_plugin_stays_a_small_bubble_and_is_whole_in_the_open_panel(page: Page):
    _open_harness(page)
    _feed(page, [RUN_A])
    page.mouse.move(5, 5)
    height = "() => [window.AgentHUD._view.debugBubble().v['--bh'], document.querySelector('.nkm-bub__page:not(.is-leaving)').classList.contains('is-tight')]"
    for text in ("明天多云转晴，" * 170, "一行\n" * 60 + "完"):
        page.evaluate("() => { window.AgentHUD._notices = []; window.AgentHUD._noticePops = new Map(); window.AgentHUD._noticeTick(); }")
        _notify(page, [NOTICE[0], text])
        page.wait_for_function("(t) => { const p = document.querySelector('.nkm-bub__page:not(.is-leaving)'); return p && p.textContent.includes(t) && window.AgentHUD._view.debugBubble().v['--bv'] > .95; }", arg=text)
        tall, tight = page.evaluate(height)
        assert 150 < tall < 230 and tight is False, (tall, tight)
    page.click(".nkm-star")
    _settle(page, 500)
    row = page.evaluate("() => { const t = document.querySelector('[data-task-id=\"notice:plugin:weather\"] .nkh-title'); return [t.scrollHeight - t.clientHeight, t.clientHeight]; }")
    assert row[0] <= 1 and row[1] > 1000
    # What NekoPower says of itself is never cut: its last words are often where to go.
    page.click(".nkm-star")
    _settle(page, 500)
    page.evaluate("() => { window.AgentHUD._notices = []; window.AgentHUD._noticeTick(); }")
    _notify(page, [LONG_NOTICE[0], LONG_NOTICE[1] * 2 + "\n" + LONG_NOTICE[1]])
    page.wait_for_function("() => document.querySelector('.nkm-bub__page:not(.is-leaving) [data-source=\"system\"]')")
    said = page.evaluate("() => { const e = document.querySelector('[data-source=\"system\"]'); return [e.scrollHeight - e.clientHeight, e.clientHeight]; }")
    assert said[0] <= 1 and said[1] > 8 * 21
