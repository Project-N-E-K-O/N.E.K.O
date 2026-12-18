"""Layout of the message bubble shown above the yarn ball, on a real browser page.

When the chat window is shrunk to the yarn ball, hovering the ball shows her latest reply in a
bubble above it. Two hosts draw the same bubble with the same stylesheet and view script:

- the browser home page puts it in the chat overlay and places it with
  ``minimized-message-preview.js``;
- the desktop app opens ``static/minimized-chat-message-preview.html`` in a transparent window of
  a fixed width (328 plus a 14 px shadow inset on each side) and sizes its height from the
  ``layout`` gesture the page reports.

Both are loaded here with no backend: files come from the repository through Playwright routing,
the home page's chat host is a small stub, and the desktop shell is a fake bridge that resizes the
viewport the way the shell resizes its window. Both pages also load the chat stylesheet, as the real
ones do: its build output (static/react/neko-chat/neko-chat-window.css) is not in the repository, so
it is served from its source, frontend/react-neko-chat/src/styles.css, which holds the message text
rules (font, pre-wrap, the theme package's font size and line height). A missing stylesheet fails
the test. The tests check what people see:

- the close button sits beside the first line instead of taking a row of its own, also when a
  theme package makes the text larger;
- with task rows above her words, the rows run the bubble's full width (only the top one leaves
  room for the close button, which stays clickable);
- the bubble is as wide as its widest line, and wrapped lines are balanced;
- the tail points at the ball, also when the ball is at a screen edge, and the bubble stays inside;
- the desktop bubble keeps its own height in a window taller than it, and reports a long message's
  full height to the shell;
- a long message that scrolls fades its last visible line until it is scrolled to the end;
- the colors come from the style library's tokens in both themes.

Run with the bundled Chromium or with the system Chrome (``--browser-channel chrome``).
"""

import json
import mimetypes
from pathlib import Path
from urllib.parse import urlparse

import pytest
from playwright.sync_api import Page

from tests.frontend.chat_host_fixture import chat_host_fixture

ROOT = Path(__file__).resolve().parents[2]
ORIGIN = "http://bubble.test"
CHAT_CSS = "/static/react/neko-chat/neko-chat-window.css"
CHAT_CSS_SOURCE = ROOT / "frontend/react-neko-chat/src/styles.css"
REQUIRED_CSS = {CHAT_CSS, "/static/css/neko-ui.css", "/static/css/minimized-chat-message.css"}
SHADOW_INSET = 14
WINDOW_WIDTH = 328 + 2 * SHADOW_INSET
BALL = 51

SHORT = "在呢。"
TWO_LINES = "终于舍得出现了，我还以为你要在那堆代码里扎根了呢。"
LONG = "\n".join(["你走以后我把今天的事情理了一遍，上午你说想把书架上的旧书整理出来送人，我记下了。"] * 8)
# What the ball hands the bubble while her helpers are at work (at most three rows are shown).
TASKS = [
    {"id": "t1", "status": "running", "familiar_title": "信使猫", "title": "整理今天收到的三封邮件", "line": "正在读第二封，顺手把附件也看了"},
    {"id": "t2", "status": "waiting_user", "familiar_title": "猫爪", "title": "把书架上的旧书列成清单", "line": "想问你杂志算不算"},
    {"id": "t3", "status": "completed", "familiar_title": "读屏猫", "title": "看了一眼你的屏幕", "line": "已完成"},
]
TASK_LABELS = {"tasksLabel": "使魔动态", "replyLabel": "回复", "detailLabel": "详文"}

# The home page's chat host, reduced to what minimized-message-preview.js asks of it.
WEB_HTML = """<!doctype html>
<html lang="zh-CN"%THEME%>
<head>
<meta charset="utf-8">
<link rel="stylesheet" href="/static/react/neko-chat/neko-chat-window.css">
<link rel="stylesheet" href="/static/css/minimized-chat-message.css">
<link rel="stylesheet" href="/static/css/neko-ui.css">
<style>%THEME_PACKAGE%
  html, body { margin: 0; width: 100%; height: 100%; overflow: hidden; }
  #ball { position: fixed; width: 51px; height: 51px; border-radius: 50%; background: #9cc9de; }
</style>
</head>
<body class="nk-dialogs">
<div id="react-chat-window-overlay"><div id="react-chat-window-shell"></div></div>
<div id="ball"></div>
<script src="/chat-host-fixture.js"></script>
<script>
  const shell = document.getElementById('react-chat-window-shell');
  const overlay = document.getElementById('react-chat-window-overlay');
  const ball = document.getElementById('ball');
  window.__parts = Object.assign(chatHostFixture.install({}), {
    minimized: true,
    getShell: () => shell,
    getOverlay: () => overlay,
    getHeader: () => ball,
    isYuiGuideDragLocked: () => false,
    isElectronChatWindow: () => false,
    getI18nText: (key, fallback) => fallback,
    dispatchHostEvent: () => {},
    getBallTasksPreview: () => [],
  });
</script>
</body>
</html>
"""

# The desktop shell, reduced to its bridge: messages in, gestures out.
DESKTOP_BRIDGE = """
(() => {
  const listeners = [];
  window.__gestures = [];
  window.nekoMinimizedMessagePreview = {
    onMessage(listener) { listeners.push(listener); },
    gesture(name, payload) { window.__gestures.push([name, payload || null]); },
    action(payload) { window.__gestures.push(['action', payload]); },
  };
  window.__sendPreview = (message) => listeners.forEach((listener) => listener(message));
})();
"""

MEASURE = """() => {
  const frame = document.querySelector('.neko-minimized-message-frame');
  const box = (el) => { const r = el.getBoundingClientRect(); return { left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width, height: r.height }; };
  const text = frame.querySelector('.message-block-text');
  const range = document.createRange();
  range.selectNodeContents(text);
  const lines = [];
  for (const rect of range.getClientRects()) {
    if (!rect.width) continue;
    const line = lines.find((l) => Math.abs(l.top - rect.top) < 3);
    if (line) { line.left = Math.min(line.left, rect.left); line.right = Math.max(line.right, rect.right); line.bottom = Math.max(line.bottom, rect.bottom); }
    else lines.push({ top: rect.top, bottom: rect.bottom, left: rect.left, right: rect.right });
  }
  const lineHeight = parseFloat(getComputedStyle(text).lineHeight);
  const style = getComputedStyle(frame);
  const tail = getComputedStyle(frame, '::after');
  const frameBox = box(frame);
  const root = getComputedStyle(document.documentElement);
  const copy = frame.querySelector('.neko-minimized-message-copy');
  return {
    viewport: { width: innerWidth, height: innerHeight },
    frame: frameBox,
    copy: box(copy),
    close: box(frame.querySelector('.neko-minimized-message-close')),
    lines: lines.map((l) => ({ top: l.top, width: l.right - l.left, center: (l.top + l.bottom) / 2 })),
    lineHeight,
    tailTip: frameBox.left + parseFloat(style.borderLeftWidth) + parseFloat(tail.left),
    background: style.backgroundColor,
    surface: root.getPropertyValue('--nk-surface-solid').trim(),
    copyMask: getComputedStyle(copy).maskImage,
    copyOverflow: frame.hasAttribute('data-copy-overflow'),
  };
}"""


def _route_repo(page: Page, html=None):
    missing = []

    def route(request_route):
        path = urlparse(request_route.request.url).path
        if path == "/chat-host-fixture.js":
            request_route.fulfill(status=200, body=chat_host_fixture(), content_type="application/javascript; charset=utf-8")
            return
        if path == CHAT_CSS:
            request_route.fulfill(status=200, body=CHAT_CSS_SOURCE.read_bytes(), content_type="text/css; charset=utf-8")
            return
        if path == "/" and html is not None:
            request_route.fulfill(content_type="text/html; charset=utf-8", body=html)
            return
        if path.startswith("/api/"):
            request_route.fulfill(status=200, content_type="application/json", body=json.dumps({"success": True}))
            return
        asset = ROOT / path.lstrip("/")
        if asset.is_file():
            mime = mimetypes.guess_type(asset.name)[0] or "application/octet-stream"
            if mime.startswith("text/") or mime == "application/javascript":
                mime += "; charset=utf-8"
            request_route.fulfill(status=200, body=asset.read_bytes(), content_type=mime)
            return
        missing.append(path)
        request_route.fulfill(status=404, body=b"")

    page.route(f"{ORIGIN}/**", route)
    return missing


def _assert_styles_loaded(missing):
    assert not REQUIRED_CSS.intersection(missing), missing


def _settle(page: Page):
    page.wait_for_function(
        """() => { const f = document.querySelector('.neko-minimized-message-frame[data-preview-open]');
                   return !!f && f.getAnimations().length === 0; }"""
    )
    page.wait_for_timeout(80)


def _open_web(page: Page, text, *, theme="light", size=(1280, 800), ball_at=None, theme_package="", tasks=None,
              tasks_heading=True):
    page.set_viewport_size({"width": size[0], "height": size[1]})
    html = WEB_HTML.replace("%THEME%", ' data-theme="dark"' if theme == "dark" else "")
    missing = _route_repo(page, html.replace("%THEME_PACKAGE%", theme_package))
    page.goto(f"{ORIGIN}/", wait_until="load")
    _assert_styles_loaded(missing)
    left, top = ball_at or ((size[0] - BALL) // 2, size[1] - 140)
    page.evaluate(
        """([left, top, text, tasks, heading]) => {
            const ball = document.getElementById('ball');
            ball.style.left = left + 'px';
            ball.style.top = top + 'px';
            window.__parts.getBallTasksPreview = () => tasks;
            if (!heading) window.__parts.getI18nText = (key, fallback) => (key === 'chat.minimizedTasksHeading' ? '' : fallback);
            window.__parts.handleMinimizedChatMessageChange({ key: 'reply-1', text });
        }""",
        [left, top, text, tasks or [], tasks_heading],
    )
    page.mouse.move(2, 2)
    page.mouse.move(left + BALL / 2, top + BALL / 2, steps=3)
    _settle(page)
    return left + BALL / 2


def _open_desktop(page: Page, text, *, theme="light", ball_center=600, work_width=1200, tasks=None, tasks_heading=True):
    """Show the desktop page the way the shell does: fixed width, height from the reported layout."""
    page.add_init_script(DESKTOP_BRIDGE)
    missing = _route_repo(page)
    x = max(0, min(ball_center - WINDOW_WIDTH / 2, work_width - WINDOW_WIDTH))
    tail_offset = ball_center - x - SHADOW_INSET
    page.set_viewport_size({"width": WINDOW_WIDTH, "height": 72 + 2 * SHADOW_INSET})
    page.goto(f"{ORIGIN}/static/minimized-chat-message-preview.html", wait_until="load")
    _assert_styles_loaded(missing)
    assert page.evaluate("() => window.__NEKO_APP_SHELL__.listInitializedDomains()") == ["minimized-message-view"]
    assert page.evaluate("() => !('reactChatWindowHost' in window) && !('__appReactChatWindowParts' in window)")
    message = {"key": "reply-1", "text": text, "previewSide": "above", "tailOffset": tail_offset,
               "shadowInset": SHADOW_INSET, "dark": theme == "dark", "previewOpen": True, "openId": 1,
               "chatLabel": "Chat", "closeLabel": "Close", "tasks_preview": tasks or [],
               **(TASK_LABELS if tasks else {})}
    if not tasks_heading:
        message["tasksLabel"] = ""
    page.evaluate("(message) => window.__sendPreview(message)", message)
    _settle(page)
    for _ in range(3):
        reported = page.evaluate("() => window.__gestures.filter((g) => g[0] === 'layout').map((g) => g[1].height)")
        height = min(280, max(72, reported[-1])) + 2 * SHADOW_INSET
        if height == page.viewport_size["height"]:
            break
        page.set_viewport_size({"width": WINDOW_WIDTH, "height": height})
        page.wait_for_timeout(120)
    return x, ball_center - x


@pytest.fixture(params=["web", "desktop"])
def host(request):
    return request.param


def _show(page: Page, host, text, **kwargs):
    if host == "web":
        _open_web(page, text, **kwargs)
    else:
        _open_desktop(page, text, **kwargs)
    return page.evaluate(MEASURE)


def test_close_button_sits_beside_the_first_line(page: Page, host):
    m = _show(page, host, TWO_LINES)
    first = m["lines"][0]
    # Same row as the first line: it starts above the line's bottom and is centered on it.
    assert m["close"]["top"] < first["top"] + m["lineHeight"], m
    assert abs((m["close"]["top"] + m["close"]["bottom"]) / 2 - first["center"]) <= 2, m
    # And to the right of the text, not over it.
    assert m["close"]["left"] >= m["copy"]["right"] - 0.5, m


def test_close_button_follows_a_theme_package_that_enlarges_the_text(page: Page):
    # A theme package (Theme Studio) may set the chat text's size and line height; the bubble's text
    # follows them (frontend/react-neko-chat/src/styles.css, .message-block-text), so must the button.
    _open_web(page, TWO_LINES, theme_package=":root { --nts-font-size: 24px; --nts-line-height: 2; }")
    m = page.evaluate(MEASURE)
    first = m["lines"][0]
    assert m["lineHeight"] == 48, m
    assert abs((m["close"]["top"] + m["close"]["bottom"]) / 2 - first["center"]) <= 2, m


MEASURE_TASKS = """() => {
  const frame = document.querySelector('.neko-minimized-message-frame');
  const box = (el) => { const r = el.getBoundingClientRect(); return { left: r.left, top: r.top, right: r.right, bottom: r.bottom }; };
  const close = frame.querySelector('.neko-minimized-message-close');
  const closeBox = box(close);
  // The button's whole disc, not only the icon in its middle: the task block shares this column and comes
  // later in the document, so without a z-index it lies over everything of the button but the icon.
  const cx = (closeBox.left + closeBox.right) / 2, cy = (closeBox.top + closeBox.bottom) / 2;
  const closeIsOnTop = [[cx, cy], [closeBox.left + 4, cy], [closeBox.right - 4, cy], [cx, closeBox.top + 4], [cx, closeBox.bottom - 4]]
    .every(([x, y]) => { const hit = document.elementFromPoint(x, y); return hit === close || close.contains(hit); });
  const style = getComputedStyle(frame);
  const frameBox = box(frame);
  return {
    // The inner edges of the border: what the padding is measured from.
    inner: { left: frameBox.left + parseFloat(style.borderLeftWidth), right: frameBox.right - parseFloat(style.borderRightWidth) },
    close: closeBox,
    closeIsOnTop,
    top: box(frame.querySelector('.neko-minimized-tasks > :first-child')),
    rows: [...frame.querySelectorAll('.neko-minimized-task-item')].map(box),
    headlines: [...frame.querySelectorAll('.neko-minimized-task-headline')].map((el) => ({ shown: el.clientWidth, full: el.scrollWidth })),
    copy: box(frame.querySelector('.neko-minimized-message-copy')),
  };
}"""


@pytest.mark.parametrize("heading", [True, False])
def test_task_rows_run_the_full_width_and_leave_the_close_button_alone(page: Page, host, heading):
    # The close button is one line high, at the top right. Only the top row of the tasks (their
    # heading, or the first task when the host sends no heading) has to stop short of it; the rows
    # below used to stop there too, and lost a third of their titles to an empty column.
    _show(page, host, TWO_LINES, tasks=TASKS, tasks_heading=heading)
    m = page.evaluate(MEASURE_TASKS)
    assert len(m["rows"]) == 3, m
    left_inset = m["rows"][0]["left"] - m["inner"]["left"]
    below = m["rows"] if heading else m["rows"][1:]
    for row in below:
        # As far from the right edge as from the left one, not held back by the button's column.
        assert abs((m["inner"]["right"] - row["right"]) - left_inset) <= 1, (row, m)
        assert row["right"] > m["close"]["left"], (row, m)
        assert row["top"] >= m["close"]["bottom"] - 0.5, (row, m)
    # The top row stops before the button, and the button is the thing under the pointer there.
    assert m["top"]["right"] <= m["close"]["left"] - 4 + 0.5, m
    assert m["closeIsOnTop"], m
    # Her words below keep their own column beside the button's.
    assert m["copy"]["right"] <= m["close"]["left"] + 0.5, m


def test_wrapped_lines_are_balanced_and_the_bubble_hugs_them(page: Page, host):
    m = _show(page, host, TWO_LINES)
    widths = [line["width"] for line in m["lines"]]
    assert len(widths) == 2, m
    assert min(widths) >= 0.75 * max(widths), widths
    # Beside the widest line there is only the border and padding (16 + 8), the gap (4) and the close button.
    assert m["copy"]["width"] <= max(widths) + 2, m
    assert m["copy"]["left"] - m["frame"]["left"] <= 16 + 2 + 1, m
    assert m["close"]["left"] - m["copy"]["right"] <= 4 + 1, m
    assert m["frame"]["right"] - m["close"]["right"] <= 8 + 2 + 1, m


def test_a_short_reply_is_a_short_bubble(page: Page, host):
    m = _show(page, host, SHORT)
    assert len(m["lines"]) == 1, m
    assert m["frame"]["width"] < 130, m
    assert m["frame"]["height"] < 60, m


@pytest.mark.parametrize("where", ["middle", "left edge", "right edge"])
def test_tail_points_at_the_ball_and_the_bubble_stays_inside(page: Page, where):
    width, height = 390, 844
    left = {"middle": 170, "left edge": 2, "right edge": width - BALL - 2}[where]
    ball_center = _open_web(page, TWO_LINES, size=(width, height), ball_at=(left, 600))
    m = page.evaluate(MEASURE)
    assert abs(m["tailTip"] - ball_center) <= 1, (ball_center, m)
    assert m["frame"]["left"] >= 8 - 0.5 and m["frame"]["right"] <= width - 8 + 0.5, m


@pytest.mark.parametrize("ball_center", [28, 600, 1172])
def test_desktop_tail_points_at_the_ball_inside_a_fixed_width_window(page: Page, ball_center):
    _, ball_in_window = _open_desktop(page, TWO_LINES, ball_center=ball_center)
    m = page.evaluate(MEASURE)
    assert abs(m["tailTip"] - ball_in_window) <= 1, (ball_in_window, m)
    assert m["frame"]["left"] >= SHADOW_INSET - 0.5 and m["frame"]["right"] <= WINDOW_WIDTH - SHADOW_INSET + 0.5, m


def test_desktop_bubble_keeps_its_height_in_a_taller_window(page: Page):
    # The shell never makes the window lower than 72 + insets; a one-line bubble is lower than that.
    _open_desktop(page, SHORT)
    m = page.evaluate(MEASURE)
    assert m["viewport"]["height"] == 72 + 2 * SHADOW_INSET
    assert m["frame"]["height"] < 60, m
    # It sits on the ball's side of the window, so the tail still reaches the ball.
    assert abs(m["frame"]["bottom"] - (m["viewport"]["height"] - SHADOW_INSET)) <= 1, m


def test_desktop_reports_a_long_message_at_full_height(page: Page):
    _open_desktop(page, LONG)
    heights = page.evaluate("() => window.__gestures.filter((g) => g[0] === 'layout').map((g) => g[1].height)")
    assert heights[-1] == 280, heights
    assert page.viewport_size["height"] == 280 + 2 * SHADOW_INSET


def test_a_long_message_fades_until_it_is_scrolled_to_the_end(page: Page, host):
    m = _show(page, host, LONG)
    assert m["copyOverflow"], m
    assert m["copyMask"] not in ("", "none"), m
    page.evaluate("() => { const c = document.querySelector('.neko-minimized-message-copy'); c.scrollTop = c.scrollHeight; }")
    page.wait_for_timeout(80)
    assert page.evaluate(MEASURE)["copyMask"] == "none"


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_bubble_uses_the_style_library_surface(page: Page, host, theme):
    m = _show(page, host, SHORT, theme=theme)
    surface = page.evaluate(
        "(value) => { const p = document.createElement('p'); p.style.color = value; document.body.append(p); const c = getComputedStyle(p).color; p.remove(); return c; }",
        m["surface"],
    )
    assert m["background"] == surface, m
