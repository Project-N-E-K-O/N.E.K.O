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
the test expands the local imports of frontend/react-neko-chat/src/styles.css for the message text
rules (font, pre-wrap, the theme package's font size and line height). A missing stylesheet fails
the test. The tests check what people see:

- the glass card that holds her words is as wide as its widest line, and wrapped lines are balanced;
- while helpers are at work their card hangs between her words and the ball, each row with a mark,
  a title, a second line and its buttons inside the card;
- the yarn runs from the ball to the card, also when the ball is at a screen edge, and the cards stay
  inside the page;
- the close button shows only when the bubble was opened with the keyboard, beside her words;
- leaving half way and coming back never leaves pieces behind;
- the desktop bubble keeps its own height in a window taller than it, and reports a long message's
  full height to the shell;
- a long message shows eight lines and fades at whichever end still has words;
- the surface and the ink are the style library's sky glass, in both themes, and a theme package's
  bubble colors still win.

Run with the bundled Chromium or with the system Chrome (``--browser-channel chrome``).
"""

import json
import mimetypes
from pathlib import Path
from urllib.parse import urlparse

import pytest
from playwright.sync_api import Page

from tests.chat_styles import read_chat_styles
from tests.frontend.chat_host_fixture import chat_host_fixture

ROOT = Path(__file__).resolve().parents[2]
ORIGIN = "http://bubble.test"
CHAT_CSS = "/static/react/neko-chat/neko-chat-window.css"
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
  const copy = frame.querySelector('.neko-minimized-message-copy');
  const card = frame.querySelector('.neko-minimized-card-copy');
  const tasks = frame.querySelector('.neko-minimized-card-tasks');
  const close = frame.querySelector('.neko-minimized-message-close');
  const cardStyle = getComputedStyle(card);
  // Where the still yarn starts (inside the ball) and ends (on the nearest card's edge), on the page.
  const frameBox = box(frame);
  const yarn = frame.querySelector('.neko-minimized-thread-core').getAttribute('d').slice(1).split('L')
    .map((p) => p.split(' ').map(Number)).map(([x, y]) => [frameBox.left + x, frameBox.top + y]);
  return {
    viewport: { width: innerWidth, height: innerHeight },
    frame: frameBox,
    card: box(card),
    tasks: tasks.hidden ? null : box(tasks),
    copy: box(copy),
    close: getComputedStyle(close).display === 'none' ? null : box(close),
    lines: lines.map((l) => ({ top: l.top, width: l.right - l.left, left: l.left, right: l.right })),
    lineHeight: parseFloat(getComputedStyle(copy).lineHeight),
    yarnStart: yarn[0],
    yarnEnd: yarn[yarn.length - 1],
    background: cardStyle.backgroundImage,
    color: cardStyle.color,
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
            request_route.fulfill(status=200, body=read_chat_styles(), content_type="text/css; charset=utf-8")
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
                   return !!f && f.getAnimations({ subtree: true }).length === 0; }"""
    )
    page.wait_for_timeout(80)


def _open_web(page: Page, text, *, theme="light", size=(1280, 800), ball_at=None, theme_package="", tasks=None,
              keyboard=False):
    page.set_viewport_size({"width": size[0], "height": size[1]})
    html = WEB_HTML.replace("%THEME%", ' data-theme="dark"' if theme == "dark" else "")
    missing = _route_repo(page, html.replace("%THEME_PACKAGE%", theme_package))
    page.goto(f"{ORIGIN}/", wait_until="load")
    _assert_styles_loaded(missing)
    left, top = ball_at or ((size[0] - BALL) // 2, size[1] - 140)
    page.evaluate(
        """([left, top, text, tasks]) => {
            const ball = document.getElementById('ball');
            ball.style.left = left + 'px';
            ball.style.top = top + 'px';
            window.__parts.getBallTasksPreview = () => tasks;
            window.__parts.handleMinimizedChatMessageChange({ key: 'reply-1', text });
        }""",
        [left, top, text, tasks or []],
    )
    page.mouse.move(2, 2)
    if keyboard:
        page.keyboard.press("Tab")
    else:
        page.mouse.move(left + BALL / 2, top + BALL / 2, steps=3)
    _settle(page)
    return left + BALL / 2, top + BALL / 2


def _open_desktop(page: Page, text, *, theme="light", ball_center=600, work_width=1200, tasks=None):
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


def test_wrapped_lines_are_balanced_and_the_card_hugs_them(page: Page, host):
    m = _show(page, host, TWO_LINES)
    widths = [line["width"] for line in m["lines"]]
    assert len(widths) == 2, m
    assert min(widths) >= 0.7 * max(widths), widths
    # Beside the widest line there is only the border and the padding, the same on both sides.
    assert m["copy"]["width"] <= max(widths) + 2, m
    assert abs((m["copy"]["left"] - m["card"]["left"]) - (m["card"]["right"] - m["copy"]["right"])) <= 1, m
    assert m["copy"]["left"] - m["card"]["left"] <= 20 + 2 + 1, m


def test_a_word_is_not_split_between_two_lines(page: Page):
    _open_web(page, "外面好像停雨了，要不要一起出去走走？我想去上次那家店看看有没有新出的布丁。")
    split = page.evaluate(
        """() => [...document.querySelectorAll('.neko-minimized-word')].filter((w) => w.getClientRects().length > 1).length"""
    )
    assert split == 0
    # Marking the words does not change what is there to read or copy.
    assert page.evaluate("() => document.querySelector('.message-block-text').textContent") == (
        "外面好像停雨了，要不要一起出去走走？我想去上次那家店看看有没有新出的布丁。"
    )


def test_a_short_reply_is_a_short_bubble(page: Page, host):
    # One line, its margins and a hairline on each side, nothing more.
    m = _show(page, host, SHORT)
    assert len(m["lines"]) == 1, m
    assert m["card"]["width"] < 130, m
    assert m["card"]["height"] < 60, m


def test_helpers_have_a_card_of_their_own_between_her_words_and_the_ball(page: Page, host):
    m = _show(page, host, TWO_LINES, tasks=TASKS)
    assert m["tasks"]["top"] >= m["card"]["bottom"] + 8, m
    assert abs(m["yarnEnd"][1] - m["tasks"]["bottom"]) <= 1, m
    rows = page.evaluate(
        """() => [...document.querySelectorAll('.neko-minimized-task-item')].map((row) => {
            const card = row.closest('.neko-minimized-card').getBoundingClientRect();
            const inside = [...row.querySelectorAll('button')].every((b) => { const r = b.getBoundingClientRect(); return r.left >= card.left && r.right <= card.right; });
            const read = (name) => row.querySelector('.neko-minimized-task-' + name)?.textContent;
            return { inside, headline: read('headline'), detail: read('detail'), mark: row.querySelector('.neko-minimized-task-mark').dataset.status,
                     glyph: row.querySelector('.neko-minimized-task-mark').textContent,
                     reply: !!row.querySelector('[data-preview-action="focus_chat"]') };
        })"""
    )
    assert [row["mark"] for row in rows] == ["running", "waiting_user", "completed"]
    assert all(row["inside"] for row in rows), rows
    # Neither page here loads the icon registry (the Linux preview window may not): the mark falls back to a character.
    assert rows[1]["glyph"] == "?", rows
    # Who and what on the first line, what she is asked on the second, in full rather than after a cut-off title.
    assert rows[1]["headline"] == "猫爪 · 把书架上的旧书列成清单"
    assert rows[1]["detail"] == "想问你杂志算不算"
    assert [row["reply"] for row in rows] == [False, True, False]


@pytest.mark.parametrize("where", ["middle", "left edge", "right edge", "top"])
def test_yarn_runs_from_the_ball_to_the_card_and_the_card_stays_inside(page: Page, where):
    width, height = 390, 844
    left = {"middle": 170, "left edge": 2, "right edge": width - BALL - 2, "top": 170}[where]
    top = 10 if where == "top" else 600
    ball = _open_web(page, TWO_LINES, size=(width, height), ball_at=(left, top))
    m = page.evaluate(MEASURE)
    # Starts behind the ball, ends on the card's edge.
    assert abs(m["yarnStart"][0] - ball[0]) <= BALL / 2 and abs(m["yarnStart"][1] - ball[1]) <= BALL / 2, (ball, m)
    edge = m["card"]["top"] if where == "top" else m["card"]["bottom"]
    assert abs(m["yarnEnd"][1] - edge) <= 1, m
    assert m["card"]["left"] + 20 <= m["yarnEnd"][0] <= m["card"]["right"] - 20, m
    assert m["card"]["left"] >= 8 - 0.5 and m["card"]["right"] <= width - 8 + 0.5, m
    assert m["card"]["top"] >= 0 and m["card"]["bottom"] <= height, m


@pytest.mark.parametrize("ball_center", [28, 600, 1172])
def test_desktop_yarn_points_at_the_ball_inside_a_fixed_width_window(page: Page, ball_center):
    _, ball_in_window = _open_desktop(page, TWO_LINES, ball_center=ball_center)
    m = page.evaluate(MEASURE)
    assert abs(m["yarnStart"][0] - ball_in_window) <= 4, (ball_in_window, m)
    # The ball is in the next window; the yarn runs to this one's edge.
    assert m["yarnStart"][1] >= m["viewport"]["height"], m
    assert m["card"]["left"] >= SHADOW_INSET - 0.5 and m["card"]["right"] <= WINDOW_WIDTH - SHADOW_INSET + 0.5, m


def test_the_close_button_shows_only_for_the_keyboard_and_beside_her_words(page: Page):
    _open_web(page, TWO_LINES)
    assert page.evaluate(MEASURE)["close"] is None
    page.keyboard.press("Escape")
    page.wait_for_function("() => document.querySelector('.neko-minimized-message-frame').hidden")
    _open_web(page, TWO_LINES, keyboard=True)
    m = page.evaluate(MEASURE)
    assert m["close"] is not None
    assert m["close"]["left"] >= max(line["right"] for line in m["lines"]) - 0.5, m
    assert m["close"]["right"] <= m["card"]["right"] and m["close"]["top"] >= m["card"]["top"], m


def test_going_back_and_forth_leaves_nothing_behind(page: Page):
    x, y = _open_web(page, TWO_LINES)
    for wait in (60, 140, 260, 40, 320, 110):
        page.mouse.move(2, 2)
        page.wait_for_timeout(180 + wait)
        page.mouse.move(x, y)
        page.wait_for_timeout(wait)
    page.mouse.move(2, 2)
    page.wait_for_function("() => document.querySelector('.neko-minimized-message-frame').hidden")
    assert page.evaluate("() => document.querySelectorAll('.neko-minimized-message-frame').length") == 1
    page.mouse.move(x, y)
    _settle(page)
    assert page.evaluate("() => document.querySelectorAll('.neko-minimized-message-frame > svg').length") == 2
    assert page.evaluate("() => getComputedStyle(document.querySelector('.neko-minimized-pack')).opacity") == "1"


def test_the_pointer_can_travel_along_the_yarn(page: Page):
    x, y = _open_web(page, TWO_LINES)
    card = page.evaluate(MEASURE)["card"]
    page.mouse.move(x, (card["bottom"] + y - BALL / 2) / 2)
    page.wait_for_timeout(400)
    page.mouse.move(x, card["bottom"] - 20)
    page.wait_for_timeout(400)
    assert page.evaluate("() => document.querySelector('.neko-minimized-message-frame').hasAttribute('data-preview-open')")


# A theme package gives its line height without a unit.
@pytest.mark.parametrize("theme_package", ["", ":root { --nts-font-size: 15px; --nts-line-height: 1.6; }"])
@pytest.mark.parametrize("text", ["", TWO_LINES, LONG])
def test_a_low_window_lets_the_helpers_rows_scroll(page: Page, text, theme_package):
    rows_overflow = """() => {
        const rows = document.querySelector('.neko-minimized-tasks');
        rows.scrollTop = 9999;
        const last = rows.lastElementChild.getBoundingClientRect(), seen = rows.getBoundingClientRect();
        return { scrolls: rows.scrollTop > 0, lastInside: last.bottom <= seen.bottom + 1, overflow: getComputedStyle(rows).overflowY };
    }"""
    _open_web(page, text, size=(480, 300), ball_at=(200, 146), tasks=TASKS, theme_package=theme_package)
    tasks = page.evaluate("() => { const r = document.querySelector('.neko-minimized-card-tasks').getBoundingClientRect(); return { top: r.top, bottom: r.bottom }; }")
    assert tasks["top"] >= 0 and tasks["bottom"] <= 300, tasks
    assert page.evaluate(rows_overflow) == {"scrolls": True, "lastInside": True, "overflow": "auto"}
    if text:
        # One line of her words stays readable.
        m = page.evaluate(MEASURE)
        assert m["card"]["top"] >= 0 and abs(m["copy"]["height"] - m["lineHeight"]) <= 0.5, m


def test_the_helpers_rows_are_not_a_scrolling_box_when_they_fit(page: Page, host):
    _show(page, host, TWO_LINES, tasks=TASKS)
    # A scrolling box would cut off the glow around the lit button.
    assert page.evaluate("() => getComputedStyle(document.querySelector('.neko-minimized-tasks')).overflowY") == "visible"


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_the_reply_button_answers_the_pointer(page: Page, theme):
    _open_web(page, TWO_LINES, theme=theme, tasks=TASKS)
    look = "() => { const s = getComputedStyle(document.querySelector('.neko-minimized-task-btn-primary')); return [s.filter, s.boxShadow]; }"
    still = page.evaluate(look)
    page.hover(".neko-minimized-task-btn-primary")
    page.wait_for_timeout(400)
    assert page.evaluate(look) != still


def test_desktop_closing_cut_short_by_a_resize_is_still_reported(page: Page):
    _open_desktop(page, TWO_LINES)
    size = page.viewport_size
    _desktop_says(page, TWO_LINES, previewOpen=False, closeId=7)
    page.set_viewport_size({"width": size["width"] - 90, "height": size["height"]})
    page.wait_for_function("() => window.__gestures.some((g) => g[0] === 'closed')")
    assert page.evaluate("() => window.__gestures.filter((g) => g[0] === 'closed').map((g) => g[1].closeId)") == [7]


def _desktop_says(page: Page, text, **more):
    page.evaluate(
        """([text, shadowInset, more]) => window.__sendPreview({ key: 'reply-1', text, previewSide: 'above', tailOffset: 120, shadowInset,
            dark: false, chatLabel: 'Chat', closeLabel: 'Close', tasks_preview: [], ...more })""",
        [text, SHADOW_INSET, more],
    )


def test_words_arriving_while_it_opens_or_closes_do_not_cut_the_motion_short(page: Page):
    _open_desktop(page, SHORT)
    progress = """() => { const f = document.querySelector('.neko-minimized-message-frame');
        const a = document.querySelector('.neko-minimized-pack').getAnimations()[0];
        return { motion: f.dataset.threadMotion || null, at: a ? a.currentTime : null,
                 card: document.querySelector('.neko-minimized-card-copy').offsetWidth,
                 closed: window.__gestures.filter((g) => g[0] === 'closed').map((g) => g[1].closeId) }; }"""
    _desktop_says(page, SHORT, previewOpen=False, closeId=3)
    page.wait_for_timeout(120)
    _desktop_says(page, TWO_LINES, previewOpen=False, closeId=3)
    m = page.evaluate(progress)
    assert m["motion"] == "close" and m["at"] >= 60 and m["closed"] == [], m
    page.wait_for_function("() => window.__gestures.some((g) => g[0] === 'closed')")
    page.wait_for_timeout(100)
    assert page.evaluate(progress)["closed"] == [3]

    _desktop_says(page, SHORT, previewOpen=True, openId=2)
    page.wait_for_timeout(250)
    _desktop_says(page, TWO_LINES, previewOpen=True, openId=2)
    m = page.evaluate(progress)
    assert m["motion"] == "open" and 150 <= m["at"] < 900, m
    _settle(page)
    wide = page.evaluate(progress)["card"]
    # The card was fitted while it was tilted and scaled: it has the width it would have standing still.
    _desktop_says(page, SHORT, previewOpen=True, openId=2)
    _desktop_says(page, TWO_LINES, previewOpen=True, openId=2)
    page.wait_for_timeout(100)
    assert page.evaluate(progress)["card"] == wide == m["card"]


def test_desktop_bubble_keeps_its_height_in_a_taller_window(page: Page):
    _open_desktop(page, SHORT)
    page.set_viewport_size({"width": WINDOW_WIDTH, "height": 200})
    page.wait_for_timeout(120)
    m = page.evaluate(MEASURE)
    assert m["card"]["height"] < 60, m
    # It sits on the ball's side of the window, so the yarn still reaches the ball.
    assert abs(m["frame"]["bottom"] - (200 - SHADOW_INSET)) <= 1, m
    assert abs(m["yarnEnd"][1] - m["card"]["bottom"]) <= 1, m


def test_desktop_reports_a_long_message_at_full_height(page: Page):
    _open_desktop(page, LONG, tasks=TASKS)
    heights = page.evaluate("() => window.__gestures.filter((g) => g[0] === 'layout').map((g) => g[1].height)")
    assert heights[-1] == 280, heights
    assert page.viewport_size["height"] == 280 + 2 * SHADOW_INSET
    # Her words give way to the helpers' rows, not the other way round.
    m = page.evaluate(MEASURE)
    assert m["card"]["top"] >= SHADOW_INSET - 0.5 and m["tasks"]["bottom"] <= m["frame"]["bottom"], m
    assert m["copyOverflow"], m


def test_a_long_message_shows_eight_lines_and_fades_where_there_is_more(page: Page):
    _open_web(page, LONG)
    m = page.evaluate(MEASURE)
    assert m["copyOverflow"], m
    assert abs(m["copy"]["height"] - 8 * m["lineHeight"]) <= 1, m
    fades = """() => { const m = getComputedStyle(document.querySelector('.neko-minimized-message-copy')).maskImage;
                       const stops = m.match(/rgba?\\([^)]*\\)/g); return [stops[0], stops[stops.length - 1]].map((c) => c === 'rgba(0, 0, 0, 0)'); }"""
    assert page.evaluate(fades) == [False, True]
    page.evaluate("() => { const c = document.querySelector('.neko-minimized-message-copy'); c.scrollTop = c.scrollHeight / 3; }")
    page.wait_for_timeout(80)
    assert page.evaluate(fades) == [True, True]
    page.evaluate("() => { const c = document.querySelector('.neko-minimized-message-copy'); c.scrollTop = c.scrollHeight; }")
    page.wait_for_timeout(80)
    assert page.evaluate(fades) == [True, False]


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_bubble_uses_the_style_library_sky_glass(page: Page, host, theme):
    m = _show(page, host, SHORT, theme=theme)
    expected = page.evaluate(
        """() => { const p = document.createElement('p'); p.style.background = 'var(--nk-glass-sky)'; p.style.color = 'var(--nk-ink-sky)';
                  document.body.append(p); const c = getComputedStyle(p); const out = [c.backgroundImage, c.color]; p.remove(); return out; }"""
    )
    assert expected[0] in m["background"], (expected, m)
    assert m["color"] == expected[1], (expected, m)


def test_a_theme_package_still_colors_the_bubble_and_sizes_its_text(page: Page):
    _open_web(page, TWO_LINES, theme_package=":root { --nts-ai-bubble-bg: rgb(1, 2, 3); --nts-ai-bubble-text: rgb(4, 5, 6); --nts-font-size: 24px; --nts-line-height: 2; }")
    m = page.evaluate(MEASURE)
    assert m["lineHeight"] == 48, m
    assert m["color"] == "rgb(4, 5, 6)", m
    assert page.evaluate("() => getComputedStyle(document.querySelector('.neko-minimized-card-copy')).backgroundColor") == "rgb(1, 2, 3)"
