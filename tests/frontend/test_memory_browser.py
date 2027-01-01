import json
import time
from datetime import datetime
from urllib.parse import parse_qs, urlparse

import pytest
import re
from pathlib import Path
from playwright.sync_api import BrowserContext, Page, expect

from utils.file_utils import atomic_write_json


def _memory_browser_source(project_root: Path) -> str:
    scripts = project_root / "static/js"
    paths = [scripts / "memory_browser.js", *sorted((scripts / "memory_browser").glob("*.js"))]
    return "\n".join(path.read_text(encoding="utf-8") for path in paths)


def test_recent_sync_notification_refreshes_saved_view_and_preserves_dirty_draft(mock_page, running_server, seed_memory_file):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.goto(f'{running_server}/memory_browser?tab=recent')
    rows = mock_page.locator(RECENT_LINES)
    expect(rows).to_have_count(2)
    current = json.loads(seed_memory_file.read_text())
    current.append({'type': 'human', 'data': {'content': 'remote visible chat'}})
    seed_memory_file.write_text(json.dumps(current, ensure_ascii=False))
    notify = """() => { const channel = new BroadcastChannel('neko_page_channel');
        channel.postMessage({action:'recent_memory_changed',catgirl_name:'测试猫娘'}); channel.close(); }"""
    mock_page.evaluate(notify)
    expect(rows).to_have_count(3)
    memo = _edit_memo(mock_page)
    memo.fill('unsaved local draft')
    current.append({'type': 'ai', 'data': {'content': 'another remote chat'}})
    seed_memory_file.write_text(json.dumps(current, ensure_ascii=False))
    mock_page.evaluate(notify)
    mock_page.wait_for_timeout(150)
    expect(rows).to_have_count(3)
    expect(memo).to_have_value('unsaved local draft')


def _request_json(route):
    post_data_json = route.request.post_data_json
    return post_data_json() if callable(post_data_json) else post_data_json


@pytest.mark.frontend
@pytest.mark.parametrize('timezone,known,epoch,days', [
    ('Asia/Shanghai', '10:26', '08:00', ['11月3日 周二', '1970年1月1日 周四']),
    ('America/New_York', '21:26', '19:00', ['11月2日 周一', '11月3日 周二', '11月2日 周一', '1969年12月31日 周三']),
])
def test_recent_memory_sync_time_is_display_only(mock_page, running_server, seed_memory_file, timezone, known, epoch, days):
    rows = [
        {'type': 'system', 'data': {'content': 'memo'}},
        {'type': 'human', 'data': {'content': 'user text', 'metadata': {'recent_memory_time': '1793672815630'}}},
        {'type': 'ai', 'data': {'content': '[20261103 Tue 10:26] local reply',
                              'metadata': {'recent_memory_time': '0'}}},
        {'type': 'ai', 'data': {'content': 'synced nested reply',
                              'metadata': {'recent_memory_time': '1793672815630'}}},
        {'role': 'assistant', 'content': 'synced flat reply', 'metadata': {'recent_memory_time': '1793672815630'}},
        {'type': 'ai', 'data': {'content': 'epoch reply', 'metadata': {'recent_memory_time': '0'}}},
        {'type': 'ai', 'data': {'content': 'missing time'}},
        {'type': 'ai', 'metadata': {}, 'data': {'content': 'top metadata takes precedence',
                                              'metadata': {'recent_memory_time': '1793672815630'}}},
    ]
    for invalid in (None, '', '-1', 'NaN', '1e3', 0, False, '9007199254740992', '8640000000000001'):
        rows.append({'type': 'ai', 'data': {'content': 'unknown time ' + repr(invalid),
                                          'metadata': {'recent_memory_time': invalid}}})
    seed_memory_file.write_text(json.dumps(rows), encoding='utf-8')
    original_bytes = seed_memory_file.read_bytes()
    context = mock_page.context.browser.new_context(timezone_id=timezone, locale='zh-CN')
    try:
        _install_ready_memory_browser_routes(context, seed_memory_file)
        posts = []

        def save(route):
            posts.append(_request_json(route))
            route.fulfill(json={'success': True, 'need_refresh': False, 'fingerprint': 'next', 'identity_token': 'token'})

        context.route('**/api/memory/recent_file/save', save)
        page = context.new_page()
        # The labels of the day separators leave the year out when it is this year: pin "now".
        page.clock.set_fixed_time('2026-12-11T12:00:00Z')
        page.goto(f'{running_server}/memory_browser?tab=recent', wait_until='domcontentloaded')
        # the memo has its own place now: line n of the chat is row n + 1 of the file
        rendered = page.locator(RECENT_LINES)
        expect(rendered).to_have_count(len(rows) - 1)
        expect(rendered.nth(0).locator('.chat-time')).to_have_count(0)
        for index, clock in [(1, '10:26'), (2, known), (3, known), (4, epoch)]:
            expect(rendered.nth(index).locator('.chat-time')).to_have_text(clock)
        expect(rendered.nth(2).locator('.chat-bubble')).to_have_text('synced nested reply')
        for index in range(5, len(rows) - 1):
            expect(rendered.nth(index).locator('.chat-time')).to_have_count(0)
        # A written time is shown as written, a synced one in the time zone of this computer. The synced time of
        # your own line is not shown next to it, but its day is known.
        expect(page.locator('#memory-chat-edit .recent-day')).to_have_text(days)
        assert seed_memory_file.read_bytes() == original_bytes
        _edit_memo(page).fill('edited memo')
        page.locator('#save-memory-btn').click()
        expect(page.locator('#memory-unsaved-status')).to_be_hidden()
        assert len(posts) == 1
        saved = posts[0]['chat']
        assert all(set(item) == {'role', 'text', 'source_index', 'theater'} for item in saved)
        assert [item['text'] for item in saved[1:]] == [
            item['data']['content'] if 'data' in item else item['content'] for item in rows[1:]
        ]
        assert seed_memory_file.read_bytes() == original_bytes
    finally:
        context.close()


def _assert_notice_is_the_shared_dialog_in_both_themes(page: Page) -> None:
    """The notice is the site-wide dialog: the panel, the title and the lit button all take the library's colours."""
    root = "document.documentElement"
    was_dark = page.evaluate(f"{root}.getAttribute('data-theme') === 'dark'")
    set_theme = f"dark => dark ? {root}.setAttribute('data-theme', 'dark') : {root}.removeAttribute('data-theme')"
    colour_of = "(node, name) => getComputedStyle(node)[name]"
    try:
        for dark in (False, True):
            page.evaluate(set_theme, dark)
            for selector, prop, token in (
                (".modal-overlay .modal-dialog", "backgroundColor", "--nk-surface-solid"),
                (".modal-overlay .modal-title", "color", "--nk-ink"),
                (".modal-overlay .modal-body", "color", "--nk-ink-2"),
                (".modal-overlay .modal-btn-primary", "color", "--nk-on-lit"),
            ):
                painted = page.locator(selector).evaluate(colour_of, prop)
                assert painted == _library_color(page, token), (dark, selector, painted)
    finally:
        page.evaluate(set_theme, was_dark)


def _assert_tutorial_reset_notice(page: Page, message: str) -> None:
    notice = page.locator(".modal-overlay")
    expect(notice).to_be_visible()
    expect(notice.locator(".modal-body")).to_have_text(message)
    _assert_notice_is_the_shared_dialog_in_both_themes(page)
    notice.locator(".modal-btn-primary").click()
    expect(notice).to_have_count(0)


RECENT_NOTE = "#memory-recent-note"
RECENT_LINES = "#memory-chat-edit .chat-item"


def _use_classic_layout(page: Page) -> None:
    """Exercise the two-column and horizontal-bar contracts in the desktop night theme."""
    page.add_init_script("localStorage.setItem('neko-dark-mode', 'true')")


def _recent_view(page: Page, *, memo: bool) -> None:
    target = "memory-recent-note" if memo else "memory-chat-edit"
    button = page.locator(f'.recent-orbit-switch [aria-controls="{target}"]')
    if button.is_visible() and button.get_attribute("aria-pressed") != "true":
        button.click()


def _edit_memo(page: Page, older: bool = False):
    """Press the pencil of her memo (or of its older part) and return the input box it turns into."""
    part = "older" if older else "body"
    # while a file is being read the memo of the one before is still in the page, out of sight
    expect(page.locator("#memory-recent-shell")).to_have_attribute("data-recent-state", "ready", timeout=10000)
    _recent_view(page, memo=True)
    pen = page.locator(f"{RECENT_NOTE} [data-recent-focus='memo:0:{part}']")
    expect(pen).to_have_count(1)
    strip = page.locator(f"{RECENT_NOTE} .recent-note-strip")
    if strip.is_visible() and strip.get_attribute("aria-expanded") != "true":
        strip.click()
    pen.click()
    box = page.locator(f"{RECENT_NOTE} .memo-textarea")
    expect(box).to_have_count(1)
    expect(box).to_be_focused()
    return box


def _line_action(page: Page, row, name: str):
    """One of the two actions of a line. They only show while the line is pointed at.

    A line can still move a frame or two after it was pointed at (the bar below goes, the chat grows). The click
    would then look for a button that is no longer shown, so point again until the button is there and stays put.
    """
    button = row.locator(f".{name}")
    for _ in range(20):
        row.hover()
        rests = button.evaluate(
            """node => new Promise(done => {
                const at = () => { const box = node.getBoundingClientRect(); return `${box.left},${box.top}`; };
                const before = at();
                requestAnimationFrame(() => requestAnimationFrame(() => done(at() === before)));
            })"""
        )
        if rests and button.is_visible():
            break
    return button


def _settle_animations(locator) -> None:
    """Wait for time-based entrances only. Scroll-driven fades may never reach their end."""
    locator.evaluate(
        """element => Promise.all(element.getAnimations()
            .filter(animation => animation.timeline === document.timeline)
            .map(animation => animation.finished.catch(() => null)))"""
    )


def _library_color(page: Page, name: str) -> str:
    """Resolved colour of a style-library token (``--nk-*``) in the page's current theme."""
    return page.evaluate(
        """
        name => {
            const probe = document.createElement('span');
            probe.style.color = `var(${name})`;
            document.body.appendChild(probe);
            const color = getComputedStyle(probe).color;
            probe.remove();
            return color;
        }
        """,
        name,
    )


def _assert_looks_like_library(page: Page, selector: str, classes: str, tag: str = "button") -> None:
    """The control is painted exactly like a bare style-library control of these classes, in the theme showing.

    A bare one (same state: disabled, checked) is put on the page next to it and the two are compared,
    so a colour, an edge or a glow of the page's own shows up whatever the library's values are.
    """
    differences = page.evaluate(
        """
        ([selector, classes, tag]) => {
            const node = document.querySelector(selector);
            const sample = document.createElement(tag);
            if (tag === 'input') sample.type = node.type;
            else sample.textContent = node.textContent;
            sample.className = classes;
            sample.disabled = node.disabled;
            sample.checked = node.checked;
            document.body.appendChild(sample);
            const read = element => {
                const style = getComputedStyle(element);
                return ['color', 'backgroundColor', 'backgroundImage', 'borderTopColor', 'borderTopWidth',
                    'borderTopLeftRadius', 'borderTopRightRadius', 'boxShadow', 'opacity', 'filter',
                    'fontFamily', 'fontSize', 'fontWeight', 'letterSpacing'].map(name => [name, style[name]]);
            };
            const own = read(node);
            const bare = read(sample);
            sample.remove();
            return own.filter(([, value], index) => value !== bare[index][1])
                .map(([name, value]) => `${name}: ${value}`);
        }
        """,
        [selector, classes, tag],
    )
    assert differences == [], (selector, classes)


def _assert_wears_the_shared_dialog(page: Page, selector: str) -> None:
    """A dialog of the page's own has the ground, the edge, the corners and the title of the site-wide dialog."""
    look = page.locator(selector).evaluate(
        """
        dialog => {
            const style = getComputedStyle(dialog);
            const title = getComputedStyle(dialog.querySelector('.modal-title'));
            const root = getComputedStyle(document.documentElement);
            return {
                ground: style.backgroundColor,
                edge: style.borderTopColor,
                corners: style.borderTopLeftRadius,
                panelCorners: root.getPropertyValue('--nk-r-panel').trim(),
                title: title.color,
                titleSize: title.fontSize,
                message: getComputedStyle(dialog.querySelector('.modal-body')).color,
            };
        }
        """
    )
    assert look["ground"] == _library_color(page, "--nk-surface-solid")
    assert look["edge"] == _library_color(page, "--nk-line-strong")
    assert look["corners"] == look["panelCorners"]
    assert look["title"] == _library_color(page, "--nk-ink")
    assert look["titleSize"] == "17px"
    assert look["message"] == _library_color(page, "--nk-ink-2")


HANDWRITING_FONT_URL = "/static/react/neko-chat/assets/Yozai-Medium.ttf"


def _serve_handwriting_font(page: Page) -> None:
    """Serve her handwriting font from the source tree when the chat build is absent.

    The page borrows the font file that the chat window's build copies into ``static/react``.
    A checkout without that build (a fresh worktree) has no such file; a test that insists on a
    clean console would then trip over the missing font instead of over the page.
    """
    project_root = Path(__file__).parents[2]
    built = project_root / "static/react/neko-chat/assets/Yozai-Medium.ttf"
    source = project_root / "frontend/react-neko-chat/public/assets/Yozai-Medium.ttf"

    def handle(route):
        if built.exists() or not source.exists():
            route.continue_()
        else:
            route.fulfill(status=200, content_type="font/ttf", path=str(source))

    page.route(f"**{HANDWRITING_FONT_URL}", handle)


def _open_role_list(page: Page) -> None:
    """The role list is folded behind her name at every width: open it before picking a role."""
    panel = page.locator("#memory-role-panel")
    trigger = page.locator("#memory-role-panel-trigger")
    if trigger.get_attribute("aria-expanded") != "true":   # its picture lingers for a moment while it fades out
        trigger.click()
    expect(panel).to_be_visible()


# Guide, insights, export logs and settings sit in the page header. The other four entry buttons are the
# rows of the small menu behind the "manage" button at the right end of the bar under the header.
MANAGE_MENU_ENTRIES = frozenset({"vault", "character-card", "visit", "import"})


def _open_manage_menu(page: Page) -> None:
    menu = page.locator("#memory-manage-menu")
    trigger = page.locator("#memory-manage-trigger")
    if trigger.get_attribute("aria-expanded") != "true":   # its picture lingers for a moment while it fades out
        trigger.click()
    expect(menu).to_be_visible()
    expect(trigger).to_have_attribute("aria-expanded", "true")


def _open_auxiliary_panel(page: Page, panel_name: str) -> None:
    if panel_name in MANAGE_MENU_ENTRIES:
        _open_manage_menu(page)
    trigger = page.locator(f"#memory-{panel_name}-trigger")
    panel = page.locator(f"#memory-{panel_name}-panel")
    expect(trigger).to_be_enabled()
    trigger.click()
    expect(trigger).to_have_attribute("aria-expanded", "true")
    expect(panel).to_be_visible()


MEMORY_TOGGLE_CONFIGS = [
    ("/api/memory/review_config", "review-toggle-checkbox", "review-toggle-text"),
    ("/api/memory/powerful_memory_config", "strong-memory-toggle-checkbox", "strong-memory-toggle-text"),
]


def _install_delayed_memory_toggle_routes(page: Page, memory_file: Path, endpoint: str, initial_enabled=False):
    """Hold a captured initial read and the save response independently."""
    _install_ready_memory_browser_routes(page, memory_file)
    state = {"enabled": initial_enabled, "post_route": None, "posts": [], "reads": 0, "fail_read": False}

    def handle_config(route):
        if route.request.method == "POST":
            state["post_route"] = route
            state["posts"].append(route)
            page.evaluate("count => { window.__memoryConfigPostRoutesCaptured = count; }", len(state["posts"]))
        else:
            state["reads"] += 1
            if state["fail_read"]:
                route.fulfill(status=503, json={"error": "read failed"})
            else:
                route.fulfill(status=200, json={"enabled": state["enabled"]})

    page.route(f"**{endpoint}", handle_config)
    page.add_init_script(
        "(() => {\n"
        f"const target = {json.dumps(endpoint)};\n"
        """
        let release;
        const gate = new Promise(resolve => { release = resolve; });
        window.__releaseMemoryConfigRead = release;
        window.__memoryConfigReadCaptured = false;
        window.__memoryConfigPostCount = 0;
        const nativeFetch = window.fetch.bind(window);
        window.fetch = async function (input, options) {
            const url = new URL(typeof input === 'string' ? input : input.url, location.href);
            // Count before the first await so assertions do not depend on route delivery.
            if (url.pathname === target && options && options.method === 'POST') {
                window.__memoryConfigPostCount += 1;
            }
            const response = await nativeFetch(input, options);
            if (response.ok && url.pathname === target && (!options || !options.method || options.method === 'GET')) {
                const readJson = response.json.bind(response);
                response.json = async function () {
                    const snapshot = await readJson();
                    window.__memoryConfigReadCaptured = true;
                    await gate;
                    return snapshot;
                };
            }
            return response;
        };
        })();
        """
    )
    return state


def _release_memory_config_read(page: Page):
    """Drain the held JSON promise and its UI continuation before assertions."""
    page.evaluate("""async () => {
        window.__releaseMemoryConfigRead();
        await new Promise(resolve => requestAnimationFrame(resolve));
    }""")


def _run_and_observe_row_exit(
    page: Page,
    trigger_selector: str,
    expected_remaining: int,
) -> dict:
    """Trigger a routine removal and observe its complete, bounded lifecycle."""
    return page.evaluate(
        """
        async ({ triggerSelector, expectedRemaining }) => {
            const edit = document.getElementById('memory-chat-edit');
            const trigger = document.querySelector(triggerSelector);
            const startedAt = performance.now();
            const nativeSetTimeout = window.setTimeout;
            const nativeAnimate = Element.prototype.animate;
            const scheduledDelays = [];
            const animationOptions = [];
            let sawLeaving = false;
            let sawReflowing = false;
            let sawParticleCanvas = false;
            let sawClearDisabled = false;
            let sawClearOpacityChange = false;
            let sawDeleteDisabled = false;
            let completionTransitions = 0;
            let previousCount = edit.querySelectorAll('.chat-item').length;
            const initialEditClientWidth = edit.clientWidth;
            const exitingRow = trigger.closest('.chat-item');
            const followingRole = exitingRow && exitingRow.nextElementSibling
                ? exitingRow.nextElementSibling.dataset.role
                : '';
            const followingRowTops = [];
            const batchRows = exitingRow ? [] : Array.from(
                edit.querySelectorAll('.chat-item[data-role="human"], .chat-item[data-role="ai"]')
            );
            const batchHeightSamples = [];
            const clearButton = document.getElementById('clear-memory-btn');
            const initialClearOpacity = getComputedStyle(clearButton).opacity;

            const sample = () => {
                sawLeaving = sawLeaving || !!edit.querySelector('.chat-item.is-leaving');
                sawReflowing = sawReflowing || !!edit.querySelector('.chat-item.is-reflowing');
                sawParticleCanvas = sawParticleCanvas || !!document.getElementById('memory-particle-canvas');
                sawClearDisabled = sawClearDisabled || clearButton.disabled;
                sawClearOpacityChange = sawClearOpacityChange
                    || getComputedStyle(clearButton).opacity !== initialClearOpacity;
                sawDeleteDisabled = sawDeleteDisabled || Array.from(
                    edit.querySelectorAll('.delete-btn')
                ).some(button => button.disabled);
                const count = edit.querySelectorAll('.chat-item').length;
                if (count === expectedRemaining && previousCount !== expectedRemaining) {
                    completionTransitions += 1;
                }
                previousCount = count;
                return count;
            };
            const observer = new MutationObserver(sample);
            observer.observe(edit, { attributes: true, childList: true, subtree: true });
            window.setTimeout = function (callback, delay, ...args) {
                scheduledDelays.push(Number(delay));
                return nativeSetTimeout.call(window, callback, delay, ...args);
            };
            Element.prototype.animate = function (keyframes, options) {
                animationOptions.push({
                    duration: Number(options && options.duration) || 0,
                    delay: Number(options && options.delay) || 0,
                    keyframes,
                });
                return nativeAnimate.call(this, keyframes, options);
            };
            try {
                trigger.click();
            } catch (error) {
                window.setTimeout = nativeSetTimeout;
                Element.prototype.animate = nativeAnimate;
                observer.disconnect();
                throw error;
            }

            return await new Promise(resolve => {
                const poll = () => {
                    const count = sample();
                    const elapsed = performance.now() - startedAt;
                    if (followingRole) {
                        const followingRow = edit.querySelector(
                            `.chat-item[data-role="${CSS.escape(followingRole)}"]`
                        );
                        if (followingRow) {
                            followingRowTops.push(followingRow.getBoundingClientRect().top);
                        }
                    }
                    if (batchRows.length && batchRows.every(row => row.isConnected)) {
                        batchHeightSamples.push(batchRows.reduce(
                            // the room a row takes up, not the size it is drawn at: the exit shrinks the drawing
                            (height, row) => height + row.offsetHeight,
                            0,
                        ));
                    }
                    const reflowFinished = count === expectedRemaining
                        && !edit.querySelector('.chat-item.is-reflowing');
                    if (reflowFinished || elapsed > 750) {
                        window.setTimeout = nativeSetTimeout;
                        Element.prototype.animate = nativeAnimate;
                        observer.disconnect();
                        resolve({
                            elapsed,
                            count,
                            initialEditClientWidth,
                            finalEditClientWidth: edit.clientWidth,
                            sawLeaving,
                            sawReflowing,
                            sawParticleCanvas,
                            sawClearDisabled,
                            sawClearOpacityChange,
                            sawDeleteDisabled,
                            completionTransitions,
                            scheduledDelays,
                            animationOptions,
                            followingRowTops,
                            batchHeightSamples,
                        });
                        return;
                    }
                    requestAnimationFrame(poll);
                };
                requestAnimationFrame(poll);
            });
        }
        """,
        {
            "triggerSelector": trigger_selector,
            "expectedRemaining": expected_remaining,
        },
    )


@pytest.fixture
def seed_memory_file(clean_user_data_dir, running_server):
    """Create a seed memory file in the test memory directory."""
    app_root = Path(clean_user_data_dir) / "N.E.K.O"
    memory_dir = app_root / "memory"
    memory_dir.mkdir(parents=True, exist_ok=True)
    catgirl_dir = memory_dir / "测试猫娘"
    catgirl_dir.mkdir(parents=True, exist_ok=True)

    # Create a minimal recent memory file for a test neko
    test_data = [
        {
            "type": "system",
            "data": {
                "content": "先前对话的备忘录: 这是测试备忘录内容。",
                "additional_kwargs": {},
                "response_metadata": {},
                "type": "system",
                "name": None,
                "id": None,
                "example": False
            }
        },
        {
            "type": "human",
            "data": {
                "content": "你好，测试猫娘！",
                "additional_kwargs": {},
                "response_metadata": {},
                "type": "human",
                "name": None,
                "id": None,
                "example": False
            }
        },
        {
            "type": "ai",
            "data": {
                "content": "[20260101 Thu 12:00] 你好主人！我是测试猫娘喵~",
                "additional_kwargs": {},
                "response_metadata": {},
                "type": "ai",
                "name": None,
                "id": None,
                "example": False,
                "tool_calls": [],
                "invalid_tool_calls": [],
                "usage_metadata": None
            }
        }
    ]

    memory_file = catgirl_dir / "recent.json"
    atomic_write_json(memory_file, test_data, ensure_ascii=False, indent=2)

    return memory_file


def _open_vault_row(page: Page, text: str):
    """Expand the row of the vault that holds ``text`` and return it; its actions are only there while it is open."""
    row = page.locator("#memory-vault-section .memory-vault-row").filter(has_text=text)
    head = row.locator(".memory-vault-save")
    if head.get_attribute("aria-expanded") == "false":
        head.click()
    expect(head).to_have_attribute("aria-expanded", "true")
    return row


def _tutorial_row(page: Page, kind: str):
    """The button of the guide panel that replays one kind of tutorial."""
    return page.locator(f"#memory-guide-panel [data-tutorial-reset='{kind}']")


def _open_side_window(page: Page, view: str) -> None:
    """Open the vault or the character card in the side window."""
    _open_manage_menu(page)
    trigger = page.locator(f"#memory-{view}-trigger")
    expect(trigger).to_be_enabled()
    trigger.click()
    expect(trigger).to_have_attribute("aria-expanded", "true")
    expect(page.locator(f"#memory-{view}-content")).to_be_visible()


def _build_default_memory_overview(character_name: str = "测试猫娘") -> dict:
    """Return a realistic Phase 1 overview payload for Playwright route mocks."""
    return {
        "success": True,
        "character_name": character_name,
        "generated_at": "2026-11-21T09:00:00",
        "imprint": {
            "stats": {
                "companion_days": 42,
                "first_chat_at": "2026-10-10T20:00:00",
                "total_messages": 368,
                "facts_total": 27,
                "imprint_persona_count": 9,
                "character_card_count": 1,
                "confirmed_reflections_count": 6,
                "pending_attention_count": 3,
            },
            "warm_summary": {
                "stage_key": "deep_bond",
                "top_dimensions": ["preferences", "shared_memories", "habits"],
                "highlight_snippets": ["一起通宵打通了《双人成行》"],
                "cached_note": {
                    "summary": "四十二天里，你们一起留下了许多温柔的日常片段。",
                    "commentary": "你总能在忙碌之余认真照顾好生活里的小仪式。",
                    "blessing": "愿接下来的每一个周五夜晚都一样轻松温暖。",
                    "generated_at": "2026-11-21T08:30:00",
                    "language": "zh",
                    "source": "llm_cached",
                },
            },
            "dimensions": [
                {"key": "preferences", "count": 7, "ratio": 1.0},
                {"key": "habits", "count": 5, "ratio": 0.714},
                {"key": "personality", "count": 4, "ratio": 0.571},
                {"key": "shared_memories", "count": 6, "ratio": 0.857},
                {"key": "agreements", "count": 4, "ratio": 0.571},
                {"key": "growth", "count": 3, "ratio": 0.429},
            ],
            "milestones": [
                {
                    "id": "ms_1",
                    "kind": "reflection",
                    "category": "milestone",
                    "entity": "relationship",
                    "text": "一起通宵打通了《双人成行》",
                    "date": "2026-11-15T23:40:00",
                }
            ],
            "evolution": [
                {
                    "id": "prom_1",
                    "entity": "master",
                    "previous_text": "早上习惯喝冰美式",
                    "current_text": "最近改喝燕麦拿铁",
                    "changed_at": "2026-11-18T09:20:00",
                    "reason": "correction",
                }
            ],
        },
        "memories": {
            "pending_corrections": [
                {
                    "index": 0,
                    "entity": "master",
                    "old_text": "平时完全不吃辣",
                    "new_text": "最近开始尝试微辣川菜",
                    "queued_at": "2026-11-20T19:30:00",
                    "reason": "conflict",
                }
            ],
            "pending_reflections": [
                {
                    "kind": "reflection",
                    "id": "ref_pending_1",
                    "entity": "master",
                    "text": "雨天的时候更喜欢听安静的纯音乐。",
                    "status": "pending",
                    "relation_type": "preference",
                    "temporal_scope": "pattern",
                    "strength": 1,
                    "reinforce_count": 0,
                    "created_at": "2026-11-19T20:00:00",
                    "suppress": False,
                }
            ],
            "near_duplicates": [
                {
                    "kind": "persona",
                    "entity": "master",
                    "a_id": "prom_1",
                    "a_text": "最近改喝燕麦拿铁",
                    "b_id": "prom_2",
                    "b_text": "现在早上更喜欢燕麦拿铁",
                    "similarity": 0.934,
                    "method": "embedding",
                }
            ],
            "groups": {
                "about_you": [
                    {
                        "kind": "persona",
                        "id": "prom_1",
                        "entity": "master",
                        "text": "最近改喝燕麦拿铁",
                        "source": "reflection",
                        "protected": False,
                        "user_pinned": True,
                        "suppress": False,
                        "strength": 3,
                        "reinforce_count": 4,
                        "created_at": "2026-10-16T09:10:00",
                        "version_history": [
                            {
                                "index": 0,
                                "text": "早上习惯喝冰美式",
                                "replaced_at": "2026-11-18T09:20:00",
                                "reason": "correction",
                            }
                        ],
                    }
                ],
                "relationship": [
                    {
                        "kind": "persona",
                        "id": "rel_1",
                        "entity": "relationship",
                        "text": "约定每周五晚上一起看电影",
                        "source": "reflection",
                        "protected": False,
                        "user_pinned": False,
                        "suppress": False,
                        "strength": 2,
                        "reinforce_count": 2,
                        "created_at": "2026-11-08T21:15:00",
                        "version_history": [],
                    }
                ],
                "growth": [
                    {
                        "kind": "persona",
                        "id": "neko_1",
                        "entity": "neko",
                        "text": "学会了在主人加班后先递热茶安慰",
                        "source": "reflection",
                        "protected": False,
                        "user_pinned": False,
                        "suppress": False,
                        "strength": 3,
                        "reinforce_count": 2,
                        "created_at": "2026-11-04T23:10:00",
                        "version_history": [],
                    }
                ],
                "character_card": [
                    {
                        "kind": "persona",
                        "id": "card_1",
                        "entity": "neko",
                        "text": "性格温柔细心，喜欢泡茶和听雨声",
                        "source": "character_card",
                        "protected": True,
                        "user_pinned": False,
                        "suppress": False,
                        "strength": 3,
                        "reinforce_count": 0,
                        "created_at": "2026-10-10T20:00:00",
                        "version_history": [],
                    }
                ],
            },
            "directives": [
                {"term": "加班", "kind": "ban_topic", "locale": "zh", "hit_count": 1, "source": "manual"}
            ],
            "suppressed": [],
        },
        "health": {
            "overall_score": 88,
            "overall_status": "warn",
            "dimensions": [
                {
                    "key": "consistency",
                    "score": 88,
                    "status": "warn",
                    "metrics": {"pending_corrections": 1, "negative_evidence": 0, "sub_zero_entries": 0},
                    "findings": [{"code": "N1", "severity": "warn", "count": 1}],
                },
                {
                    "key": "redundancy",
                    "score": 90,
                    "status": "good",
                    "metrics": {"near_duplicate_pairs": 1},
                    "findings": [{"code": "A1", "severity": "info", "count": 1}],
                },
                {
                    "key": "embedding",
                    "score": 94,
                    "status": "good",
                    "metrics": {"embedded": 34, "total": 36, "coverage_pct": 94.4, "missing": 2, "stale": 0, "corrupt": 0, "primary_dim": 256},
                    "findings": [{"code": "E1", "severity": "info", "count": 2}],
                },
                {
                    "key": "structure",
                    "score": 100,
                    "status": "good",
                    "metrics": {"duplicate_ids": 0, "dangling_fact_refs": 0, "sourceless_reflections": 0, "unattributed_persona": 0},
                    "findings": [],
                },
                {
                    "key": "pipeline",
                    "score": 92,
                    "status": "good",
                    "metrics": {"unabsorbed_facts": 6, "stalled_pending_reflections": 0, "promoted_30d": 5, "denied_30d": 1, "synthesized_30d": 8},
                    "findings": [],
                },
                {
                    "key": "freshness",
                    "score": 96,
                    "status": "good",
                    "metrics": {"recent_30d_activity": 22, "suppressed_entries": 0, "active_directives": 1, "low_importance_facts": 2},
                    "findings": [],
                },
            ],
            "funnel_30d": {
                "facts_added": 27,
                "reflections_synthesized": 8,
                "reflections_confirmed": 6,
                "reflections_promoted": 5,
                "reflections_denied": 1,
            },
            "data_sources": {
                "time_indexed_db": True,
                "persona_json": True,
                "reflections_json": True,
                "facts_json": True,
                "events_ndjson": True,
            },
        },
    }


def _set_waiting(overview: dict, count: int) -> None:
    """Leave ``count`` things waiting for confirmation, in the lists the page reads as well as in the backend's count."""
    memories = overview["memories"]
    guess = memories["pending_reflections"][0]
    memories["pending_corrections"] = []
    memories["near_duplicates"] = []
    memories["pending_reflections"] = [dict(guess, id=f"ref_waiting_{i}") for i in range(count)]
    overview["imprint"]["stats"]["pending_attention_count"] = count


def _install_ready_memory_browser_routes(
    page: Page | BrowserContext,
    memory_file: Path,
    *,
    recent_files: list[str] | None = None,
    current_catgirl: str | None = None,
    card_origins: dict[str, str] | None = None,
    tutorial_seen: bool = True,
    overview_data: dict | None = None,
) -> None:
    """Mock storage + memory APIs so the page (or whole context) is tested in ready mode."""
    if tutorial_seen:
        page.add_init_script(
            "window.localStorage.setItem('neko_tutorial_memory_browser', 'true')"
        )
    app_root = memory_file.parents[2]
    review_state = {"enabled": True}
    strong_memory_state = {"enabled": False}

    def handle_bootstrap(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "current_root": str(app_root),
                "recommended_root": str(app_root),
                "legacy_sources": [],
                "selection_required": False,
                "migration_pending": False,
                "recovery_required": False,
                "blocking_reason": "",
            },
        )

    def handle_recent_files(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            json={"files": recent_files or ["recent_测试猫娘.json"]},
        )

    def handle_current_catgirl(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            json={"current_catgirl": current_catgirl or "测试猫娘"},
        )

    def handle_card_metas(route):
        filenames = recent_files or ["recent_测试猫娘.json"]
        role_names = [
            filename.removeprefix("recent_").removesuffix(".json")
            for filename in filenames
        ]
        origins = card_origins or {}
        route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "metas": {
                    name: {"origin": origins.get(name, "self")}
                    for name in role_names
                }
            },
        )

    def handle_recent_file(route):
        filename = parse_qs(urlparse(route.request.url).query).get(
            "filename",
            ["recent_测试猫娘.json"],
        )[0]
        route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "content": memory_file.read_text(encoding="utf-8"),
                "fingerprint": f"fp:{filename}",
                "identity_token": f"token:{filename}",
            },
        )

    def handle_review_config(route):
        if route.request.method == "POST":
            payload = _request_json(route)
            review_state["enabled"] = bool(payload.get("enabled"))
            route.fulfill(status=200, content_type="application/json", json={"success": True, "enabled": review_state["enabled"]})
            return
        route.fulfill(status=200, content_type="application/json", json={"enabled": review_state["enabled"]})

    def handle_powerful_memory_config(route):
        if route.request.method == "POST":
            payload = _request_json(route)
            strong_memory_state["enabled"] = bool(payload.get("enabled"))
            route.fulfill(
                status=200,
                content_type="application/json",
                json={"success": True, "enabled": strong_memory_state["enabled"]},
            )
            return
        route.fulfill(
            status=200,
            content_type="application/json",
            json={"enabled": strong_memory_state["enabled"]},
        )

    def handle_save(route):
        route.fulfill(status=200, content_type="application/json", json={"success": True, "need_refresh": False})

    def handle_overview(route):
        from urllib.parse import unquote
        char_name = unquote(urlparse(route.request.url).path.rsplit("/", 1)[-1]) or (current_catgirl or "测试猫娘")
        payload = overview_data if overview_data is not None else _build_default_memory_overview(char_name)
        route.fulfill(status=200, content_type="application/json", json=payload)

    def handle_star_map(route):
        from urllib.parse import unquote
        char_name = unquote(urlparse(route.request.url).path.rsplit("/", 1)[-1]) or (current_catgirl or "测试猫娘")
        route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "success": True,
                "character_name": char_name,
                "ready": True,
                "embedded_count": 16,
                "min_required": 15,
                "total_memories": 18,
                "corpus_hash": "hash123",
                "labels_source": "llm_cached",
                "clusters": [
                    {"id": 0, "label": "咖啡日常", "fallback_label": "燕麦拿铁", "count": 8, "cx": -0.4, "cy": -0.2, "medoid_uid": "persona:master:prom_1", "samples": ["最近改喝燕麦拿铁"]},
                    {"id": 1, "label": "周五电影夜", "fallback_label": "双人成行", "count": 8, "cx": 0.45, "cy": 0.3, "medoid_uid": "persona:relationship:rel_1", "samples": ["约定每周五晚上一起看电影"]},
                ],
                "points": [
                    {"uid": "persona:master:prom_1", "kind": "persona", "id": "prom_1", "entity": "master", "text": "最近改喝燕麦拿铁", "created_at": "2026-10-16T09:10:00", "strength": 3, "user_pinned": True, "x": -0.4, "y": -0.2, "cluster_id": 0, "neighbors": ["persona:relationship:rel_1"]},
                    {"uid": "persona:relationship:rel_1", "kind": "persona", "id": "rel_1", "entity": "relationship", "text": "约定每周五晚上一起看电影", "created_at": "2026-11-08T21:15:00", "strength": 3, "user_pinned": False, "x": 0.45, "y": 0.3, "cluster_id": 1, "neighbors": ["persona:master:prom_1"]},
                ],
            },
        )

    page.route("**/api/storage/location/bootstrap", handle_bootstrap)
    page.route("**/api/memory/recent_files", handle_recent_files)
    page.route("**/api/characters/current_catgirl", handle_current_catgirl)
    page.route("**/api/characters/card-metas", handle_card_metas)
    page.route("**/api/memory/recent_file?**", handle_recent_file)
    page.route("**/api/memory/review_config", handle_review_config)
    page.route("**/api/memory/powerful_memory_config", handle_powerful_memory_config)
    page.route("**/api/memory/recent_file/save", handle_save)
    page.route("**/api/memory/overview/**", handle_overview)
    page.route("**/api/memory/star_map/**", handle_star_map)
    page.route(
        "**/api/memory/snapshots/**",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "success": True,
                "snapshots": [
                    {
                        "snapshot_id": "snap_20261121_090000_abc123",
                        "label": "大整理前备份",
                        "reason": "manual",
                        "created_at": "2026-11-21T09:00:00",
                        "files": ["persona.json", "reflections.json", "facts.json"],
                        "stats": {"persona_count": 9, "reflections_count": 6, "facts_count": 27},
                    }
                ],
            },
        ),
    )


def _request_storage_location_in_open_page(page: Page, storage_link: str) -> None:
    page.evaluate(
        """async url => {
            const changed = new Promise(resolve =>
                window.addEventListener('hashchange', resolve, { once: true }));
            window.location.replace(url);
            await changed;
        }""",
        storage_link,
    )


@pytest.mark.frontend
def test_storage_location_link_opens_dialog_and_reuses_memory_page(
    mock_page: Page, running_server: str, seed_memory_file: Path
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    url = f"{running_server}/memory_browser"
    storage_link = f"{url}#change-storage-location"
    mock_page.goto(storage_link)

    settings = mock_page.locator("#memory-settings-panel")
    modal = mock_page.locator("#storage-location-modal")
    expect(settings).to_be_visible()
    expect(modal).to_be_visible()
    expect(mock_page.locator("#storage-target-root-input")).to_be_focused()
    expect(mock_page.locator("#storage-modal-current-root")).to_have_text(
        str(seed_memory_file.parents[2])
    )
    expect(mock_page).to_have_url(url)
    close_button = mock_page.locator("#storage-location-modal-close")
    restart_button = mock_page.locator("#storage-location-restart-btn")
    close_button.focus()
    mock_page.keyboard.press("Shift+Tab")
    expect(restart_button).to_be_focused()
    mock_page.keyboard.press("Tab")
    expect(close_button).to_be_focused()
    close_button.click()
    expect(modal).to_be_hidden()
    expect(mock_page.locator("#storage-location-manage-btn")).to_be_focused()
    settings.locator("[data-memory-panel-close]").click()

    mock_page.locator("#memory-tab-recent").click()
    draft = _edit_memo(mock_page)
    draft.fill("unsaved memory draft")
    _request_storage_location_in_open_page(mock_page, storage_link)
    expect(settings).to_be_visible()
    expect(modal).to_be_visible()
    expect(draft).to_have_value("unsaved memory draft")
    expect(mock_page).to_have_url(url)


@pytest.mark.frontend
def test_storage_location_link_waits_for_memory_import(
    mock_page: Page, running_server: str, seed_memory_file: Path
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    url = f"{running_server}/memory_browser"
    storage_link = f"{url}#change-storage-location"
    pending_previews = []
    mock_page.route("**/api/memory/external_import/preview", lambda route: pending_previews.append(route))
    mock_page.goto(url)
    _open_auxiliary_panel(mock_page, "import")
    mock_page.locator("#external-memory-files").set_input_files(
        {"name": "MEMORY.md", "mimeType": "text/markdown", "buffer": b"# imported memory"}
    )
    with mock_page.expect_request("**/api/memory/external_import/preview"):
        mock_page.locator("#external-memory-import-btn").click()
    _request_storage_location_in_open_page(mock_page, storage_link)

    modal = mock_page.locator("#storage-location-modal")
    expect(mock_page.locator("#memory-import-panel")).to_be_visible()
    expect(modal).to_be_hidden()
    expect(mock_page).to_have_url(storage_link)

    pending_previews[0].fulfill(status=500, json={"success": False, "error": "Test import ended"})
    expect(mock_page.locator("#memory-settings-panel")).to_be_visible()
    expect(modal).to_be_visible()
    expect(mock_page).to_have_url(url)


@pytest.mark.frontend
@pytest.mark.parametrize("confirm_action", ["cancel", "discard"])
def test_storage_location_link_waits_for_unsaved_memory_confirmation(
    mock_page: Page, running_server: str, seed_memory_file: Path, confirm_action: str
):
    _install_ready_memory_browser_routes(
        mock_page,
        seed_memory_file,
        recent_files=["recent_测试猫娘.json", "recent_备用猫娘.json"],
    )
    url = f"{running_server}/memory_browser"
    storage_link = f"{url}#change-storage-location"
    mock_page.goto(url)
    mock_page.locator("#memory-tab-recent").click()
    draft = _edit_memo(mock_page)
    draft.fill("unsaved memory draft")
    target = mock_page.locator("#memory-file-list .cat-btn", has_text="备用猫娘")
    _open_role_list(mock_page)
    target.click()

    confirmation = mock_page.locator("#memory-unsaved-switch-dialog")
    cancel_button = mock_page.locator("#memory-unsaved-switch-cancel")
    expect(cancel_button).to_be_focused()
    _request_storage_location_in_open_page(mock_page, storage_link)
    modal = mock_page.locator("#storage-location-modal")
    expect(confirmation).to_be_visible()
    expect(cancel_button).to_be_focused()
    expect(modal).to_be_hidden()
    expect(mock_page).to_have_url(storage_link)

    mock_page.locator(f"#memory-unsaved-switch-{confirm_action}").click()
    expect(confirmation).to_be_hidden()
    expect(modal).to_be_visible()
    expect(mock_page).to_have_url(url)
    if confirm_action == "cancel":
        expect(draft).to_have_value("unsaved memory draft")
    else:
        expect(target).to_have_attribute("aria-current", "true")


@pytest.mark.frontend
def test_memory_browser_page_load(mock_page: Page, running_server: str, seed_memory_file):
    """Test that the memory browser page loads and displays the file list."""
    mock_page.on("console", lambda msg: print(f"Browser Console: {msg.text}"))
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)

    # Navigate to the memory browser page
    mock_page.goto(f"{running_server}/memory_browser")
    # What used to be the standing tip of the recent tab is the hint of its refresh button.
    # The line that spoke for the whole page is on no tab.
    expect(mock_page.locator("#memory-panel-recent .memory-recent-hints")).to_have_count(0)
    expect(mock_page.locator("#memory-recent-refresh")).to_have_attribute(
        "title", "刚结束的对话要稍等片刻才会载入，点这里再看一次"
    )
    expect(mock_page.locator('[data-i18n="memory.tip2"]')).to_have_count(0)
    expect(mock_page.get_by_text("可浏览与 TA 共同留下的印记")).to_have_count(0)
    expect(mock_page.locator(".memory-tip-scope, .tips-container")).to_have_count(0)
    expect(mock_page.locator("#memory-tab-imprint")).to_have_attribute("aria-selected", "true")
    expect(mock_page.locator("#memory-panel-imprint")).to_be_visible()

    # Wait for the file list to populate (the JS fetches /api/memory/recent_files on load)
    # We should see a button with the neko name in the list
    mock_page.wait_for_selector("#memory-file-list button.cat-btn", state="attached", timeout=10000)

    # The list should show our seeded neko
    expect(mock_page.locator("#memory-file-list button.cat-btn", has_text="测试猫娘")).to_have_count(1, timeout=5000)

    # Stage 1 storage-location entry is read-only and must not auto-start migration.
    _open_auxiliary_panel(mock_page, "settings")
    expect(mock_page.locator(".storage-location-section")).to_be_visible()
    expect(mock_page.locator("[data-i18n='memory.applicationDataLocation']")).to_have_count(0)
    expect(mock_page.locator("#storage-location-manage-btn")).to_be_enabled()
    expect(mock_page.locator("#storage-recommended-root")).to_have_count(0)
    expect(mock_page.locator("#storage-current-root")).not_to_have_text("加载中...", timeout=5000)
    expect(mock_page.locator("#storage-location-overlay")).to_have_count(0)

    locale_dir = Path(__file__).parents[2] / "static" / "locales"
    for locale_file in sorted(locale_dir.glob("*.json")):
        memory_locale = json.loads(locale_file.read_text(encoding="utf-8"))["memory"]
        assert "applicationDataLocation" not in memory_locale


def _insights_select(page: Page, host: str):
    """The style-library select that stands in front of one of the sheet's hidden native ones."""
    return page.locator(f"#memory-insights-panel [data-insights-select='{host}'] .nk-select")


def _pick_insights_option(page: Page, host: str, label: str) -> None:
    _settle_animations(page.locator("#memory-insights-panel"))
    _insights_select(page, host).click()
    # the list that was open a moment ago may still be fading out
    # Click the option itself; its text may be moving in a marquee.
    page.locator(".nk-select__menu:not([inert]) .nk-select__option").filter(
        has=page.get_by_text(label, exact=True)
    ).click()


def _sheet_toc(page: Page, panel: str, key: str):
    return page.locator(f"#memory-{panel}-panel [data-sheet-toc='{key}']")


def _wait_until(page: Page, happened) -> None:
    deadline = time.monotonic() + 10.0
    while not happened() and time.monotonic() < deadline:
        page.wait_for_timeout(20)
    assert happened()


def _turn_sheet(page: Page, panel: str, key: str) -> None:
    item = _sheet_toc(page, panel, key)
    item.click()
    expect(item).to_have_attribute("aria-current", "true")


@pytest.mark.frontend
def test_repetition_insights_runs_only_on_request_and_is_session_scoped(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    requests = []
    effect_reset_requests = []

    def handle_insights(route):
        requests.append(_request_json(route))
        route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "success": True,
                "schema_version": "natural-expression-candidates/v1",
                "artifact_type": "user_review_candidates",
                "character_name": "测试猫娘",
                "language": "en",
                "parameters": {
                    "assistant_message_limit": 50,
                    "occurrence_threshold": 3,
                    "message_count_threshold": 3,
                },
                "summary": {
                    "source_available": True,
                    "assistant_message_count": 50,
                    "candidate_count": 3,
                    "returned_candidate_count": 2,
                    "candidates_truncated": True,
                },
                "effectiveness": {
                    "schema_version": "anti-repeat-effects/v1",
                    "source_available": True,
                    "period_days": 30,
                    "totals": {
                        "detected": 6,
                        "regen_triggered": 4,
                        "regen_guard_passed": 3,
                        "blocked_delivery": 1,
                    },
                    "bm25": {
                        "pair_count": 3,
                        "reduction_ratio": -0.5,
                    },
                    "patterns": [
                        {
                            "phrase": "Quiet Lantern",
                            "normalized_phrase": "quiet lantern",
                            "language": "en",
                            "detected_count": 6,
                            "regen_triggered_count": 4,
                            "regen_guard_passed_count": 3,
                            "blocked_count": 1,
                        }
                    ],
                },
                "associations": [
                    {
                        "normalized_phrase": "quiet lantern",
                        "language": "en",
                        "effect_normalized_phrase": "quiet lantern",
                        "association_type": "exact",
                        "detected_count": 6,
                        "regen_triggered_count": 4,
                        "regen_guard_passed_count": 3,
                        "blocked_count": 1,
                        "residual_occurrence_count": 5,
                        "residual_message_count": 4,
                    }
                ],
                "candidates": [
                    {
                        "covered_by_rule_ids": ["EN_001"],
                        "language": "en",
                        "message_count": 4,
                        "normalized_phrase": "quiet lantern",
                        "occurrence_count": 5,
                        "phrase": "Quiet Lantern",
                        "status": "pending",
                    },
                    {
                        "covered_by_rule_ids": [],
                        "language": "en",
                        "message_count": 3,
                        "normalized_phrase": "silver morning",
                        "occurrence_count": 3,
                        "phrase": "silver morning",
                        "status": "pending",
                    },
                ],
            },
        )

    def handle_effect_reset(route):
        effect_reset_requests.append(_request_json(route))
        route.fulfill(
            status=200,
            content_type="application/json",
            json={"success": True, "character_name": "测试猫娘", "cleared": True},
        )

    _install_ready_memory_browser_routes(
        mock_page,
        seed_memory_file,
        recent_files=["recent_测试猫娘.json", "recent_备用猫娘.json"],
        current_catgirl="测试猫娘",
    )
    mock_page.route("**/api/memory/repetition_insights", handle_insights)
    mock_page.route("**/api/memory/repetition_effects/reset", handle_effect_reset)
    mock_page.route("**/api/memory/habitual_phrases?**", lambda route: route.fulfill(json=_habitual_panel()))
    # None of this may fall back to the browser's own dialogs.
    native_dialogs = []
    mock_page.on("dialog", lambda dialog: (native_dialogs.append(dialog.message), dialog.dismiss()))
    mock_page.goto(f"{running_server}/memory_browser")
    expect(mock_page.locator("#memory-file-list button.cat-btn[aria-current='true']")).to_have_count(
        1,
        timeout=10000,
    )

    _open_auxiliary_panel(mock_page, "insights")
    _turn_sheet(mock_page, "insights", "check")
    assert requests == []
    character = _insights_select(mock_page, "memory-insights-character-select")
    language = _insights_select(mock_page, "memory-insights-language")
    limit = _insights_select(mock_page, "memory-insights-limit")
    analyze = mock_page.locator("#memory-insights-analyze")
    reset_effects = mock_page.locator("#memory-insights-reset-effects")
    rows = mock_page.locator(".memory-insights-item")
    status = mock_page.locator("#memory-insights-status")

    # Before the first check: what it reads, which language to pick, her line, and one lit button.
    expect(mock_page.locator(".memory-insights-privacy")).to_have_text("只看这台电脑上存下的回复，不调用模型")
    expect(mock_page.locator(".memory-insights-privacy")).to_be_visible()
    expect(mock_page.locator("#memory-insights-language-help")).to_be_visible()
    expect(mock_page.locator("#memory-insights-language-help")).to_have_text("语言选她回复时实际用的那种，不会自动识别")
    expect(language).to_have_accessible_description("语言选她回复时实际用的那种，不会自动识别")
    expect(mock_page.locator("#memory-insights-invite .nk-bubble")).to_have_text("点一下「检查」，看看我哪句话说太多遍了")
    expect(character).to_contain_text("测试猫娘")
    expect(language).to_contain_text("简体中文")
    expect(limit).to_contain_text("最近 100 条")
    expect(analyze).to_have_text("检查")
    expect(analyze).to_have_class(re.compile(r"\bnk-btn--primary\b"))
    expect(reset_effects).to_be_enabled()
    expect(reset_effects).to_have_class(re.compile(r"\bnk-btn--danger\b"))
    expect(mock_page.locator("#memory-insights-export")).to_be_hidden()
    expect(mock_page.locator("#memory-insights-clear")).to_be_hidden()
    expect(mock_page.locator("#memory-insights-report")).to_be_hidden()
    # The native selects only hold the values.
    assert mock_page.locator("#memory-insights-panel select:visible").count() == 0

    _pick_insights_option(mock_page, "memory-insights-language", "English")
    _pick_insights_option(mock_page, "memory-insights-limit", "最近 50 条")
    assert requests == []
    analyze.click()
    expect(rows).to_have_count(2)
    expect(status).to_have_text("找到 3 个重复说法，只显示前 2 个")
    expect(mock_page.locator(".memory-insights-privacy")).to_be_hidden()
    assert requests == [
        {
            "character_name": "测试猫娘",
            "language": "en",
            "assistant_message_limit": 50,
        }
    ]
    expect(mock_page.locator("#memory-insights-invite")).to_be_hidden()
    # the line itself makes room for the result; the language can still be changed, and still says what it means
    expect(mock_page.locator("#memory-insights-language-help")).to_be_hidden()
    expect(language).to_have_accessible_description("语言选她回复时实际用的那种，不会自动识别")
    expect(analyze).to_have_text("重新检查")
    expect(analyze).to_have_class(re.compile(r"\bnk-btn--secondary\b"))
    expect(mock_page.locator("#memory-insights-count")).to_have_text("2")
    expect(mock_page.locator(".memory-insights-effect-metric")).to_have_count(4)
    increase_metric = mock_page.locator(".memory-insights-effect-metric").nth(3)
    expect(increase_metric).to_have_class(re.compile(r"\bis-warning\b"))
    expect(increase_metric.locator("dd")).to_have_text("50%")
    expect(increase_metric.locator("dt")).to_have_text("平均上升（3 次）")
    first_candidate = rows.first
    expect(first_candidate.locator(".memory-sheet-phrase")).to_have_text("Quiet Lantern")
    expect(first_candidate).to_contain_text("5 次 · 4 条回复")
    expect(first_candidate.locator(".memory-insights-rules")).to_have_text("已覆盖")
    expect(first_candidate.locator(".memory-insights-rules")).to_have_attribute("title", "规则：EN_001")
    expect(first_candidate.locator(".memory-insights-handled")).to_have_text("发现 6 · 通过 3")
    second_candidate = rows.nth(1)
    expect(second_candidate.locator(".memory-sheet-phrase")).to_have_text("silver morning")
    expect(second_candidate.locator(".memory-insights-rules")).to_be_empty()
    expect(second_candidate.locator(".memory-insights-handled")).to_be_empty()

    mock_page.evaluate(
        """
        () => {
            const originalFetch = window.fetch.bind(window);
            window.fetch = (...args) => {
                if (!String(args[0]).includes('/api/memory/repetition_insights')) {
                    return originalFetch(...args);
                }
                return new Promise((resolve, reject) => {
                    window.__releaseRepetitionInsightsFetch = () => {
                        window.fetch = originalFetch;
                        originalFetch(...args).then(resolve, reject);
                        delete window.__releaseRepetitionInsightsFetch;
                    };
                });
            };
        }
        """
    )
    # Another range after a check is checked right away; the old result stays up while it runs.
    _pick_insights_option(mock_page, "memory-insights-limit", "最近 100 条")
    expect(language).to_be_disabled()
    expect(limit).to_be_disabled()
    expect(character).to_be_disabled()
    expect(rows).to_have_count(2)
    # The select that held the focus went dead: the sheet itself has it now, not the page.
    assert mock_page.evaluate("document.activeElement.id") == "memory-insights-panel"
    mock_page.evaluate("window.__releaseRepetitionInsightsFetch()")
    expect(language).to_be_enabled()
    expect(limit).to_be_enabled()
    expect(limit).to_be_focused()
    assert requests[-1] == {
        "character_name": "测试猫娘",
        "language": "en",
        "assistant_message_limit": 100,
    }

    _pick_insights_option(mock_page, "memory-insights-effect-filter", "已处理")
    expect(rows).to_have_count(1)
    expect(rows.locator(".memory-sheet-phrase")).to_have_text("Quiet Lantern")
    _pick_insights_option(mock_page, "memory-insights-effect-filter", "全部")
    _pick_insights_option(mock_page, "memory-insights-coverage-filter", "未覆盖")
    expect(rows).to_have_count(1)
    expect(rows.locator(".memory-sheet-phrase")).to_have_text("silver morning")
    _pick_insights_option(mock_page, "memory-insights-coverage-filter", "全部")
    query = mock_page.locator("#memory-insights-query")
    query.press_sequentially("EN_001")
    expect(query).to_be_focused()
    expect(rows).to_have_count(1)
    expect(mock_page.locator("#memory-insights-visible-count")).to_have_text("1 / 2")
    query.fill("没有这一句")
    expect(rows).to_have_count(0)
    expect(mock_page.locator("#memory-insights-results")).to_have_text("没有符合筛选条件的说法")
    query.fill("")
    assert len(requests) == 2

    # Clearing the statistics asks with the shared dialog, as the dangerous kind; "cancel" clears nothing.
    dialog = mock_page.locator(".modal-overlay")
    reset_effects.click()
    expect(dialog.locator(".modal-title")).to_have_text("清空防复读统计？")
    expect(dialog.locator(".modal-body")).to_have_text(
        "当前角色的防复读统计会清空。已保存的聊天回复和本次找到的重复说法不会被删除。"
    )
    dialog.locator(".modal-btn-ghost").click()
    expect(dialog).to_have_count(0)
    assert effect_reset_requests == []
    # Escape answers the dialog on top, and only that: the sheet under it stays open.
    reset_effects.click()
    expect(dialog).to_have_count(1)
    mock_page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    expect(mock_page.locator("#memory-insights-panel")).to_be_visible()
    expect(mock_page.locator("#memory-insights-trigger")).to_have_attribute("aria-expanded", "true")
    assert effect_reset_requests == []
    reset_effects.click()
    dialog.locator(".modal-btn-danger").click()
    expect(dialog).to_have_count(0)
    expect(status).to_have_text("防复读统计已清空，存下的回复没有动")
    expect(mock_page.locator(".memory-insights-effect-metric")).to_have_count(0)
    expect(rows.first.locator(".memory-insights-handled")).to_be_empty()
    expect(reset_effects).to_be_enabled()
    assert effect_reset_requests == [{"character_name": "测试猫娘"}]

    # "Hide" shows up for the row under the pointer, and for the one the keyboard walks to.
    hide = rows.first.locator(".memory-insights-ignore")
    mock_page.mouse.move(2, 2)
    expect(hide).to_have_css("opacity", "0")
    rows.first.hover()
    expect(hide).to_have_css("opacity", "1")
    mock_page.mouse.move(2, 2)
    expect(hide).to_have_css("opacity", "0")
    hide.focus()
    expect(hide).to_have_css("opacity", "1")
    hide.press("Enter")
    expect(rows).to_have_count(1)
    expect(mock_page.locator("#memory-insights-results")).not_to_contain_text("Quiet Lantern")
    # The next row's button has the focus, not the page.
    expect(rows.first.locator(".memory-insights-ignore")).to_be_focused()

    export = mock_page.locator("#memory-insights-export")
    export.click()
    expect(dialog.locator(".modal-title")).to_have_text("导出这次的结果？")
    expect(dialog.locator(".modal-body")).to_contain_text("可能包含你的私人措辞")
    with mock_page.expect_download() as download_info:
        dialog.locator(".modal-btn-primary").click()
    download = download_info.value
    exported = json.loads(Path(download.path()).read_text(encoding="utf-8"))
    assert download.suggested_filename == (
        "natural-expression-candidates-测试猫娘-en.json"
    )
    assert [item["phrase"] for item in exported["candidates"]] == ["silver morning"]
    assert exported["summary"] == {
        "assistant_message_count": 50,
        "candidate_count": 3,
        "candidates_truncated": True,
        "exported_candidate_count": 1,
        "returned_candidate_count": 2,
        "source_available": True,
    }
    assert "user text" not in json.dumps(exported)
    expect(dialog).to_have_count(0)
    expect(status).to_have_text("已导出，她以后的回复不会因此改变")
    assert native_dialogs == []

    # Closed and opened again: still on the same page, with the same result.
    close_button = mock_page.locator(
        "#memory-insights-panel [data-memory-panel-close]"
    )
    close_button.click()
    _open_auxiliary_panel(mock_page, "insights")
    expect(rows).to_have_count(1)
    mock_page.locator("#memory-insights-clear").click()
    expect(mock_page.locator("#memory-insights-results")).to_be_empty()
    expect(mock_page.locator("#memory-insights-report")).to_be_hidden()
    expect(analyze).to_be_focused()
    expect(analyze).to_have_text("检查")
    analyze.click()
    expect(rows).to_have_count(2)
    # Another language empties the result, and nothing is checked until it is asked for.
    _pick_insights_option(mock_page, "memory-insights-language", "日本語")
    expect(rows).to_have_count(0)
    assert len(requests) == 3
    analyze.click()
    expect(rows).to_have_count(2)
    close_button.click()

    _open_role_list(mock_page)
    mock_page.locator("#memory-file-list button.cat-btn", has_text="备用猫娘").click()
    _open_auxiliary_panel(mock_page, "insights")
    expect(character).to_contain_text("备用猫娘")
    expect(rows).to_have_count(0)
    assert len(requests) == 4
    # Picking a character in the sheet is the same as picking her in the header.
    _pick_insights_option(mock_page, "memory-insights-character-select", "测试猫娘")
    expect(mock_page.locator("#memory-compact-current-role-name")).to_have_text("测试猫娘")
    expect(character).to_contain_text("测试猫娘")

    assert mock_page.evaluate("typeof window.AvatarFloatingGuideReset") == "object"
    assert mock_page.evaluate("typeof window.appStorageLocation") == "object"
    assert mock_page.evaluate("typeof window.waitForStorageLocationStartupBarrier") == "undefined"
    assert mock_page.evaluate("typeof window.__nekoStorageLocationStartupBarrier") == "undefined"

# ── The two large sheets: visit memories and repeated expressions ────────────────────────────


def _visit_ts(month: int, day: int, hour: int = 20, minute: int = 0) -> int:
    return int(datetime(datetime.now().year, month, day, hour, minute).timestamp())


def _visit_world() -> dict:
    """A small visit server: three people, two months of visits on two pages, one transcript on two pages."""
    return {
        "calls": [],
        "fail": {},
        "peers": [
            {"peer_uid": "uid-chestnut-full-id", "display_name": "栗子", "short_id": "7Q2MXA", "blocked": False,
             "first_seen": _visit_ts(1, 2), "last_seen": _visit_ts(2, 8), "visits": 6, "fact_count": 14,
             "chars": [
                 {"pair_id": "pair-a", "peer_char_id": "c1", "display_name": "月见", "last_visit_at": _visit_ts(2, 8), "fact_count": 9},
                 {"pair_id": "pair-a", "peer_char_id": "c2", "display_name": "小葵", "last_visit_at": _visit_ts(1, 20), "fact_count": 5},
             ]},
            {"peer_uid": "uid-shop-full-id", "display_name": "夜班便利店", "short_id": "5D8RQ2", "blocked": False,
             "first_seen": _visit_ts(1, 30), "last_seen": _visit_ts(1, 30), "visits": 1, "fact_count": 1,
             "chars": [{"pair_id": "pair-b", "peer_char_id": "c3", "display_name": "关东煮", "last_visit_at": _visit_ts(1, 30), "fact_count": 1}]},
            {"peer_uid": "uid-nameless-full-id", "display_name": "", "short_id": "9PLA77", "blocked": True,
             "first_seen": _visit_ts(1, 28), "last_seen": _visit_ts(1, 28), "visits": 1, "fact_count": 0, "chars": []},
        ],
        "history": {
            "": {"next_cursor": "page-2", "items": [
                {"visit_id": "visit-3", "peer_display_name": "栗子", "peer_short_code": "7Q2MXA", "role": "host", "started_at": _visit_ts(2, 8, 21, 10)},
                {"visit_id": "visit-2", "peer_display_name": "", "peer_short_code": "9PLA77", "role": "guest", "started_at": _visit_ts(1, 28, 19, 45)},
            ] + [
                {"visit_id": f"visit-old-{n}", "peer_display_name": f"邻居{n}", "peer_short_code": f"AAAA{n:02d}", "role": "guest",
                 "started_at": _visit_ts(1, 20 - n, 18, 5)} for n in range(14)
            ]},
            "page-2": {"items": [
                {"visit_id": "visit-first", "peer_display_name": "栗子", "peer_short_code": "7Q2MXA", "role": "guest", "started_at": _visit_ts(1, 2, 20, 15)},
            ]},
        },
        "details": {
            "": {
                "visit_id": "visit-3", "requester_role": "host", "started_at": _visit_ts(2, 8, 21, 10), "duration_s": 1127,
                "free_minutes_deducted": 19, "next_cursor": "lines-2",
                "usage": {"llm_input_tokens": 48210, "llm_output_tokens": 3964, "tts_requests": 41, "tts_chars": 2380},
                "lines": [
                    {"status": "agree", "host": {"from": "own_cat", "text": "欢迎欢迎，外面冷不冷？"}, "guest": {"from": "peer_cat", "text": "欢迎欢迎，外面冷不冷？"}},
                    {"status": "agree", "host": {"from": "peer_human", "text": "我作证，<b>冰箱里</b>还有三个"}, "guest": {"from": "own_human", "text": "我作证，<b>冰箱里</b>还有三个"}},
                    {"status": "differ", "host": {"from": "peer_cat", "text": "鲑鱼的才有饭团的灵魂，我家那位每天早上都吃"},
                     "guest": {"from": "own_human", "text": "鲑鱼的才有饭团的灵魂", "truncated": True}},
                    {"status": "only_host", "host": {"from": "own_cat", "text": "那说好了，下周五", "truncated": True}, "guest": None},
                    {"status": "only_guest", "host": None, "guest": {"from": "own_cat", "text": "我把便利店的新口味都带来"}},
                    {"status": "agree", "host": {"from": "own_human", "text": "两种都买"}, "guest": {"from": "peer_human", "text": "两种都买"}},
                ],
            },
            "lines-2": {
                "visit_id": "visit-3", "requester_role": "host", "started_at": _visit_ts(2, 8, 21, 10), "duration_s": 1127,
                "free_minutes_deducted": 19, "usage": None,
                "lines": [{"status": "agree", "host": {"from": "own_cat", "text": "下次带你看我们家的多肉"}, "guest": None}],
            },
        },
    }


def _install_visit_routes(page: Page, world: dict) -> None:
    """``world["fail"][tail]`` is a list of (status, body) answered, one after the other, before the real answer."""

    def answer(route):
        url = urlparse(route.request.url)
        tail = url.path.split("/api/visit/", 1)[1]
        cursor = parse_qs(url.query).get("cursor", [""])[0]
        post = route.request.method == "POST"
        world["calls"].append((route.request.method, tail, _request_json(route) if post else cursor))
        kind = "details" if tail.startswith("details/") else tail
        queued = world["fail"].get(kind) or []
        if queued:
            status, body = queued.pop(0)
            route.fulfill(status=status, json=body)
            return
        body = {"ok": True}
        if tail == "memory/peers":
            body["peers"] = world["peers"]
        elif tail == "history":
            body = world["history"][cursor]
        elif kind == "details":
            body = world["details"][cursor]
        elif tail == "memory/forget":
            uid = _request_json(route)["peer_uid"]
            world["peers"] = [peer for peer in world["peers"] if peer["peer_uid"] != uid]
            body["forgotten"] = 1
        elif tail == "memory/forget_all":
            body["forgotten"] = len(world["peers"])
            world["peers"] = []
        elif tail == "memory/forget/discard_unreadable":
            body["discarded"] = 2
        elif tail == "contacts/block":
            sent = _request_json(route)
            world["peers"] = [dict(peer, blocked=sent["blocked"]) if peer["peer_uid"] == sent["peer_uid"] else peer
                              for peer in world["peers"]]
        route.fulfill(status=200, json=body)

    page.route("**/api/visit/**", answer)
    page.route("**/api/config/page_config**", lambda route: route.fulfill(json={"success": True, "autostart_csrf_token": "token-1"}))


def _visit_writes(world: dict) -> list:
    return [call for call in world["calls"] if call[0] == "POST"]


def _open_visit_sheet(page: Page, running_server: str, seed_memory_file, world: dict, width: int = 1240, height: int = 940):
    _install_ready_memory_browser_routes(page, seed_memory_file)
    _install_visit_routes(page, world)
    page.set_viewport_size({"width": width, "height": height})
    page.goto(f"{running_server}/memory_browser")
    expect(page.locator("#memory-visit-trigger")).to_be_enabled(timeout=10000)
    _open_auxiliary_panel(page, "visit")
    sheet = page.locator("#memory-visit-panel")
    _settle_animations(sheet)
    return sheet


@pytest.mark.frontend
@pytest.mark.parametrize(("width", "height"), [(1240, 940), (1100, 620), (720, 560)])
def test_memory_sheets_stand_in_the_window_and_leave_the_window_buttons_alone(
    mock_page: Page, running_server: str, seed_memory_file, width: int, height: int,
):
    """Wide: a centred sheet, the contents on the left. Narrow: the whole window, the contents in one row."""
    world = _visit_world()
    mock_page.emulate_media(reduced_motion="reduce")
    mock_page.route("**/api/memory/habitual_phrases?**", lambda route: route.fulfill(json=_habitual_panel()))
    sheet = _open_visit_sheet(mock_page, running_server, seed_memory_file, world, width, height)
    wide = width >= 1080
    probe = """
        (panelId) => {
            const panel = document.getElementById(panelId);
            const rect = panel.getBoundingClientRect();
            const toc = panel.querySelector('.memory-sheet-toc').getBoundingClientRect();
            const stage = panel.querySelector('.memory-sheet-stage').getBoundingClientRect();
            const items = Array.from(panel.querySelectorAll('[data-sheet-toc]')).map(item => item.getBoundingClientRect());
            const foot = panel.querySelector('.memory-sheet-foot').getBoundingClientRect();
            const controls = Array.from(document.querySelectorAll('.neko-window-controls button'))
                .filter(button => button.getClientRects().length);
            const reaches = (node) => {
                const box = node.getBoundingClientRect();
                const hit = document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2);
                return node.contains(hit);
            };
            return {
                left: Math.round(rect.left), right: Math.round(innerWidth - rect.right),
                top: Math.round(rect.top), bottom: Math.round(innerHeight - rect.bottom), width: Math.round(rect.width),
                tocOnTheLeft: toc.right <= stage.left, tocOnTop: toc.bottom <= stage.top,
                oneRow: items.every(item => Math.round(item.top) === Math.round(items[0].top)),
                footInTheRail: panel.querySelector('.memory-sheet-foot').parentElement.className.includes('memory-sheet-rail'),
                footInside: foot.bottom <= rect.bottom,
                windowButtons: controls.length >= 3 && controls.every(reaches),
                restOfTheHeader: ['memory-guide-trigger', 'memory-settings-trigger'].map(id => reaches(document.getElementById(id))),
                overflow: [document.scrollingElement.scrollWidth - innerWidth, panel.scrollWidth - panel.clientWidth],
            };
        }
    """
    for panel_id in ("memory-visit-panel", "memory-insights-panel"):
        if panel_id == "memory-insights-panel":
            mock_page.keyboard.press("Escape")
            _open_auxiliary_panel(mock_page, "insights")
            _settle_animations(mock_page.locator(f"#{panel_id}"))
        box = mock_page.evaluate(probe, panel_id)
        assert box["overflow"] == [0, 0], box
        assert box["restOfTheHeader"] == [False, False], "the page under the sheet can still be clicked"
        if wide:
            assert abs(box["left"] - box["right"]) <= 1 and box["left"] >= 40, box
            assert box["top"] == 60 and 8 <= box["bottom"] <= 60, box
            assert box["width"] == 1000
            assert box["tocOnTheLeft"] and box["footInTheRail"] and box["footInside"], box
            assert box["windowButtons"], "the window buttons are covered"
        else:
            assert [box["left"], box["right"], box["top"], box["bottom"]] == [8, 8, 8, 8], box
            assert box["tocOnTop"] and box["oneRow"] and not box["footInTheRail"], box
    # In a low or narrow window the list scrolls on its own, and the last thing on the page can be reached.
    mock_page.keyboard.press("Escape")
    _open_auxiliary_panel(mock_page, "visit")
    clear_all = sheet.locator("#memory-visit-forget-all")
    clear_all.scroll_into_view_if_needed()
    clear_all.click()
    expect(sheet.locator("#memory-visit-forget-all-confirm")).to_be_visible()
    expect(sheet.locator("#memory-visit-forget-all-confirm").get_by_role("button", name="取消")).to_be_focused()
    assert _visit_writes(world) == []


@pytest.mark.frontend
def test_visit_sheet_turns_pages_without_asking_again_and_keeps_its_place(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """People, visits and the block list are pages of one sheet; each keeps its data, its open row and its scroll."""
    world = _visit_world()
    sheet = _open_visit_sheet(mock_page, running_server, seed_memory_file, world, 1240, 620)
    people = sheet.locator("#memory-visit-peers > li")
    visits = sheet.locator("#memory-visit-history .memory-visit-session")
    expect(people).to_have_count(3)
    expect(visits).to_have_count(16)
    expect(sheet.locator("#memory-visit-peers-note")).to_have_text("测试猫娘认识了 3 位")
    assert [item.text_content() for item in sheet.locator("[data-sheet-toc]").all()] == ["串过门的人3", "每场记录16+", "黑名单1"]
    assert sorted(call[1] for call in world["calls"]) == ["history", "memory/peers"]

    # One row: name, short code, how many nekos, last day. The full id is nowhere in the page.
    first = people.first
    expect(first.locator(".memory-visit-person")).to_contain_text("栗子")
    expect(first.locator(".memory-visit-code")).to_have_text("7Q2MXA")
    expect(first).to_contain_text("2 只猫娘")
    expect(first).to_contain_text("最近 2月8日")
    expect(people.nth(2)).to_contain_text("已拉黑")
    toggle = first.locator(".memory-visit-person")
    expect(toggle).to_have_attribute("aria-expanded", "false")
    toggle.click()
    expect(toggle).to_have_attribute("aria-expanded", "true")
    expect(toggle).to_be_focused()
    details = first.locator(".memory-visit-open")
    assert re.sub(r"\s+", "", details.locator(".memory-visit-figures").inner_text()) in ("6次串门14条记忆", "次串门6条记忆14")
    expect(details).to_contain_text("首次 1月2日")
    cats = details.locator(".memory-visit-cats dd")
    assert [re.sub(r"\s+", "", cat.inner_text()) for cat in cats.all()] == ["月见9条记忆最近2月8日", "小葵5条记忆最近1月20日"]
    # Opening another one folds the first.
    people.nth(2).locator(".memory-visit-person").click()
    expect(details).to_have_count(0)
    expect(people.nth(2).locator(".memory-visit-open")).to_contain_text("还没有记下对方的猫娘")
    toggle.click()

    _turn_sheet(mock_page, "visit", "sessions")
    expect(visits.first).to_be_visible()
    expect(people.first).to_be_hidden()
    months = sheet.locator("#memory-visit-history > .memory-visit-month")
    assert [month.locator("h5").inner_text() for month in months.all()] == ["二月", "一月"]
    expect(visits.first).to_contain_text("8日 21:10")
    expect(visits.first).to_contain_text("接待")
    expect(visits.nth(1).locator(".memory-visit-name")).to_have_text("对方猫娘")
    expect(visits.nth(1).locator(".memory-visit-code")).to_have_text("9PLA77")
    expect(visits.nth(1)).to_contain_text("做客")
    scroller = sheet.locator("[data-sheet-page='sessions'][data-sheet-scroll]")
    scroller.evaluate("node => node.scrollTo({ top: 260, behavior: 'instant' })")
    _turn_sheet(mock_page, "visit", "blocked")
    blocked = sheet.locator("#memory-visit-blocklist-list > li")
    expect(blocked).to_have_count(1)
    expect(blocked).to_contain_text("9PLA77")
    _turn_sheet(mock_page, "visit", "sessions")
    assert scroller.evaluate("node => node.scrollTop") == 260
    _turn_sheet(mock_page, "visit", "people")
    expect(details).to_be_visible()
    # None of that asked the server again; "refresh" does, for both lists.
    assert len(world["calls"]) == 2
    sheet.locator("[data-visit-refresh]:visible").click()
    _wait_until(mock_page, lambda: len(world["calls"]) == 4)
    assert sorted(call[1] for call in world["calls"]) == ["history", "history", "memory/peers", "memory/peers"]
    expect(details).to_be_visible()

    # "Load more" appends, and the keyboard goes on with the first new one.
    _turn_sheet(mock_page, "visit", "sessions")
    more = sheet.locator("#memory-visit-history-more")
    more.focus()
    more.press("Enter")
    expect(visits).to_have_count(17)
    expect(visits.nth(16).locator(".memory-visit-session-open")).to_be_focused()
    expect(more).to_be_hidden()
    expect(sheet.locator("#memory-visit-history-count")).to_have_text("17")
    assert world["calls"][-1] == ("GET", "history", "page-2")
    assert "full-id" not in mock_page.content()


@pytest.mark.frontend
def test_visit_sheet_asks_in_place_before_it_clears_or_blocks(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """Nothing is sent before the confirming button; "cancel" has the focus and gives it back."""
    world = _visit_world()
    sheet = _open_visit_sheet(mock_page, running_server, seed_memory_file, world)
    status = sheet.locator("#memory-visit-status")
    people = sheet.locator("#memory-visit-peers > li")
    first = people.first
    first.locator(".memory-visit-person").click()
    forget = first.get_by_role("button", name="清除这个人")
    block = first.get_by_role("button", name="拉黑")
    cancel = sheet.locator(".memory-sheet-confirm").get_by_role("button", name="取消")

    # Clear one person: the question stands in that person's row, under the name and the short code.
    forget.click()
    question = first.locator(".memory-sheet-confirm")
    expect(question).to_contain_text("让测试猫娘忘掉和栗子串过门的事？")
    expect(question).to_contain_text("其他角色记得的、栗子那边留着的、已存的对话和黑名单不动")
    expect(forget).to_have_count(0)
    expect(cancel).to_be_focused()
    cancel.press("Enter")
    expect(question).to_have_count(0)
    expect(forget).to_be_focused()
    # Escape takes the question back, not the sheet.
    forget.press("Enter")
    expect(cancel).to_be_focused()
    mock_page.keyboard.press("Escape")
    expect(question).to_have_count(0)
    expect(sheet).to_be_visible()
    expect(forget).to_be_focused()
    # The confirming button stands clear of the one that asked: a double click only asks.
    forget.dblclick()
    expect(question).to_be_visible()
    assert _visit_writes(world) == []

    # Block from the same row.
    cancel.click()
    block.click()
    expect(question).to_contain_text("拉黑栗子？")
    expect(question).to_contain_text("正在进行的串门会立刻结束")
    world["fail"]["contacts/block"] = [(503, {"code": "blocklist_unavailable"}), (200, {"ok": True, "ended": False})]
    question.get_by_role("button", name="确认拉黑").click()
    expect(status).to_have_text("黑名单暂时读写不了，请稍后重试")
    expect(status).to_have_class(re.compile(r"\bis-error\b"))
    expect(block).to_be_enabled()
    block.click()
    question.get_by_role("button", name="确认拉黑").click()
    expect(status).to_have_text("已拉黑，但正在进行的串门没能自动结束，请手动结束")
    assert _visit_writes(world) == [("POST", "contacts/block", {"peer_uid": "uid-chestnut-full-id", "blocked": True})] * 2

    # Lifting a block asks nothing, from the block list. Someone blocked elsewhere meanwhile takes the place of the row
    # that goes: the focus is on the contents then, and another Enter does not lift that one's block too.
    world["calls"].clear()
    world["peers"][1]["blocked"] = True
    _turn_sheet(mock_page, "visit", "blocked")
    blocked = sheet.locator("#memory-visit-blocklist-list > li")
    lift = blocked.get_by_role("button", name="解除拉黑")
    expect(blocked).to_contain_text("9PLA77")
    lift.press("Enter")
    expect(status).to_have_text("已解除拉黑")
    expect(blocked).to_have_count(1)
    expect(blocked).to_contain_text("夜班便利店")
    expect(_sheet_toc(mock_page, "visit", "blocked")).to_be_focused()
    mock_page.keyboard.press("Enter")
    mock_page.wait_for_timeout(150)
    lifted = [("POST", "contacts/block", {"peer_uid": "uid-nameless-full-id", "blocked": False})]
    assert _visit_writes(world) == lifted
    # what the focus is found again by tells the rows apart without spelling out the full id
    assert "full-id" not in mock_page.content()
    lift.press("Enter")
    expect(sheet.locator("[data-sheet-page='blocked'] h5")).to_have_text("没有拉黑谁")
    expect(_sheet_toc(mock_page, "visit", "blocked")).to_be_focused()
    assert _visit_writes(world) == [*lifted, ("POST", "contacts/block", {"peer_uid": "uid-shop-full-id", "blocked": False})]

    # Clear one person for real: while it runs every button that changes something is dead.
    _turn_sheet(mock_page, "visit", "people")
    world["calls"].clear()
    held = []
    mock_page.route("**/api/visit/memory/forget", lambda route: held.append(route))
    forget.click()
    question.get_by_role("button", name="确认清除").press("Enter")
    expect(status).to_have_text("处理中…")
    expect(forget).to_be_disabled()
    expect(block).to_be_disabled()
    expect(sheet.locator("#memory-visit-forget-all")).to_be_disabled()
    assert mock_page.evaluate("document.activeElement.id") == "memory-visit-panel"
    _wait_until(mock_page, lambda: held)
    assert _request_json(held[0]) == {"catgirl": "测试猫娘", "peer_uid": "uid-chestnut-full-id"}
    world["peers"] = world["peers"][1:]
    held[0].fulfill(json={"ok": True, "forgotten": 1})
    expect(status).to_have_text("已清除她对这个人的串门记忆（只清本机）")
    expect(status).to_have_class(re.compile(r"\bis-success\b"))
    expect(people).to_have_count(2)
    # The row is gone: the focus is on the next person, not on the page.
    expect(people.first.locator(".memory-visit-person")).to_be_focused()


@pytest.mark.frontend
@pytest.mark.parametrize(("what", "left"), [("one", 3), ("all", 3), ("everyone", 0)])
def test_visit_clear_that_comes_back_late_touches_only_the_list_it_was_about(
    mock_page: Page, running_server: str, seed_memory_file, what: str, left: int,
):
    """Another role is picked while the clearing is on its way, and her list cannot be read again afterwards."""
    world = _visit_world()
    _install_ready_memory_browser_routes(
        mock_page, seed_memory_file, recent_files=["recent_测试猫娘.json", "recent_另一位.json"], current_catgirl="测试猫娘",
    )
    _install_visit_routes(mock_page, world)
    mock_page.goto(f"{running_server}/memory_browser")
    expect(mock_page.locator("#memory-visit-trigger")).to_be_enabled(timeout=10000)
    _open_auxiliary_panel(mock_page, "visit")
    sheet = mock_page.locator("#memory-visit-panel")
    people = sheet.locator("#memory-visit-peers > li")
    expect(people).to_have_count(3)
    held: list = []
    mock_page.route("**/api/visit/memory/forget*", lambda route: held.append(route))
    if what == "one":
        people.first.locator(".memory-visit-person").click()
        people.first.get_by_role("button", name="清除这个人").click()
    else:
        sheet.locator("#memory-visit-forget-all").click()
        if what == "everyone":
            sheet.locator("#memory-visit-forget-all-confirm .nk-check").click()
    sheet.get_by_role("button", name="确认清除").click()
    _wait_until(mock_page, lambda: held)
    assert _request_json(held[0]).get("catgirl") == (None if what == "everyone" else "测试猫娘")

    mock_page.keyboard.press("Escape")
    expect(sheet).to_be_hidden()
    _open_role_list(mock_page)
    mock_page.locator("#memory-file-list .cat-btn", has_text="另一位").click()
    expect(mock_page.locator("#memory-compact-current-role-name")).to_have_text("另一位")
    _open_auxiliary_panel(mock_page, "visit")
    expect(people).to_have_count(3)
    asked = [call[1] for call in world["calls"]].count("memory/peers")
    world["fail"]["memory/peers"] = [(503, {"code": "unavailable"})]
    held[0].fulfill(json={"ok": True, "forgotten": 1})
    _wait_until(mock_page, lambda: [call[1] for call in world["calls"]].count("memory/peers") > asked)
    mock_page.wait_for_timeout(150)
    expect(people).to_have_count(left)


@pytest.mark.frontend
def test_visit_sheet_clears_everything_only_for_this_character_unless_told_otherwise(
    mock_page: Page, running_server: str, seed_memory_file,
):
    world = _visit_world()
    sheet = _open_visit_sheet(mock_page, running_server, seed_memory_file, world)
    clear_all = sheet.locator("#memory-visit-forget-all")
    pop = sheet.locator("#memory-visit-forget-all-confirm")
    only = pop.locator("#memory-visit-confirm-scope-checkbox")
    status = sheet.locator("#memory-visit-status")
    clear_all.click()
    expect(pop).to_contain_text("清除全部串门记忆？")
    expect(pop.locator(".nk-check")).to_contain_text("只清测试猫娘的")
    expect(pop.locator(".nk-check")).to_contain_text("不勾就清掉这台电脑上所有角色的")
    expect(only).to_be_checked()
    expect(pop.get_by_role("button", name="取消")).to_be_focused()
    # A click anywhere else folds it, without sending anything.
    sheet.locator(".memory-sheet-stage").click(position={"x": 500, "y": 600})
    expect(pop).to_be_hidden()
    expect(clear_all).to_have_attribute("aria-expanded", "false")
    expect(sheet).to_be_visible()
    assert _visit_writes(world) == []

    # A damaged clearing record blocks it: the way out appears next to that very failure, nowhere else.
    discard = sheet.locator("#memory-visit-discard-unreadable")
    expect(discard).to_be_hidden()
    world["fail"]["memory/forget_all"] = [(503, {"code": "forget_failed", "reason": "forget_record_unreadable", "retry": False})]
    clear_all.click()
    pop.get_by_role("button", name="确认清除").click()
    expect(status).to_contain_text("有一份损坏的清除记录挡住了清除")
    expect(discard).to_be_visible()
    assert discard.evaluate(
        "node => Math.abs(node.getBoundingClientRect().top - document.getElementById('memory-visit-status').getBoundingClientRect().top) < 40"
    )
    discard.click()
    question = sheet.locator("#memory-visit-discard-confirm")
    expect(question).to_contain_text("读不出的清除记录会挪进隔离目录，文件不删")
    expect(question.get_by_role("button", name="取消")).to_be_focused()
    assert [call[1] for call in _visit_writes(world)] == ["memory/forget_all"]
    question.get_by_role("button", name="确认丢弃").click()
    expect(status).to_have_text("已丢弃 2 份损坏的清除记录，可以重新清除了")
    expect(discard).to_be_hidden()
    assert _visit_writes(world)[-1] == ("POST", "memory/forget/discard_unreadable", {"confirm": True})

    # The check box starts ticked every time; unticked, the request names no character.
    clear_all.click()
    expect(only).to_be_checked()
    pop.locator(".nk-check").click()
    expect(only).not_to_be_checked()
    pop.get_by_role("button", name="确认清除").click()
    expect(status).to_have_text("已清除 3 人的串门记忆（只清本机）")
    sent = [call[2] for call in _visit_writes(world) if call[1] == "memory/forget_all"]
    assert sent == [{"catgirl": "测试猫娘"}, {}]
    # Nobody left: her line stands in the middle of the stage.
    blank = sheet.locator("#memory-visit-peers-empty")
    expect(blank.locator("h5")).to_have_text("还没有和别人串过门")
    expect(blank.locator(".nk-bubble")).to_have_text("等有人来敲门，我就把他们一个个记在这里")
    expect(sheet.locator("#memory-visit-peers-title")).to_be_hidden()


@pytest.mark.frontend
def test_visit_report_stays_quiet_until_its_row_is_reached_and_keeps_what_was_written(
    mock_page: Page, running_server: str, seed_memory_file,
):
    world = _visit_world()
    sheet = _open_visit_sheet(mock_page, running_server, seed_memory_file, world)
    _turn_sheet(mock_page, "visit", "sessions")
    rows = sheet.locator("#memory-visit-history .memory-visit-session")
    row = rows.nth(1)
    open_visit = row.locator(".memory-visit-session-open")
    flag = row.locator(".memory-visit-flag")
    mock_page.mouse.move(2, 2)
    expect(flag).to_have_css("opacity", "0")
    row.hover()
    expect(flag).to_have_css("opacity", "1")
    mock_page.mouse.move(2, 2)
    expect(flag).to_have_css("opacity", "0")
    # The keyboard finds it right after the row's own button.
    open_visit.focus()
    expect(flag).to_have_css("opacity", "1")
    mock_page.keyboard.press("Tab")
    expect(flag).to_be_focused()
    mock_page.keyboard.press("Enter")
    form = row.locator("form")
    expect(form).to_be_visible()
    expect(flag).to_have_attribute("aria-expanded", "true")
    expect(form.locator("input[type='checkbox']")).to_be_checked()
    expect(form.locator("textarea")).to_have_attribute("maxlength", "500")

    # A scroll outside the menu dismisses it. Finish the form entrance and
    # deliver the scroll event before the click opens the reason list.
    _settle_animations(form)
    trigger = form.locator(".nk-select")
    trigger.evaluate("""async button => {
        button.scrollIntoView({ block: 'center', behavior: 'instant' });
        await new Promise(resolve => requestAnimationFrame(resolve));
    }""")
    trigger.click()
    options = mock_page.locator(".nk-select__menu:not([inert]) .nk-select__option")
    expect(options).to_have_text(["骚扰", "色情或性骚扰", "侵犯隐私", "垃圾信息或广告", "其他"], use_inner_text=True)
    options.nth(3).click()
    form.locator("textarea").fill("一直在贴群二维码")
    form.locator(".nk-check").click()
    # Escape folds the form, keeps the sheet, and what was written is there when it opens again.
    form.locator("textarea").focus()
    mock_page.keyboard.press("Escape")
    expect(form).to_have_count(0)
    expect(sheet).to_be_visible()
    expect(flag).to_be_focused()
    mock_page.keyboard.press("Enter")
    expect(form.locator("textarea")).to_have_value("一直在贴群二维码")
    expect(form.locator(".nk-select")).to_contain_text("垃圾信息或广告")
    expect(form.locator("input[type='checkbox']")).not_to_be_checked()

    world["fail"]["report"] = [(500, {"code": "report_persist_failed"}), (202, {"queued": True})]
    submit = form.get_by_role("button", name="提交举报")
    submit.press("Enter")
    result = row.locator(".memory-visit-report-result")
    expect(result).to_have_text("举报没能保存到本机，请重试")
    expect(result).to_have_attribute("role", "alert")
    expect(form.locator("textarea")).to_have_value("一直在贴群二维码")
    expect(submit).to_be_focused()
    submit.press("Enter")
    expect(result).to_have_text("举报已记录，网络恢复后自动提交")
    expect(form).to_have_count(0)
    expect(open_visit).to_be_focused()
    assert _visit_writes(world) == [("POST", "report", {
        "visit_id": "visit-2", "reason": "spam", "note": "一直在贴群二维码", "include_transcript": False,
    })] * 2
    # A settled one says so all the time and cannot be pressed again.
    mock_page.mouse.move(2, 2)
    rows.first.locator(".memory-visit-session-open").focus()
    expect(flag).to_have_text("已排队")
    expect(flag).to_have_css("opacity", "1")
    expect(flag).to_be_disabled()

    # "Cancel" throws the draft away.
    other = rows.nth(2)
    other.hover()
    other.locator(".memory-visit-flag").click()
    other.locator("textarea").fill("写错了")
    other.get_by_role("button", name="取消").click()
    other.locator(".memory-visit-flag").click()
    expect(other.locator("textarea")).to_have_value("")


@pytest.mark.frontend
def test_visit_transcript_reads_line_by_line_and_returns_to_its_row(
    mock_page: Page, running_server: str, seed_memory_file,
):
    world = _visit_world()
    sheet = _open_visit_sheet(mock_page, running_server, seed_memory_file, world, 1240, 620)
    _turn_sheet(mock_page, "visit", "sessions")
    assert not any(call[1].startswith("details/") for call in world["calls"])
    rows = sheet.locator("#memory-visit-history .memory-visit-session")
    opener = rows.first.locator(".memory-visit-session-open")
    opener.focus()
    opener.press("Enter")
    expect(sheet.locator("#memory-visit-details-title")).to_have_text("栗子来做客")
    expect(sheet.locator("#memory-visit-details-back")).to_be_focused()
    # The contents still point at "visits"; the list itself is out of sight.
    expect(_sheet_toc(mock_page, "visit", "sessions")).to_have_attribute("aria-current", "true")
    expect(opener).to_be_hidden()
    facts = sheet.locator("#memory-visit-details-summary > *")
    expect(facts).to_have_count(4)
    assert facts.all_inner_texts() == ["2月8日 21:10", "聊了 18 分 47 秒", "扣掉 19 分钟免费时长", "语音 41 次"]
    expect(facts.nth(3)).to_have_attribute("title", "文字读入 48210、写出 3964，语音 41 次（2380 字）")
    # the same without a pointer: the keyboard reaches it, and it writes itself out
    usage = sheet.locator("#memory-visit-details-summary").get_by_role("button")
    usage.focus()
    for key, text, wide in (("Enter", "文字读入 48210、写出 3964，语音 41 次（2380 字）", "true"), ("Space", "语音 41 次", "false")):
        usage.press(key)
        expect(usage).to_have_text(text)
        expect(usage).to_have_attribute("aria-expanded", wide)

    lines = sheet.locator("#memory-visit-details-lines > .memory-visit-line")
    expect(lines).to_have_count(6)
    speakers = lines.locator(".memory-visit-line-speaker").all_inner_texts()
    assert speakers == ["我方猫娘", "栗子", "对方猫娘", "我方猫娘", "对方猫娘", "我"]
    ours = lines.evaluate_all("nodes => nodes.map(node => node.classList.contains('is-ours'))")
    assert ours == [True, False, False, True, False, True]
    # The nekos' lines are in her hand, the people's are not; markup in a line stays text.
    by_hand = lines.evaluate_all("nodes => nodes.map(node => node.querySelector('p').classList.contains('nk-voice'))")
    assert by_hand == [True, False, True, True, True, False]
    expect(lines.nth(1).locator(".memory-visit-line-body")).to_have_text("我作证，<b>冰箱里</b>还有三个")
    marks = lines.locator(".memory-visit-mark")
    expect(marks).to_have_count(3)
    differ = lines.nth(2)
    expect(differ.locator("p").first).to_have_text("鲑鱼的才有饭团的灵魂，我家那位每天早上都吃")
    expect(differ.locator(".memory-visit-line-flag")).to_have_text("双方记录不一致")
    # What the other side has: its words, who it says spoke when that differs too, and that it was cut
    expect(differ.locator(".memory-visit-mark")).to_contain_text("对方那边记的是 · 栗子")
    expect(differ.locator("q .memory-visit-line-body")).to_have_text("鲑鱼的才有饭团的灵魂")
    expect(differ.locator(".memory-visit-mark")).to_contain_text("被截断")
    expect(lines.nth(3).locator(".memory-visit-mark")).to_have_text("仅我方有记录 · 被截断")
    expect(lines.nth(4).locator(".memory-visit-mark")).to_have_text("仅对方有记录")

    # Next page, from its top; a page that cannot be read says so and can be asked for again.
    world["fail"]["details"] = [(404, {"code": "unknown_visit"})]
    pager_next = sheet.locator("#memory-visit-details-next")
    expect(sheet.locator("#memory-visit-details-page")).to_have_text("第 1 页")
    pager_next.scroll_into_view_if_needed()
    pager_next.click()
    expect(sheet.locator("#memory-visit-details-status")).to_have_text("服务器上找不到这一场（可能已过保留期）")
    sheet.locator("#memory-visit-details-retry").click()
    expect(lines).to_have_count(1)
    expect(lines).to_contain_text("下次带你看我们家的多肉")
    expect(sheet.locator("#memory-visit-details-page")).to_have_text("第 2 页")
    expect(pager_next).to_be_hidden()
    expect(facts.nth(3)).to_have_text("用量等本机记录上传后才看得到")
    assert sheet.locator("[data-sheet-page='session'][data-sheet-scroll]").evaluate("node => node.scrollTop") == 0
    assert [call[2] for call in world["calls"] if call[1] == "details/visit-3"] == ["", "lines-2", "lines-2"]

    # Looking at another page and coming back finds the same visit; its own entry leads back to the list.
    _turn_sheet(mock_page, "visit", "people")
    _turn_sheet(mock_page, "visit", "sessions")
    expect(lines).to_have_count(1)
    back = sheet.locator("#memory-visit-details-back")
    back.focus()
    back.press("Enter")
    expect(opener).to_be_focused()

    # Reporting from inside a visit
    opener.press("Enter")
    expect(lines).to_have_count(6)
    sheet.locator("#memory-visit-details-report .memory-visit-flag").click()
    sheet.locator("#memory-visit-details-form textarea").fill("在这里举报")
    submit = sheet.locator("#memory-visit-details-form").get_by_role("button", name="提交举报")
    result = sheet.locator("#memory-visit-details-form .memory-visit-report-result")
    # What comes of it draws the visit again: the usage numbers being read stay written out, with the keyboard on them.
    held: list = []
    mock_page.route("**/api/visit/report", lambda route: held.append(route), times=1)
    submit.click()
    _wait_until(mock_page, lambda: held)
    usage.focus()
    usage.press("Enter")
    held[0].fulfill(status=500, json={"code": "report_persist_failed"})
    expect(result).to_have_text("举报没能保存到本机，请重试")
    expect(usage).to_have_text("文字读入 48210、写出 3964，语音 41 次（2380 字）")
    expect(usage).to_have_attribute("aria-expanded", "true")
    expect(usage).to_be_focused()
    submit.click()
    expect(result).to_have_text("举报已提交")
    expect(sheet.locator("#memory-visit-details-report .memory-visit-flag")).to_have_text("已举报")
    expect(back).to_be_focused()
    # opened anew, a visit starts with the short form
    back.press("Enter")
    opener.press("Enter")
    expect(usage).to_have_text("语音 41 次")


@pytest.mark.frontend
def test_visit_transcript_goes_with_the_account_it_belongs_to(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """Signed out while one visit is open: it is put away with the list. A network failure leaves both standing."""
    world = _visit_world()
    sheet = _open_visit_sheet(mock_page, running_server, seed_memory_file, world)
    _turn_sheet(mock_page, "visit", "sessions")
    rows = sheet.locator("#memory-visit-history .memory-visit-session")
    lines = sheet.locator("#memory-visit-details-lines > .memory-visit-line")
    login = sheet.locator("#memory-visit-history-empty")
    rows.first.locator(".memory-visit-session-open").click()
    expect(lines).to_have_count(6)

    def refresh_from_another_page(status: int, code: str) -> None:
        _turn_sheet(mock_page, "visit", "people")
        world["fail"]["history"] = [(status, {"code": code})]
        with mock_page.expect_response("**/api/visit/history"):
            sheet.locator("[data-visit-refresh]:visible").click()
        mock_page.wait_for_timeout(100)
        _turn_sheet(mock_page, "visit", "sessions")

    refresh_from_another_page(503, "servers_unreachable")
    expect(lines.first).to_be_visible()
    refresh_from_another_page(409, "VISIT_LOGIN_REQUIRED")
    expect(login.locator("h5")).to_be_visible()
    expect(login.locator("h5")).to_have_text("登录社区账号，就能看每场记录")
    expect(lines.first).to_be_hidden()

    # The answer to the list comes while a visit is being opened from the rows that were still there: the visit closes,
    # its own answer is not drawn any more, and the keyboard goes on with the button that asks again.
    login.get_by_role("button", name="刷新").click()
    expect(rows).to_have_count(16)
    lists: list = []
    visits: list = []
    mock_page.route("**/api/visit/history**", lambda route: lists.append(route))
    mock_page.route("**/api/visit/details/**", lambda route: visits.append(route))
    sheet.locator("[data-visit-refresh]:visible").click()
    _wait_until(mock_page, lambda: lists)
    rows.nth(1).locator(".memory-visit-session-open").click()
    _wait_until(mock_page, lambda: visits)
    expect(sheet.locator("#memory-visit-details-back")).to_be_focused()
    lists.pop().fulfill(status=409, json={"code": "VISIT_LOGIN_REQUIRED"})
    expect(login.locator("h5")).to_have_text("登录社区账号，就能看每场记录")
    expect(login.get_by_role("button", name="刷新")).to_be_focused()
    visits.pop().fulfill(json=dict(world["details"][""], visit_id="visit-2"))
    mock_page.wait_for_timeout(150)
    expect(sheet.locator("#memory-visit-details-title")).to_be_hidden()
    expect(login.locator("h5")).to_be_visible()


@pytest.mark.frontend
def test_visit_sheet_says_what_went_wrong_and_keeps_what_it_already_has(
    mock_page: Page, running_server: str, seed_memory_file,
):
    world = _visit_world()
    # An expired token is fetched again once, without a word.
    world["fail"]["memory/peers"] = [(403, {"error_code": "csrf_validation_failed"}), (503, {"retry": True})]
    world["fail"]["history"] = [(409, {"code": "VISIT_LOGIN_REQUIRED"})]
    sheet = _open_visit_sheet(mock_page, running_server, seed_memory_file, world)
    people = sheet.locator("#memory-visit-peers > li")
    empty = sheet.locator("#memory-visit-peers-empty")
    expect(empty).to_contain_text("记忆服务暂时不可用（可能还在加载），请稍后重试")
    assert [call[1] for call in world["calls"]].count("memory/peers") == 2
    empty.get_by_role("button", name="重试").click()
    expect(people).to_have_count(3)
    expect(empty).to_be_hidden()

    _turn_sheet(mock_page, "visit", "sessions")
    login = sheet.locator("#memory-visit-history-empty")
    expect(login.locator("h5")).to_have_text("登录社区账号，就能看每场记录")
    login.get_by_role("button", name="刷新").click()
    expect(sheet.locator("#memory-visit-history .memory-visit-session")).to_have_count(16)

    # A refresh that fails keeps the list that is there and says so beside the title.
    _turn_sheet(mock_page, "visit", "people")
    world["fail"]["memory/peers"] = [(503, {"retry": True})]
    world["fail"]["history"] = [(503, {"code": "servers_unreachable"})]
    sheet.locator("[data-visit-refresh]:visible").click()
    note = sheet.locator("#memory-visit-peers-note")
    expect(note).to_have_text("记忆服务暂时不可用（可能还在加载），请稍后重试")
    expect(note).to_have_class(re.compile(r"\bis-error\b"))
    expect(people).to_have_count(3)
    _turn_sheet(mock_page, "visit", "sessions")
    expect(sheet.locator("#memory-visit-history-note")).to_have_text("暂时连不上串门服务器，请稍后重试")
    expect(sheet.locator("#memory-visit-history .memory-visit-session")).to_have_count(16)

    # The notes float up from the bottom of the contents; Escape folds them first, then the sheet.
    notes = sheet.locator("#memory-visit-notes")
    notes_button = sheet.get_by_role("button", name="说明")
    notes_button.click()
    expect(notes).to_be_visible()
    expect(notes.locator("li")).to_have_count(6)
    mock_page.keyboard.press("Escape")
    expect(notes).to_be_hidden()
    expect(notes_button).to_be_focused()
    expect(sheet).to_be_visible()
    mock_page.keyboard.press("Escape")
    expect(sheet).to_be_hidden()
    # Opened again it starts on the first page, with the lists asked for afresh.
    world["calls"].clear()
    _open_auxiliary_panel(mock_page, "visit")
    expect(_sheet_toc(mock_page, "visit", "people")).to_have_attribute("aria-current", "true")
    expect(people).to_have_count(3)
    assert sorted(call[1] for call in world["calls"]) == ["history", "memory/peers"]


def _habitual_panel(**changes) -> dict:
    """GET /api/memory/habitual_phrases: two phrases held back, one left alone, two allowed."""

    def entry(phrase, state, suppressed, sessions, **extra):
        return {"phrase": phrase, "normalized_phrase": phrase, "state": state, "suppressed": suppressed, "session_count": sessions,
                "day_count": sessions, "occurrence_count": sessions + 3, "last_seen_at": _visit_ts(2, 10), "review": {}, "excerpts": [], **extra}

    panel = {
        "success": True,
        "rules": {"min_sessions": 3, "session_gap_minutes": 30, "max_items": 8, "prompt_max_tokens": 160,
                  "refresh_interval_hours": 12, "max_age_days": 14},
        "switches": {"natural_expression": True, "review": True},
        "review": {"status": "ok"},
        "source": {"analyzed_reply_count": 400, "session_count": 37, "window_start_at": _visit_ts(1, 11), "window_end_at": _visit_ts(2, 10)},
        "computed_at": _visit_ts(2, 10, 23, 40), "next_refresh_at": _visit_ts(2, 11, 11, 40),
        "stale": False, "language_matches": True,
        "injected": ["我就知道你可以的", "老规矩"],
        "entries": [
            entry("燕麦拿铁", "kept", False, 14, review={"verdict": "topic", "reason": "每天都会提到的饮品"}),
            entry("我就知道你可以的", "habit", True, 11, review={"verdict": "habit", "reason": "成了固定的收尾句"},
                  excerpts=["太好了！我就知道你可以的。", "<i>测试过了</i>？我就知道你可以的"]),
            entry("老规矩", "forced", True, 5, review={"verdict": "normal", "reason": "两人约好的说法"}),
            entry("雨天配热茶刚刚好", "allowed", False, 3),
            entry("下雨天配热茶刚刚好呀", "allowed", False, 3),
        ],
        "overrides": {
            "allowed": [{"phrase": "雨天配热茶刚刚好", "normalized_phrase": "雨天配热茶刚刚好"}, {"phrase": "明早见", "normalized_phrase": "明早见"}],
            "forced": [{"phrase": "老规矩", "normalized_phrase": "老规矩"}],
        },
    }
    panel.update(changes)
    return panel


def _open_insights_sheet(page: Page, running_server: str, seed_memory_file, **routes):
    _install_ready_memory_browser_routes(page, seed_memory_file, **routes)
    page.set_viewport_size({"width": 1240, "height": 940})
    page.goto(f"{running_server}/memory_browser")
    expect(page.locator("#memory-file-list button.cat-btn[aria-current='true']")).to_have_count(1, timeout=10000)
    _open_auxiliary_panel(page, "insights")
    return page.locator("#memory-insights-panel")


@pytest.mark.frontend
def test_habitual_phrases_show_what_is_held_back_first_and_act_from_the_open_row(
    mock_page: Page, running_server: str, seed_memory_file,
):
    sent = []
    state = {"panel": _habitual_panel()}

    def override(route):
        body = _request_json(route)
        sent.append(body)
        panel = state["panel"]
        allowed = [item for item in panel["overrides"]["allowed"] if item["phrase"] != body["phrase"]]
        entries = []
        for item in panel["entries"]:
            if item["phrase"] == body["phrase"]:
                item = dict(item, **{
                    "allow": {"state": "allowed", "suppressed": False},
                    "suppress": {"state": "forced", "suppressed": True},
                    "clear": {"state": "kept", "suppressed": False},
                }[body["action"]])
            entries.append(item)
        if body["action"] == "allow":
            allowed.append({"phrase": body["phrase"], "normalized_phrase": body["phrase"]})
        state["panel"] = dict(panel, entries=entries, overrides=dict(panel["overrides"], allowed=allowed),
                              injected=[item["phrase"] for item in entries if item["suppressed"]])
        route.fulfill(json=state["panel"])

    mock_page.route("**/api/memory/habitual_phrases?**", lambda route: route.fulfill(json=state["panel"]))
    mock_page.route("**/api/memory/habitual_phrases/override", override)
    sheet = _open_insights_sheet(mock_page, running_server, seed_memory_file)
    status = sheet.locator("#memory-habitual-status")
    held = sheet.locator("#memory-habitual-list > li")
    kept = sheet.locator("#memory-habitual-kept-list > li")

    # The sentence on top and the small print are the server's numbers.
    expect(status.locator(".is-lead")).to_have_text("下一次聊天开头，会提醒她换个方式说这 2 条")
    expect(status).to_contain_text("2月10日 23:40 算过，下次约 2月11日 11:40")
    expect(status).to_contain_text("看了最近 400 条回复、37 次聊天")
    expect(status.locator("span[title]")).to_have_attribute("title", "统计范围：1月11日 至 2月10日")
    assert [item.text_content() for item in sheet.locator("[data-sheet-toc]").all()] == ["口癖压制2", "检查重复说法", "已放行3"]
    # Held back first, the ones left alone after them, the allowed ones on their own page.
    assert held.locator(".memory-sheet-phrase").all_inner_texts() == ["我就知道你可以的", "老规矩"]
    assert kept.locator(".memory-sheet-phrase").all_inner_texts() == ["燕麦拿铁"]
    expect(held.locator(".memory-habitual-paw")).to_have_count(2)
    expect(kept.locator(".memory-habitual-paw")).to_have_count(0)
    expect(kept.first).to_contain_text("话题内容")
    expect(held.nth(1)).to_contain_text("你强制压制")
    expect(held.first).to_contain_text("11 次聊天")
    # No action before a row is open.
    expect(sheet.locator("[data-habitual-action]:visible")).to_have_count(0)

    toggle = held.first.locator(".memory-habitual-row")
    toggle.click()
    expect(toggle).to_have_attribute("aria-expanded", "true")
    body = held.first.locator(".memory-habitual-open")
    expect(body).to_contain_text("11 次聊天 · 11 天 · 共 14 次 · 最近一次 2月10日")
    expect(body).to_contain_text("成了固定的收尾句")
    expect(held.first).to_contain_text("模型判为口癖")
    quotes = body.locator("q")
    expect(quotes).to_have_count(2)
    expect(quotes.nth(1)).to_have_text("<i>测试过了</i>？我就知道你可以的")
    assert quotes.locator("mark").all_inner_texts() == ["我就知道你可以的"] * 2
    assert body.get_by_role("button").all_inner_texts() == ["放行"]

    # "Suppress" belongs to an opened one that is left alone.
    kept.first.locator(".memory-habitual-row").click()
    expect(body).to_have_count(0)
    suppress = kept.first.get_by_role("button", name="强制压制")
    expect(suppress).to_be_visible()
    suppress.press("Enter")
    expect(held).to_have_count(3)
    expect(kept).to_have_count(0)
    expect(sheet.locator("#memory-habitual-kept-title")).to_be_hidden()
    expect(status.locator(".is-lead")).to_contain_text("这 3 条")
    moved = held.filter(has_text="燕麦拿铁")
    # It moved to the other group and is still the open one, with the focus on it.
    expect(moved.locator(".memory-habitual-row")).to_be_focused()
    assert moved.locator(".memory-sheet-acts").get_by_role("button").all_inner_texts() == ["放行", "撤销我的设置"]

    # Allowing one moves it to its own page, newest first; from there it can be taken back.
    praise = held.filter(has_text="我就知道你可以的")
    praise.locator(".memory-habitual-row").click()
    praise.get_by_role("button", name="放行").click()
    expect(held).to_have_count(2)
    _turn_sheet(mock_page, "insights", "allowed")
    allowed = sheet.locator("#memory-habitual-allowed-list > li")
    assert allowed.locator(".memory-sheet-phrase").all_inner_texts() == ["我就知道你可以的", "明早见", "雨天配热茶刚刚好", "下雨天配热茶刚刚好呀"]
    # The one that only contains an allowed phrase has nothing of its own to take back.
    expect(allowed.nth(3)).to_contain_text("包含放行的说法")
    expect(allowed.nth(3).get_by_role("button")).to_have_count(0)
    restore = allowed.first.get_by_role("button", name="恢复压制")
    restore.press("Enter")
    expect(allowed).to_have_count(3)
    expect(allowed.first.get_by_role("button", name="恢复压制")).to_be_focused()
    assert [(item["character_name"], item["phrase"], item["action"]) for item in sent] == [
        ("测试猫娘", "燕麦拿铁", "suppress"), ("测试猫娘", "我就知道你可以的", "allow"), ("测试猫娘", "我就知道你可以的", "clear"),
    ]

    # The rules float up from the bottom of the contents, with the server's numbers in them.
    sheet.get_by_role("button", name="压制规则说明").click()
    rules = sheet.locator("#memory-habitual-logic-list > li")
    expect(rules).to_have_count(6)
    expect(rules.nth(1)).to_contain_text("至少 3 次不同的聊天")
    expect(rules.nth(4)).to_contain_text("每次最多压制 8 条，大约每 12 小时")


@pytest.mark.frontend
def test_habitual_phrases_recompute_and_failures_keep_the_list(
    mock_page: Page, running_server: str, seed_memory_file,
):
    loads = []
    answers = {"load": [(503, {"success": False})], "recompute": [(409, {"success": False}), (503, {"success": False})]}
    held = []

    def load(route):
        loads.append(route.request.url)
        status, body = answers["load"].pop(0) if answers["load"] else (200, _habitual_panel())
        route.fulfill(status=status, json=body)

    mock_page.route("**/api/memory/habitual_phrases?**", load)
    mock_page.route("**/api/memory/habitual_phrases/recompute", lambda route: held.append(route))
    sheet = _open_insights_sheet(mock_page, running_server, seed_memory_file)
    status = sheet.locator("#memory-habitual-status")
    rows = sheet.locator("#memory-habitual-list > li")
    retry = sheet.locator("#memory-habitual-retry")
    recompute = sheet.locator("#memory-habitual-recompute")

    # It could not be read: that is the sentence on top, and it can be asked for again.
    expect(status.locator(".is-lead.is-error")).to_have_text("口癖没读出来，请稍后再试")
    _turn_sheet(mock_page, "insights", "allowed")
    expect(sheet.locator("#memory-habitual-allowed-hint")).to_have_text("口癖没读出来，请稍后再试")
    _turn_sheet(mock_page, "insights", "habits")
    # While a recompute is on its way it cannot be asked for: a read in between would leave every button dead.
    recompute.press("Enter")
    _wait_until(mock_page, lambda: held)
    expect(retry).to_be_disabled()
    held.pop().fulfill(status=409, json={"success": False})
    expect(recompute).to_be_enabled()
    retry.click()
    expect(rows).to_have_count(2)
    expect(retry).to_be_hidden()
    expect(recompute).to_be_enabled()

    # Opened again: the list stays while it is read again, and stays when that fails.
    mock_page.keyboard.press("Escape")
    answers["load"].append((503, {"success": False}))
    _open_auxiliary_panel(mock_page, "insights")
    expect(status.locator(".is-error")).to_have_text("口癖没读出来，请稍后再试")
    expect(rows).to_have_count(2)
    assert len(loads) == 3

    for expected, code in (("已经在算了，请稍等", 409), ("没算成，请稍后再试", 503)):
        recompute.focus()
        recompute.press("Enter")
        expect(status).to_contain_text("正在重新计算，可能要一两分钟…")
        expect(recompute).to_be_disabled()
        _wait_until(mock_page, lambda: held)
        held.pop().fulfill(status=code, json={"success": False})
        expect(status).to_contain_text(expected)
        expect(rows).to_have_count(2)
        expect(recompute).to_be_enabled()
        expect(recompute).to_be_focused()
    recompute.press("Enter")
    _wait_until(mock_page, lambda: held)
    assert _request_json(held[0])["character_name"] == "测试猫娘"
    held.pop().fulfill(json=_habitual_panel(stale=True, switches={"natural_expression": True, "review": False}))
    expect(status.locator(".is-lead.is-warning")).to_have_text("这份列表超过 14 天没更新，现在不会提醒她")
    expect(status).to_contain_text("「强力记忆模式」关着")


@pytest.mark.frontend
def test_picking_a_character_in_the_sheet_asks_about_unsaved_changes_first(
    mock_page: Page, running_server: str, seed_memory_file,
):
    mock_page.route("**/api/memory/habitual_phrases?**", lambda route: route.fulfill(json=_habitual_panel()))
    mock_page.route("**/api/memory/insight_characters", lambda route: route.fulfill(json={"characters": ["测试猫娘", "只有历史的猫娘"]}))
    sheet = _open_insights_sheet(mock_page, running_server, seed_memory_file, recent_files=["recent_测试猫娘.json", "recent_备用猫娘.json"])
    character = _insights_select(mock_page, "memory-insights-character-select")
    mock_page.keyboard.press("Escape")
    mock_page.locator("#memory-tab-recent").click()
    mock_page.locator("#clear-memory-btn").click()
    expect(mock_page.locator("#memory-unsaved-status")).to_be_visible()
    # The save bar resizes the scroll area. The shared select closes on any outside scroll.
    _settle_animations(mock_page.locator("#memory-save-bar"))
    _open_auxiliary_panel(mock_page, "insights")

    # Someone without a conversation file is only looked at here: the page keeps its character and its draft.
    _pick_insights_option(mock_page, "memory-insights-character-select", "只有历史的猫娘")
    expect(character).to_contain_text("只有历史的猫娘")
    expect(mock_page.locator("#memory-compact-current-role-name")).to_have_text("测试猫娘")
    expect(mock_page.locator("#memory-unsaved-switch-dialog")).to_be_hidden()

    _pick_insights_option(mock_page, "memory-insights-character-select", "备用猫娘")
    ask = mock_page.locator("#memory-unsaved-switch-dialog")
    expect(ask).to_be_visible()
    # The question is the top layer: its buttons can be clicked, and Escape answers it, not the sheet.
    assert ask.locator("#memory-unsaved-switch-cancel").evaluate(
        "node => { const box = node.getBoundingClientRect(); return node.contains(document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2)); }"
    )
    expect(ask.locator("#memory-unsaved-switch-cancel")).to_be_focused()
    mock_page.keyboard.press("Escape")
    expect(ask).to_be_hidden()
    expect(sheet).to_be_visible()
    expect(mock_page.locator("#memory-compact-current-role-name")).to_have_text("测试猫娘")
    expect(character).to_contain_text("只有历史的猫娘")
    _pick_insights_option(mock_page, "memory-insights-character-select", "备用猫娘")
    ask.locator("#memory-unsaved-switch-discard").click()
    expect(mock_page.locator("#memory-compact-current-role-name")).to_have_text("备用猫娘")
    expect(character).to_contain_text("备用猫娘")


@pytest.mark.frontend
def test_memory_sheets_follow_the_interface_language(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """Everything the scripts wrote is written again, the options of the worn selects included."""
    world = _visit_world()
    mock_page.route("**/api/memory/habitual_phrases?**", lambda route: route.fulfill(json=_habitual_panel()))
    sheet = _open_visit_sheet(mock_page, running_server, seed_memory_file, world)
    sheet.locator("#memory-visit-peers .memory-visit-person").first.click()
    sheet.get_by_role("button", name="清除这个人").click()
    switch = "(locale) => window.i18next.changeLanguage(locale)"
    mock_page.evaluate(switch, "en")
    expect(sheet.locator("#memory-visit-peers-note")).to_have_text("People 测试猫娘 has met: 3")
    expect(sheet.locator(".memory-sheet-confirm")).to_contain_text("Have 测试猫娘 forget the visits with 栗子?")
    expect(sheet.locator("#memory-visit-history .memory-visit-month h5").first).to_have_text("February")
    mock_page.keyboard.press("Escape")
    mock_page.keyboard.press("Escape")
    _open_auxiliary_panel(mock_page, "insights")
    insights = mock_page.locator("#memory-insights-panel")
    expect(insights.locator("#memory-habitual-status .is-lead")).to_have_text("The next chat will open by asking her to rephrase these: 2")
    _turn_sheet(mock_page, "insights", "check")
    expect(_insights_select(mock_page, "memory-insights-limit")).to_contain_text("Latest 100")
    # Nothing checked yet: the language to check follows the interface.
    expect(_insights_select(mock_page, "memory-insights-language")).to_contain_text("English")
    expect(insights.locator("#memory-insights-analyze")).to_have_text("Check")
    mock_page.evaluate(switch, "zh-CN")
    expect(_insights_select(mock_page, "memory-insights-limit")).to_contain_text("最近 100 条")
    expect(_insights_select(mock_page, "memory-insights-language")).to_contain_text("简体中文")


@pytest.mark.frontend
def test_language_to_check_follows_the_interface_when_the_texts_load_before_the_page_is_ready(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """The page waits for the storage state before it listens for ``localechange``; the first one may be gone by then."""
    held = []
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.add_init_script("window.localStorage.setItem('i18nextLng', 'en')")
    mock_page.route("**/api/memory/habitual_phrases?**", lambda route: route.fulfill(json=_habitual_panel()))
    mock_page.route("**/api/storage/location/bootstrap", lambda route: held.append(route))
    mock_page.goto(f"{running_server}/memory_browser")
    expect(mock_page.locator("#memory-insights-panel-title")).to_have_text("Repeated expressions")
    _wait_until(mock_page, lambda: held)
    for route in held:
        route.fallback()
    mock_page.unroute("**/api/storage/location/bootstrap")
    expect(mock_page.locator("#memory-file-list button.cat-btn[aria-current='true']")).to_have_count(1, timeout=10000)
    _open_auxiliary_panel(mock_page, "insights")
    _turn_sheet(mock_page, "insights", "check")
    expect(_insights_select(mock_page, "memory-insights-language")).to_contain_text("English")


@pytest.mark.frontend
def test_memory_sheet_contents_wrap_long_names_without_touching_the_counts(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """Russian and Spanish names are too long for the left column: they wrap, whole, and the number stays beside them."""
    world = _visit_world()
    mock_page.emulate_media(reduced_motion="reduce")
    mock_page.route("**/api/memory/habitual_phrases?**", lambda route: route.fulfill(json=_habitual_panel()))
    sheet = _open_visit_sheet(mock_page, running_server, seed_memory_file, world)
    expect(sheet.locator("#memory-visit-peers > li")).to_have_count(3)
    probe = """
        (panelId) => {
            const panel = document.getElementById(panelId);
            const rail = panel.querySelector('.memory-sheet-rail').getBoundingClientRect();
            return Array.from(panel.querySelectorAll('[data-sheet-toc]')).map(item => {
                const name = item.querySelector('.memory-sheet-toc-name');
                const count = item.querySelector('.memory-sheet-toc-count');
                const lines = Array.from(name.getClientRects());
                const last = lines[lines.length - 1];
                const number = count.getBoundingClientRect();
                const box = item.getBoundingClientRect();
                return {
                    inside: lines.every(line => line.right <= rail.right - 8 && line.top >= box.top && line.bottom <= box.bottom),
                    // the number follows the last word, on its line
                    beside: !count.textContent || (number.left >= last.right && number.left - last.right <= 16
                        && number.right <= rail.right && number.top < last.bottom && number.bottom > last.top),
                };
            });
        }
    """
    for locale in ("ru", "es"):
        mock_page.evaluate("(locale) => window.i18next.changeLanguage(locale)", locale)
        mock_page.wait_for_function("(locale) => document.documentElement.lang === locale", arg=locale)
        mock_page.evaluate("document.fonts.ready")
        for item in mock_page.evaluate(probe, "memory-visit-panel"):
            assert item == {"inside": True, "beside": True}, locale
        # a long name on the one button down there wraps too; its corners leave the two lines alone
        button = sheet.locator("#memory-visit-forget-all")
        assert button.evaluate(
            "node => { const text = document.createRange(); text.selectNodeContents(node);"
            " const word = text.getBoundingClientRect(), box = node.getBoundingClientRect();"
            " return word.top - box.top >= 4 && box.bottom - word.bottom >= 4 && word.right <= box.right - 12; }"
        ), locale
    mock_page.keyboard.press("Escape")
    _open_auxiliary_panel(mock_page, "insights")
    for item in mock_page.evaluate(probe, "memory-insights-panel"):
        assert item == {"inside": True, "beside": True}


@pytest.mark.frontend
@pytest.mark.parametrize(
    ("width", "role_panel_initially_open"),
    [(1280, False), (840, False), (720, False)],
)
def test_memory_browser_tutorial_frames_current_surfaces_and_restores_panels(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
    width: int,
    role_panel_initially_open: bool,
):
    _install_ready_memory_browser_routes(
        mock_page,
        seed_memory_file,
        tutorial_seen=False,
    )
    mock_page.add_init_script(
        """
        window.localStorage.removeItem('neko_tutorial_memory_browser');
        window.localStorage.removeItem('neko_tutorial_memory_browser_manual_intent');
        window.localStorage.removeItem('neko_yui_guide_handoff_token');
        """
    )
    mock_page.set_viewport_size({"width": width, "height": 640})
    mock_page.goto(f"{running_server}/memory_browser")
    expect(mock_page.locator("#memory-file-list .cat-btn[aria-current='true']")).to_have_count(
        1,
        timeout=10000,
    )

    role_panel = mock_page.locator("#memory-role-panel")
    settings_panel = mock_page.locator("#memory-settings-panel")
    expect(settings_panel).to_be_hidden()

    highlight = mock_page.locator(".driver-highlight")
    title = mock_page.locator(".driver-popover-title")
    expect(highlight).to_be_visible(timeout=10000)

    def assert_highlight_matches(selector: str) -> None:
        mock_page.wait_for_function(
            """
            selector => {
                const target = document.querySelector(selector);
                const frame = document.querySelector('.driver-highlight');
                const popover = document.querySelector('.driver-popover');
                if (!target || !frame || !popover) return false;
                const targetRect = target.getBoundingClientRect();
                const frameRect = frame.getBoundingClientRect();
                const popoverRect = popover.getBoundingClientRect();
                const frameStyle = getComputedStyle(frame);
                const horizontalBorder = parseFloat(frameStyle.borderLeftWidth)
                    + parseFloat(frameStyle.borderRightWidth);
                const verticalBorder = parseFloat(frameStyle.borderTopWidth)
                    + parseFloat(frameStyle.borderBottomWidth);
                const padding = 8;
                // The page wears the style library, which sizes every box by its border: the frame's
                // own border sits inside the padded box instead of being added around it.
                const borderInside = frameStyle.boxSizing === 'border-box';
                const extraWidth = borderInside ? 0 : horizontalBorder;
                const extraHeight = borderInside ? 0 : verticalBorder;
                return Math.abs(frameRect.left - (targetRect.left - padding)) <= 3
                    && Math.abs(frameRect.top - (targetRect.top - padding)) <= 3
                    && Math.abs(frameRect.width - (targetRect.width + padding * 2 + extraWidth)) <= 4
                    && Math.abs(frameRect.height - (targetRect.height + padding * 2 + extraHeight)) <= 4
                    && popoverRect.left >= 8
                    && popoverRect.top >= 8
                    && popoverRect.right <= window.innerWidth - 8
                    && popoverRect.bottom <= window.innerHeight - 8;
            }
            """,
            arg=selector,
            timeout=5000,
        )

    expect(title).to_have_text("角色记忆库")
    expect(role_panel).to_be_visible()
    # The role list is a popup at every width: the tutorial opens it and frames the popup itself.
    _settle_animations(role_panel)
    assert_highlight_matches("#memory-role-panel")

    mock_page.locator(".driver-next").click()
    expect(title).to_have_text("浏览与校对记忆")
    expect(role_panel).to_be_visible()
    assert_highlight_matches(".editor")

    mock_page.locator(".driver-next").click()
    expect(title).to_have_text("功能区")
    expect(role_panel).to_be_visible()
    assert_highlight_matches(".memory-global-actions")

    mock_page.locator(".driver-finish").click()
    expect(highlight).to_be_hidden()
    expect(settings_panel).to_be_hidden()
    if role_panel_initially_open:
        expect(role_panel).to_be_visible()
    else:
        expect(role_panel).to_be_hidden()


@pytest.mark.frontend
def test_memory_browser_export_logs_desktop_flow_is_deduplicated_and_localized(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.add_init_script(
        """
        window.__exportLogCalls = [];
        window.__exportLogResolvers = [];
        window.nekoHost = {
            exportLogs: (...args) => {
                window.__exportLogCalls.push(args);
                return new Promise(resolve => window.__exportLogResolvers.push(resolve));
            },
        };
        """
    )
    mock_page.goto(f"{running_server}/memory_browser")
    trigger = mock_page.locator("#memory-export-logs-trigger")
    status = mock_page.locator("#memory-export-logs-status")
    expect(trigger).to_be_visible()
    expect(trigger).to_be_enabled()
    expect(status).to_have_attribute("role", "status")
    expect(status).to_have_attribute("aria-live", "polite")
    # The Steam language probe completes asynchronously. Wait for the localized
    # control before asserting the localized status values below.
    expect(trigger).to_have_text("导出日志")
    mock_page.wait_for_function("typeof window.t === 'function'", timeout=10000)
    assert mock_page.evaluate("window.t && window.t('memory.exportLogsPending')") == "正在准备日志…"

    trigger.click()
    trigger.evaluate("button => button.click()")
    expect(trigger).to_be_disabled()
    expect(status).to_have_text("正在准备日志…")
    expect(trigger).to_have_text("导出中…")
    expect(trigger).to_have_attribute("data-export-state", "pending")
    assert mock_page.evaluate("window.__exportLogCalls") == [[]]

    mock_page.evaluate("window.__exportLogResolvers.shift()({ ok: true, cancelled: true })")
    expect(trigger).to_be_enabled()
    expect(status).to_be_empty()
    expect(trigger).to_have_text("导出日志")

    outcomes = [
        ({"ok": False, "code": "EXPORT_PACKAGE_FAILED"}, "日志打包失败，请重试", "error", "导出失败"),
        ({"ok": False, "code": "EXPORT_WRITE_FAILED"}, "无法保存到所选位置，请更换位置后重试", "error", "导出失败"),
        ({"ok": True, "cancelled": False, "empty": True}, "未找到日志，已导出诊断说明", "success", "已导出"),
        ({"ok": True, "cancelled": False, "empty": False}, "日志已导出", "success", "已导出"),
    ]
    for result, expected_text, expected_state, expected_label in outcomes:
        trigger.click()
        expect(trigger).to_be_disabled()
        mock_page.evaluate(
            "result => window.__exportLogResolvers.shift()(result)",
            result,
        )
        expect(trigger).to_be_enabled()
        expect(status).to_have_text(expected_text)
        expect(trigger).to_have_attribute("data-export-state", expected_state)
        expect(trigger).to_have_text(expected_label)
        expect(trigger).to_have_attribute("title", expected_text)

    assert mock_page.evaluate("window.__exportLogCalls.every(args => args.length === 0)")
    expect(status).to_be_empty(timeout=4000)
    expect(trigger).to_have_attribute("data-export-state", "")
    expect(trigger).to_have_text("导出日志")


@pytest.mark.frontend
def test_memory_browser_export_logs_without_host_stays_visible_and_has_no_http_fallback(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    requested_urls: list[str] = []
    mock_page.on("request", lambda request: requested_urls.append(request.url))
    mock_page.goto(f"{running_server}/memory_browser")

    trigger = mock_page.locator("#memory-export-logs-trigger")
    expect(trigger).to_be_visible()
    expect(trigger).to_be_disabled()
    expect(trigger).to_have_attribute("title", "仅桌面版可导出本机日志")
    expect(trigger).to_have_attribute("aria-label", "导出日志（仅桌面版可用）")
    trigger.evaluate("button => button.click()")

    assert not any("export" in url.lower() and "log" in url.lower() for url in requested_urls)
    assert mock_page.evaluate("document.querySelector('a[download]') === null")


@pytest.mark.frontend
@pytest.mark.parametrize(
    ("width", "height"),
    [(1280, 720), (840, 600), (839, 600), (720, 560)],
)
def test_memory_browser_export_logs_header_fits_and_keyboard_focus_is_visible(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
    width: int,
    height: int,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.add_init_script(
        "window.nekoHost = { exportLogs: async () => ({ ok: true, cancelled: false, empty: false }) }"
    )
    mock_page.set_viewport_size({"width": width, "height": height})
    mock_page.goto(f"{running_server}/memory_browser")

    # The tool bar and the standing tip bar are gone. The page wears the standalone-page shell: the four
    # text entries sit in its header, one bar under it holds her, the four tabs and "manage"; the one
    # tip that is about recent chats is the hint of the refresh button on the recent tab.
    expect(mock_page.locator(".memory-utility-bar")).to_have_count(0)
    expect(mock_page.locator(".tips-container")).to_have_count(0)
    expect(mock_page.locator("body.nk.nk-standalone-page.memory-browser-page")).to_have_count(1)
    header = mock_page.locator(".container-header.nk-page-header")
    expect(header).to_have_count(1)
    expect(header.locator(".nk-page-header__title")).to_have_text("记忆浏览")
    expect(header.locator(".memory-global-actions")).to_have_count(1)
    expect(header.locator(".memory-global-actions #memory-export-logs-status")).to_have_count(1)
    expect(mock_page.locator("#memory-panel-recent .memory-recent-hints")).to_have_count(0)
    expect(mock_page.locator("#memory-recent-refresh")).to_have_attribute("data-i18n-title", "memory.recentRefreshHint")

    expect(mock_page.locator("#memory-compact-current-role-name")).to_have_text("测试猫娘")

    result = mock_page.evaluate(
        """
        () => {
            const header = document.querySelector('.container-header');
            const actions = document.querySelector('.memory-global-actions');
            const title = document.querySelector('.nk-page-header__title');
            const controls = document.querySelector('.neko-window-controls');
            const headerRect = header.getBoundingClientRect();
            const actionRect = actions.getBoundingClientRect();
            const titleRect = title.getBoundingClientRect();
            const controlsRect = controls.getBoundingClientRect();
            const buttons = Array.from(actions.querySelectorAll('.memory-header-action'));
            const sizes = buttons.map(button => {
                const rect = button.getBoundingClientRect();
                return [Math.round(rect.width), Math.round(rect.height)];
            });
            return {
                headerOnTop: Math.round(headerRect.top) === 0 && Math.round(headerRect.height) === 58,
                actionsSingleRow: Math.round(actionRect.height) <= 32,
                actionsAreFourTextButtons: sizes.length === 4
                    && sizes.every(size => size[1] === 32)
                    && buttons.every(button => {
                        const style = getComputedStyle(button);
                        return style.backgroundColor === 'rgba(0, 0, 0, 0)'
                            && style.borderTopColor === 'rgba(0, 0, 0, 0)'
                            && style.boxShadow === 'none';
                    }),
                actionsInsideHeader: actionRect.top >= headerRect.top && actionRect.bottom <= headerRect.bottom,
                titleClearOfActions: titleRect.right <= actionRect.left,
                actionsBeforeWindowControls: buttons.every(button => {
                    const rect = button.getBoundingClientRect();
                    return rect.left >= titleRect.right && rect.right <= controlsRect.left;
                }) && controlsRect.right <= window.innerWidth,
                labelsFit: buttons.every(button => {
                    const label = button.querySelector('span');
                    const buttonRect = button.getBoundingClientRect();
                    const labelRect = label.getBoundingClientRect();
                    return labelRect.left >= buttonRect.left && labelRect.right <= buttonRect.right;
                }),
                noHeaderOverflow: header.scrollWidth <= header.clientWidth,
                pageOwnsNoGround:
                    getComputedStyle(document.querySelector('.container')).backgroundColor === 'rgba(0, 0, 0, 0)'
                    && getComputedStyle(document.querySelector('.container-content')).backgroundColor === 'rgba(0, 0, 0, 0)',
                floatingScrollbar: document.documentElement.getAttribute('data-nk-scrollbar'),
                noPageOverflow: document.documentElement.scrollWidth <= document.documentElement.clientWidth,
                pageMinWidth: getComputedStyle(document.documentElement).minWidth,
            };
        }
        """
    )
    assert result == {
        "headerOnTop": True,
        "actionsSingleRow": True,
        "actionsAreFourTextButtons": True,
        "actionsInsideHeader": True,
        "titleClearOfActions": True,
        "actionsBeforeWindowControls": True,
        "labelsFit": True,
        "noHeaderOverflow": True,
        "pageOwnsNoGround": True,
        "floatingScrollbar": "float",
        "noPageOverflow": True,
        "pageMinWidth": "720px",
    }

    # Her name is the button that opens the role list, at every width.
    role_trigger = mock_page.locator("#memory-role-panel-trigger")
    expect(role_trigger).to_be_visible()
    expect(role_trigger).to_have_text("测试猫娘", use_inner_text=True)
    expect(role_trigger).to_have_attribute("aria-label", "角色列表 · 测试猫娘")
    expect(role_trigger).not_to_have_attribute("title", re.compile(r".+"))
    expect(role_trigger.locator(".memory-her-caret")).to_be_visible()
    expect(mock_page.locator("body.memory-browser-page")).to_have_attribute("data-memory-layout", "compact")
    expect(role_trigger).to_have_attribute("aria-expanded", "false")
    expect(mock_page.locator("#memory-role-sidebar")).to_be_hidden()

    # Colours come from the style library and follow the theme; none is written into the page.
    def ink() -> dict:
        # Colours ease over when the theme flips; wait until both have arrived.
        return mock_page.wait_for_function(
            """
            () => {
                const token = (host, name) => {
                    const probe = document.createElement('span');
                    probe.style.color = `var(${name})`;
                    host.appendChild(probe);
                    const color = getComputedStyle(probe).color;
                    probe.remove();
                    return color;
                };
                const actions = document.querySelector('.memory-global-actions');
                const column = document.getElementById('memory-bar');
                const name = document.getElementById('memory-compact-current-role-name');
                const action = document.getElementById('memory-settings-trigger');
                const state = {
                    name: getComputedStyle(name).color,
                    action: getComputedStyle(action).color,
                };
                return state.name === token(column, '--nk-ink') && state.action === token(actions, '--nk-ink-2')
                    ? state
                    : null;
            }
            """,
            timeout=5000,
        ).json_value()

    day = ink()
    mock_page.evaluate("document.documentElement.setAttribute('data-theme', 'dark')")
    night = ink()
    mock_page.evaluate("document.documentElement.removeAttribute('data-theme')")
    assert day["name"] != night["name"] and day["action"] != night["action"]
    ink()

    expect(role_trigger).to_have_css("background-color", "rgba(0, 0, 0, 0)")
    expect(role_trigger).to_have_css("box-shadow", "none")
    role_trigger.hover()
    expect(role_trigger).not_to_have_css("background-color", "rgba(0, 0, 0, 0)")
    mock_page.mouse.move(width // 2, height - 4)

    # Check the horizontal bar below the orbit height threshold as well.
    if mock_page.locator(".memory-wave").is_visible():
        _assert_memory_layout(mock_page, "row")
        mock_page.set_viewport_size({"width": width, "height": 640})
    # Under the header: her (round face, name, caret) at the left end, the four tabs, "manage" at the
    # right end. Below 1080 wide the tabs drop to a second row and "manage" stays where it was.
    bar_on_one_row = width >= 1080
    bar = mock_page.evaluate(
        """
        () => {
            const rect = selector => document.querySelector(selector).getBoundingClientRect();
            const header = rect('.container-header');
            const bar = rect('#memory-bar');
            const who = rect('#memory-role-panel-trigger');
            const tabs = rect('#memory-view-tabs');
            const manage = rect('#memory-manage-trigger');
            const face = rect('#memory-her-face');
            const editor = rect('.editor');
            const folded = tabs.top >= who.bottom - 1;
            return {
                barBelowHeader: Math.abs(bar.top - header.bottom) <= 1,
                panelsFillTheRest: Math.abs(editor.top - bar.bottom) <= 1
                    && Math.abs(window.innerHeight - editor.bottom) <= 1
                    && Math.round(editor.left) === 0 && Math.round(editor.right) === window.innerWidth,
                folded,
                herAtTheStart: Math.round(who.left - bar.left),
                manageAtTheEnd: Math.round(bar.right - manage.right),
                manageOnFirstRow: manage.top < who.bottom && manage.bottom > who.top,
                nothingOverlaps: folded
                    ? who.right <= manage.left
                    : who.right <= tabs.left && tabs.right <= manage.left,
                tabsRestOnBarLine: Math.round(bar.bottom - tabs.bottom),
                face: [
                    Math.round(face.width),
                    Math.round(face.height),
                    getComputedStyle(document.getElementById('memory-her-face')).borderTopLeftRadius,
                ],
                nameFontSize: getComputedStyle(document.getElementById('memory-compact-current-role-name')).fontSize,
                manageIsSecondary: document.getElementById('memory-manage-trigger').classList.contains('nk-btn--secondary'),
                tabsInBar: document.getElementById('memory-view-tabs').parentElement.id,
                leftColumnGone: document.getElementById('memory-her-col') === null
                    && document.getElementById('memory-page-nav') === null,
                noBarOverflow: document.getElementById('memory-bar').scrollWidth
                    <= document.getElementById('memory-bar').clientWidth,
            };
        }
        """
    )
    assert bar == {
        "barBelowHeader": True,
        "panelsFillTheRest": True,
        "folded": not bar_on_one_row,
        "herAtTheStart": 32 if bar_on_one_row else 24,
        "manageAtTheEnd": 32 if bar_on_one_row else 24,
        "manageOnFirstRow": True,
        "nothingOverlaps": True,
        "tabsRestOnBarLine": 1,
        "face": [36, 36, "50%"],
        "nameFontSize": "17px",
        "manageIsSecondary": True,
        "tabsInBar": "memory-bar",
        "leftColumnGone": True,
        "noBarOverflow": True,
    }
    # Her face comes from one replaceable function; without a card face the round frame shows the
    # star mark instead of a broken image.
    face = mock_page.locator("#memory-her-face")
    expect(face).to_have_attribute("data-state", re.compile(r"^(empty|image)$"), timeout=5000)
    assert mock_page.evaluate(
        "typeof window.nekoMemoryHer.image === 'function' && window.nekoMemoryHer.image('x') instanceof Promise"
    )
    assert face.locator("img").count() == (1 if face.get_attribute("data-state") == "image" else 0)

    locale_dir = Path(__file__).parents[2] / "static" / "locales"
    locale_files = sorted(locale_dir.glob("*.json"))
    compact_labels = {
        locale_file.name: json.loads(locale_file.read_text(encoding="utf-8"))["memory"]["compactLibraryLabel"]
        for locale_file in locale_files
    }
    assert set(compact_labels) == {
        "en.json",
        "es.json",
        "ja.json",
        "ko.json",
        "pt.json",
        "ru.json",
        "zh-CN.json",
        "zh-TW.json",
    }
    assert all(label.strip() for label in compact_labels.values())

    mock_page.locator("body").click(position={"x": 1, "y": 1})
    mock_page.locator("#memory-guide-trigger").focus()
    mock_page.keyboard.press("Tab")
    expect(mock_page.locator("#memory-insights-trigger")).to_be_focused()
    mock_page.keyboard.press("Tab")
    trigger = mock_page.locator("#memory-export-logs-trigger")
    expect(trigger).to_be_focused()
    focus = trigger.evaluate(
        """
        button => {
            const style = getComputedStyle(button);
            return {
                matches: button.matches(':focus-visible'),
                width: style.outlineWidth,
                boxShadow: style.boxShadow,
            };
        }
        """
    )
    assert focus["matches"] is True
    assert focus["width"] == "2px"
    assert focus["boxShadow"] == "none"


@pytest.mark.frontend
def test_memory_browser_header_controls_do_not_jump_at_layout_boundary(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _use_classic_layout(mock_page)
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.set_viewport_size({"width": 839, "height": 720})
    mock_page.goto(f"{running_server}/memory_browser")
    expect(mock_page.locator("#memory-compact-current-role-name")).not_to_be_empty(
        timeout=10000
    )

    def header_alignment() -> dict:
        return mock_page.evaluate(
            """
            () => {
                const header = document.querySelector('.container-header').getBoundingClientRect();
                const actions = document.querySelector('.memory-global-actions').getBoundingClientRect();
                const title = document.querySelector('.nk-page-header__title').getBoundingClientRect();
                const controls = document.querySelector('.neko-window-controls').getBoundingClientRect();
                return {
                    headerHeight: header.height,
                    titleLeft: title.left,
                    titleTop: title.top - header.top,
                    actionsRight: window.innerWidth - actions.right,
                    actionsTop: actions.top - header.top,
                    actionsWidth: actions.width,
                    controlsRight: window.innerWidth - controls.right,
                };
            }
            """
        )

    def body_alignment() -> dict:
        return mock_page.evaluate(
            """
            () => {
                const rect = selector => document.querySelector(selector).getBoundingClientRect();
                const bar = rect('#memory-bar');
                const trigger = rect('#memory-role-panel-trigger');
                const tabs = rect('#memory-view-tabs');
                const manage = rect('#memory-manage-trigger');
                const editor = rect('.editor');
                return {
                    barTop: bar.top,
                    barHeight: bar.height,
                    triggerLeft: trigger.left,
                    triggerTop: trigger.top,
                    tabsLeft: tabs.left,
                    tabsTop: tabs.top,
                    manageRight: window.innerWidth - manage.right,
                    manageTop: manage.top,
                    editorTop: editor.top,
                };
            }
            """
        )

    def bar_layout() -> str:
        return mock_page.evaluate(
            """
            () => {
                const who = document.getElementById('memory-role-panel-trigger').getBoundingClientRect();
                const tabs = document.getElementById('memory-view-tabs').getBoundingClientRect();
                return tabs.top >= who.bottom - 1 ? 'folded' : 'row';
            }
            """
        )

    # 839 / 840 used to switch between a role popup and a fixed role column. Nothing changes there now.
    header_before, body_before = header_alignment(), body_alignment()
    mock_page.set_viewport_size({"width": 840, "height": 720})
    expect(mock_page.locator("body.memory-browser-page")).to_have_attribute(
        "data-memory-layout",
        "compact",
    )
    expect(mock_page.locator("#memory-role-panel-trigger")).to_have_attribute("aria-expanded", "false")
    expect(mock_page.locator("#memory-role-sidebar")).to_be_hidden()
    header_after, body_after = header_alignment(), body_alignment()
    for key in header_before:
        assert abs(header_before[key] - header_after[key]) <= 0.1, key
    for key in body_before:
        assert abs(body_before[key] - body_after[key]) <= 0.1, key
    assert bar_layout() == "folded"

    # The one boundary is at 1080 now: the tabs come up beside her, "manage" and the header stay put.
    mock_page.set_viewport_size({"width": 1079, "height": 720})
    assert bar_layout() == "folded"
    narrow_header, narrow_body = header_alignment(), body_alignment()
    mock_page.set_viewport_size({"width": 1080, "height": 720})
    mock_page.wait_for_function(
        """
        () => {
            const who = document.getElementById('memory-role-panel-trigger').getBoundingClientRect();
            const tabs = document.getElementById('memory-view-tabs').getBoundingClientRect();
            return tabs.top < who.bottom - 1;
        }
        """
    )
    wide_header, wide_body = header_alignment(), body_alignment()
    for key in narrow_header:
        assert abs(narrow_header[key] - wide_header[key]) <= 0.1, key
    assert abs(narrow_body["manageTop"] - wide_body["manageTop"]) <= 8
    assert wide_body["tabsTop"] < narrow_body["tabsTop"]
    assert wide_body["barHeight"] < narrow_body["barHeight"]
    expect(mock_page.locator("body.memory-browser-page")).to_have_attribute(
        "data-memory-layout",
        "compact",
    )
    assert mock_page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )


@pytest.mark.frontend
def test_memory_browser_header_actions_fit_all_localized_labels_without_clipping(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.set_viewport_size({"width": 720, "height": 560})
    mock_page.goto(f"{running_server}/memory_browser")
    mock_page.wait_for_function("window.i18next && window.i18next.isInitialized")
    _open_auxiliary_panel(mock_page, "settings")
    _settle_animations(mock_page.locator("#memory-settings-panel"))

    expected_labels = {
        "en": ["Guide", "Repetitions", "Export logs", "Settings"],
        "es": ["Guía", "Repeticiones", "Exportar logs", "Configuración"],
        "ja": ["ガイド", "反復分析", "ログ出力", "設定"],
        "ko": ["가이드", "반복 분석", "로그 내보내기", "설정"],
        "pt": ["Guia", "Repetições", "Exportar logs", "Configurações"],
        "ru": ["Справка", "Повторы", "Экспорт логов", "Настройки"],
        "zh-CN": ["新手引导", "重复表达", "导出日志", "记忆设置"],
        "zh-TW": ["新手引導", "重複洞察", "匯出日誌", "記憶設定"],
    }
    geometry_by_locale = {}
    for locale in expected_labels:
        mock_page.evaluate("(locale) => window.i18next.changeLanguage(locale)", locale)
        mock_page.wait_for_function(
            "(locale) => window.i18next.language === locale",
            arg=locale,
        )
        mock_page.wait_for_function(
            """
            (expected) => document.querySelector('#memory-guide-trigger span').textContent.trim() === expected
            """,
            arg=expected_labels[locale][0],
        )
        geometry_by_locale[locale] = mock_page.evaluate(
            """
            () => {
                const header = document.querySelector('.container-header');
                const actions = document.querySelector('.memory-global-actions');
                const buttons = Array.from(
                    actions.querySelectorAll('.memory-header-action')
                );
                const headerRect = header.getBoundingClientRect();
                const actionRect = actions.getBoundingClientRect();
                const titleRect = document.querySelector(
                    '.nk-page-header__title'
                ).getBoundingClientRect();
                const controlsRect = document.querySelector(
                    '.neko-window-controls'
                ).getBoundingClientRect();
                const panelRect = document.getElementById(
                    'memory-settings-panel'
                ).getBoundingClientRect();
                return {
                    labels: buttons.map(button => button.textContent.trim()),
                    labelsFit: buttons.every(button => {
                        const label = button.querySelector('span');
                        const buttonRect = button.getBoundingClientRect();
                        const labelRect = label.getBoundingClientRect();
                        return labelRect.left >= buttonRect.left
                            && labelRect.right <= buttonRect.right
                            && label.scrollWidth <= label.clientWidth + 1;
                    }),
                    singleRow:
                        Math.round(actionRect.height) === 32,
                    titleClearOfActions: titleRect.right <= actionRect.left,
                    actionsBeforeWindowControls: buttons.every(button => {
                        const rect = button.getBoundingClientRect();
                        return rect.left >= titleRect.right && rect.right <= controlsRect.left;
                    }) && controlsRect.right <= window.innerWidth,
                    titleKeepsItsStart: titleRect.width >= 96,
                    noHeaderOverflow: header.scrollWidth <= header.clientWidth,
                    noPageOverflow:
                        document.documentElement.scrollWidth
                        <= document.documentElement.clientWidth,
                    barHolds: (() => {
                        const bar = document.getElementById('memory-bar');
                        const barRect = bar.getBoundingClientRect();
                        const inside = selector => {
                            const rect = document.querySelector(selector).getBoundingClientRect();
                            return rect.left >= barRect.left && rect.right <= barRect.right;
                        };
                        return bar.scrollWidth <= bar.clientWidth
                            && inside('#memory-role-panel-trigger')
                            && inside('#memory-view-tabs')
                            && inside('#memory-manage-trigger')
                            && Array.from(document.querySelectorAll('.memory-view-tab')).every(tab => {
                                const rect = tab.getBoundingClientRect();
                                return rect.right <= barRect.right && tab.scrollWidth <= tab.clientWidth + 1;
                            });
                    })(),
                    panelBelowHeader:
                        panelRect.top >= headerRect.bottom,
                    panelInsideViewport:
                        panelRect.bottom <= window.innerHeight - 8,
                };
            }
            """
        )

    assert geometry_by_locale == {
        locale: {
            "labels": expected_labels[locale],
            "labelsFit": True,
            "singleRow": True,
            "titleClearOfActions": True,
            "actionsBeforeWindowControls": True,
            "titleKeepsItsStart": True,
            "noHeaderOverflow": True,
            "noPageOverflow": True,
            "barHolds": True,
            "panelBelowHeader": True,
            "panelInsideViewport": True,
        }
        for locale in expected_labels
    }


# What the header's title looks like right now. The title clips at its own box: `shown` is how much of the
# sentence's box lies inside that (1 is all of it, 0 is none).
HEADER_TITLE_PROBE = """() => {
    const header = document.querySelector('.container-header');
    const title = header.querySelector('.nk-page-header__title');
    const text = title.querySelector('span');
    const box = title.getBoundingClientRect();
    const rect = text.getBoundingClientRect();
    const style = getComputedStyle(title);
    const margin = parseFloat(style.overflowClipMargin) || 0;
    const overlap = (from, to, low, high) => Math.max(0, Math.min(to, high) - Math.max(from, low));
    const shown = style.overflowY === 'visible' ? 1
        : overlap(rect.left, rect.right, box.left - margin, box.right + margin)
            * overlap(rect.top, rect.bottom, box.top - margin, box.bottom + margin) / (rect.width * rect.height);
    const hit = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2);
    const star = getComputedStyle(title, '::before');
    const controls = document.querySelector('.neko-window-controls');
    const controlsRect = controls.getBoundingClientRect();
    const headerRect = header.getBoundingClientRect();
    const actions = Array.from(header.querySelectorAll('.memory-header-action'));
    const windowButtons = Array.from(controls.querySelectorAll('button')).filter(node => node.getClientRects().length);
    return {
        // every letter is there to read: on the title's own line, not shortened, and it is what the pointer finds
        whole: shown > 0.999 && text.scrollWidth <= text.clientWidth + 1 && (hit === text || hit === title),
        // none of it is: nothing of the sentence is let through, and the pointer finds something else there
        gone: shown === 0 && hit !== text && hit !== title,
        starBox: star.display !== 'none' && star.visibility === 'visible' && star.width === '18px'
            && star.height === '18px' && box.width >= 18 && box.left >= headerRect.left,
        actionsWhole: actions.length === 4 && actions.every(button => {
            const label = button.querySelector('span');
            const at = button.getBoundingClientRect();
            return at.width > 0 && at.left >= box.right && at.right <= controlsRect.left
                && at.top >= headerRect.top && at.bottom <= headerRect.bottom
                && label.scrollWidth <= label.clientWidth + 1;
        }),
        windowButtonsWhole: windowButtons.length >= 3 && windowButtons.every(button => {
            const at = button.getBoundingClientRect();
            return at.width > 0 && at.left >= controlsRect.left && at.right <= window.innerWidth
                && at.top >= headerRect.top && at.bottom <= headerRect.bottom;
        }),
        noOverflow: header.scrollWidth <= header.clientWidth
            && document.documentElement.scrollWidth <= document.documentElement.clientWidth,
    };
}"""


@pytest.mark.frontend
def test_memory_browser_header_title_is_whole_or_gone_never_cut_short(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    """The title shows the whole sentence when there is room; when there is not, only its star stays."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.emulate_media(reduced_motion="reduce")
    mock_page.set_viewport_size({"width": 720, "height": 560})
    mock_page.goto(f"{running_server}/memory_browser")
    mock_page.wait_for_function("window.i18next && window.i18next.isInitialized")
    title = mock_page.locator(".nk-page-header__title")
    sentences = {"zh-CN": "记忆浏览", "es": "Explorador de memoria"}

    def settle() -> None:
        """Let the transitions a change has started run out before looking.

        With reduced motion the style library keeps every transition but makes it last 0.01ms. Until the next
        frame such a transition still reports the value it started from: letter spacing of the language before,
        a star that was hidden a moment ago.
        """
        mock_page.evaluate(
            """() => Promise.all(document.getAnimations()
                .filter(animation => animation instanceof CSSTransition)
                .map(animation => animation.finished.catch(() => null)))"""
        )

    def header_at(locale: str, width: int) -> dict:
        mock_page.set_viewport_size({"width": width, "height": 560})
        mock_page.evaluate("(locale) => window.i18next.changeLanguage(locale)", locale)
        mock_page.wait_for_function("(locale) => window.i18next.language === locale", arg=locale)
        expect(title.locator("span")).to_have_text(sentences[locale])
        # whatever is drawn, the heading keeps its name
        expect(title).to_have_attribute("aria-label", sentences[locale])
        settle()
        return mock_page.evaluate(HEADER_TITLE_PROBE)

    def star_is_drawn() -> bool:
        """Whether the pixels where the star sits change when the star is taken away."""
        box = title.bounding_box()
        spot = {"x": box["x"], "y": box["y"], "width": 18, "height": box["height"]}
        with_star = mock_page.screenshot(clip=spot)
        hidden = mock_page.add_style_tag(
            content=".nk-page-header__title::before { visibility: hidden !important; }"
        )
        settle()
        without_star = mock_page.screenshot(clip=spot)
        hidden.evaluate("node => node.remove()")
        settle()
        return with_star != without_star

    everything_else_holds = {
        "starBox": True, "actionsWhole": True, "windowButtonsWhole": True, "noOverflow": True,
    }
    # Chinese at 720: the four characters fit beside the four entries
    assert header_at("zh-CN", 720) == {"whole": True, "gone": False, **everything_else_holds}
    assert star_is_drawn()
    # Spanish at 720: the sentence does not fit. None of it shows (not half a word and an ellipsis); the star
    # is still there, the four entries and the window buttons are whole, nothing runs over
    assert header_at("es", 720) == {"whole": False, "gone": True, **everything_else_holds}
    assert star_is_drawn()
    # Spanish at 1240: the whole sentence is back
    assert header_at("es", 1240) == {"whole": True, "gone": False, **everything_else_holds}
    assert star_is_drawn()
    # and it goes again when the window narrows again: this is the layout's doing, not a one-off
    assert header_at("es", 720) == {"whole": False, "gone": True, **everything_else_holds}


@pytest.mark.frontend
def test_memory_browser_horizontal_insets_do_not_jump_at_density_boundary(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.set_viewport_size({"width": 767, "height": 720})
    mock_page.goto(f"{running_server}/memory_browser")
    expect(mock_page.locator("#memory-compact-current-role-name")).not_to_be_empty(
        timeout=10000
    )

    def horizontal_insets() -> dict:
        return mock_page.evaluate(
            """
            () => {
                const header = document.querySelector('.container-header').getBoundingClientRect();
                const actions = document.querySelector('.memory-global-actions').getBoundingClientRect();
                const action = document.querySelector('.memory-header-action');
                const actionRect = action.getBoundingClientRect();
                const face = document.getElementById('memory-her-face').getBoundingClientRect();
                const manage = document.getElementById('memory-manage-trigger').getBoundingClientRect();
                const trigger = document.getElementById('memory-role-panel-trigger').getBoundingClientRect();
                const name = document.getElementById('memory-compact-current-role-name');
                const tabs = document.getElementById('memory-view-tabs').getBoundingClientRect();
                const tab = document.querySelector('.memory-view-tab');
                const tabRect = tab.getBoundingClientRect();
                return {
                    headerHeight: header.height,
                    actionsRight: window.innerWidth - actions.right,
                    actionWidth: actionRect.width,
                    actionHeight: actionRect.height,
                    actionFontSize: parseFloat(getComputedStyle(action).fontSize),
                    faceLeft: face.left,
                    faceHeight: face.height,
                    manageRight: window.innerWidth - manage.right,
                    triggerLeft: trigger.left,
                    nameFontSize: parseFloat(getComputedStyle(name).fontSize),
                    tabsLeft: tabs.left,
                    tabsRight: window.innerWidth - tabs.right,
                    tabWidth: tabRect.width,
                    tabHeight: tabRect.height,
                    tabFontSize: parseFloat(getComputedStyle(tab).fontSize),
                };
            }
            """
        )

    narrow_alignment = horizontal_insets()
    mock_page.set_viewport_size({"width": 768, "height": 720})
    wider_alignment = horizontal_insets()
    for key in narrow_alignment:
        assert abs(narrow_alignment[key] - wider_alignment[key]) <= 0.1, key


@pytest.mark.frontend
def test_memory_browser_auxiliary_panels_keep_mounted_controls_operable_and_restore_focus(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.goto(f"{running_server}/memory_browser")
    expect(mock_page.locator("#memory-file-list button.cat-btn[aria-current='true']")).to_have_count(
        1,
        timeout=10000,
    )

    _open_auxiliary_panel(mock_page, "settings")
    settings_trigger = mock_page.locator("#memory-settings-trigger")
    settings_panel = mock_page.locator("#memory-settings-panel")
    expect(mock_page.locator("#memory-settings-scope")).to_have_text("这些设置适用于所有角色")
    expect(mock_page.locator("#review-toggle-checkbox")).to_be_enabled()
    expect(mock_page.locator("#strong-memory-toggle-checkbox")).to_be_enabled()
    expect(mock_page.locator("#advanced-diagnostics-toggle-checkbox")).to_be_visible()
    expect(mock_page.locator("#storage-location-manage-btn")).to_be_visible()
    # what each switch does is one line under its name, there without pointing at anything
    expect(settings_panel.locator(".memory-setting > .memory-setting-words > .memory-panel-hint")).to_have_text([
        "聊完以后自动整理、合并记忆",
        "记得更细，关掉约省 40% 模型调用",
        "「完整诊断」里多出代号、矛盾核查和因果图",
    ])
    expect(settings_panel.locator("[role='tooltip'], img")).to_have_count(0)
    # two ordinary actions: both are the library's secondary button, nothing in this panel is lit but the switches
    for button in ("#storage-location-manage-btn", "#storage-location-open-btn"):
        _assert_looks_like_library(mock_page, button, "nk-btn nk-btn--secondary nk-btn--sm")
    expect(mock_page.locator("#memory-settings-panel .nk-btn--primary")).to_have_count(0)

    settings_geometry = mock_page.evaluate(
        """
        () => {
            const panel = document.getElementById('memory-settings-panel');
            const [review, strong] = panel.querySelectorAll('.memory-setting');
            const box = node => node.getBoundingClientRect();
            const toggle = review.querySelector('.auto-review-toggle-btn');
            const strongToggle = strong.querySelector('.auto-review-toggle-btn');
            const name = review.querySelector('.memory-panel-name');
            const hint = review.querySelector('.memory-panel-hint');
            const manage = box(document.getElementById('storage-location-manage-btn'));
            const open = box(document.getElementById('storage-location-open-btn'));
            return {
                panelWidth: Math.round(box(panel).width),
                toggle: [Math.round(box(toggle).width), Math.round(box(toggle).height)],
                toggleHitTargetExtended: document.elementFromPoint(
                    box(toggle).left - 6, box(toggle).top + box(toggle).height / 2) === toggle,
                rowsAlike: box(review.querySelector('.memory-setting-words')).height === box(strong.querySelector('.memory-setting-words')).height,
                switchesAligned: Math.abs(box(toggle).right - box(strongToggle).right) <= 1,
                hintOnOneLine: Math.round(box(hint).height) <= Math.round(parseFloat(getComputedStyle(hint).lineHeight)),
                hintUnderName: box(hint).top >= box(name).bottom,
                storageButtonsSideBySide: Math.abs(manage.top - open.top) <= 1 && open.left > manage.right,
            };
        }
        """
    )
    assert settings_geometry == {
        "panelWidth": 420,
        # the library's switch, 56 by 26 everywhere in the product
        "toggle": [56, 26],
        "toggleHitTargetExtended": True,
        "rowsAlike": True,
        "switchesAligned": True,
        "hintOnOneLine": True,
        "hintUnderName": True,
        "storageButtonsSideBySide": True,
    }

    checkbox = mock_page.locator("#review-toggle-checkbox")
    expected_review_state = not checkbox.is_checked()
    with mock_page.expect_response(
        lambda response: "/api/memory/review_config" in response.url
        and response.request.method == "POST"
    ):
        mock_page.locator("label.auto-review-toggle-btn[for='review-toggle-checkbox']").click()
    expect(checkbox).to_be_checked(checked=expected_review_state)

    mock_page.keyboard.press("Escape")
    expect(settings_panel).to_be_hidden()
    expect(settings_trigger).to_be_focused()

    _open_auxiliary_panel(mock_page, "guide")
    guide_trigger = mock_page.locator("#memory-guide-trigger")
    # aria-modal panels block pointer access to header actions until dismissed.
    assert mock_page.evaluate(
        """
        () => {
            const trigger = document.getElementById('memory-settings-trigger');
            const backdrop = document.getElementById('memory-aux-panel-backdrop');
            const rect = trigger.getBoundingClientRect();
            return document.elementFromPoint(
                rect.left + rect.width / 2,
                rect.top + rect.height / 2
            ) === backdrop;
        }
        """
    )
    mock_page.keyboard.press("Escape")
    expect(mock_page.locator("#memory-guide-panel")).to_be_hidden()
    expect(guide_trigger).to_be_focused()

    _open_auxiliary_panel(mock_page, "settings")
    mock_page.keyboard.press("Escape")

    expect(mock_page.locator("#memory-import-trigger")).to_be_enabled()
    _open_auxiliary_panel(mock_page, "import")
    import_panel = mock_page.locator("#memory-import-panel")
    # who it is for, what can be picked, and one lit button: the one that picks
    expect(mock_page.locator("#external-memory-target")).to_have_text("导给测试猫娘")
    expect(import_panel.locator("#external-memory-drop .memory-panel-note")).to_have_text([
        "Markdown：USER、SOUL、MEMORY 和每日记忆", "ZIP：OpenClaw、Hermes 的工作区，Molili 的导出包",
    ])
    _assert_looks_like_library(mock_page, "#external-memory-pick-btn", "nk-btn nk-btn--primary")
    expect(mock_page.locator("#external-memory-import-btn")).to_have_text("导入到测试猫娘")
    expect(mock_page.locator("#external-memory-import-btn")).to_be_disabled()
    expect(mock_page.locator("#external-memory-import-status")).to_have_text("还没选文件")
    # the format is the library's select: picking another one changes nothing but its words
    format_picker = mock_page.locator("#external-memory-format")
    expect(format_picker).to_have_text("自动识别")
    size_of = "panel => [panel.getBoundingClientRect().height, panel.querySelector('#external-memory-format').getBoundingClientRect().width]"
    _settle_animations(import_panel)
    size_before = import_panel.evaluate(size_of)
    format_picker.click()
    options = mock_page.locator(".nk-select__menu [role='option']")
    expect(options).to_have_text(["自动识别", "OpenClaw", "Hermes", "Molili"])
    # Escape puts the list away and leaves the panel where it is
    mock_page.keyboard.press("Escape")
    expect(options).to_have_count(0)
    expect(import_panel).to_be_visible()
    format_picker.click()
    options.filter(has_text="OpenClaw").click()
    expect(format_picker).to_have_text("OpenClaw")
    assert import_panel.evaluate(size_of) == size_before

    mock_page.keyboard.press("Escape")
    expect(import_panel).to_be_hidden()
    # The import entry is a row of the "manage" menu, and the menu is closed again by now:
    # focus goes back to the button that opens the menu.
    manage_trigger = mock_page.locator("#memory-manage-trigger")
    expect(manage_trigger).to_be_focused()
    assert manage_trigger.evaluate("button => button.matches(':focus-visible')") is True
    expect(guide_trigger).to_have_attribute("aria-expanded", "false")

    _open_auxiliary_panel(mock_page, "import")
    import_panel.locator("[data-memory-panel-close]").click()
    expect(import_panel).to_be_hidden()
    expect(manage_trigger).to_be_focused()
    # The pointer is still where the close button was, which is on top of this button: take it away,
    # or the hover look is measured instead of the focus look.
    mock_page.mouse.move(2, 2)
    mock_page.wait_for_function("() => !document.getElementById('memory-manage-trigger').matches(':hover')")
    _settle_animations(manage_trigger)
    # A style-library button draws its focus ring only for keyboard focus: closed by pointer, no
    # ring is drawn (the outline has no style) and no glow is added.
    pointer_focus = manage_trigger.evaluate(
        """
        button => ({
            focusVisible: button.matches(':focus-visible'),
            outlineStyle: getComputedStyle(button).outlineStyle,
            boxShadow: getComputedStyle(button).boxShadow,
        })
        """
    )
    assert pointer_focus == {
        "focusVisible": False,
        "outlineStyle": "none",
        "boxShadow": "none",
    }


@pytest.mark.frontend
def test_memory_browser_auxiliary_panel_traps_tab_focus(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.goto(f"{running_server}/memory_browser")
    _open_auxiliary_panel(mock_page, "settings")

    panel = mock_page.locator("#memory-settings-panel")
    close_button = panel.locator("[data-memory-panel-close]")
    expect(panel).to_be_focused()
    mock_page.keyboard.press("Tab")
    expect(close_button).to_be_focused()
    close_button.press("Shift+Tab")
    assert panel.evaluate("panel => panel.contains(document.activeElement)")


@pytest.mark.frontend
def test_memory_browser_everything_that_floats_says_at_once_whether_it_is_open_and_fades_on_its_own_time(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """Panels, menus, the side window, the drawer and the storage dialog: ``hidden`` is right the moment it is pressed,
    the picture fades behind it, and opening again half way through the fade simply shows it."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.route("**/api/visit/**", lambda route: route.fulfill(json={"ok": True, "peers": [], "items": []}))
    mock_page.emulate_media(reduced_motion="no-preference")
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    expect(mock_page.locator("#memory-visit-trigger")).to_be_enabled(timeout=10_000)
    walk = """async ([trigger, surface, close]) => {
        const node = document.querySelector(surface);
        const press = selector => document.querySelector(selector).click();
        const look = () => ({
            hidden: node.hidden,
            expanded: document.querySelector(trigger).getAttribute('aria-expanded'),
            drawn: getComputedStyle(node).display !== 'none',
            leaving: node.classList.contains('nk-surface-leave'),
            reachable: !node.inert,
        });
        const steps = {};
        press(trigger);
        steps.opened = look();
        steps.enters = node.getAnimations().length > 0;
        await Promise.all(node.getAnimations().map(animation => animation.finished.catch(() => null)));
        press(close || trigger);
        steps.closed = look();
        press(trigger);
        steps.reopened = look();
        steps.solid = getComputedStyle(node).opacity === '1';
        press(close || trigger);
        await new Promise(done => setTimeout(done, 700));
        steps.gone = look();
        return steps;
    }"""
    open_, closed = ("true", "false")
    for trigger, surface, close in (
        ("#memory-guide-trigger", "#memory-guide-panel", "#memory-guide-panel [data-memory-panel-close]"),
        ("#memory-insights-trigger", "#memory-insights-panel", "#memory-aux-panel-backdrop"),
        ("#memory-settings-trigger", "#memory-settings-panel", None),
        ("#memory-visit-trigger", "#memory-visit-panel", "#memory-visit-panel [data-memory-panel-close]"),
        ("#memory-import-trigger", "#memory-import-panel", "#memory-import-panel [data-memory-panel-close]"),
        ("#memory-settings-trigger", "#memory-aux-panel-backdrop", None),
        ("#memory-vault-trigger", "#memory-side-panel", "#memory-side-toggle"),
        ("#memory-character-card-trigger", "#memory-side-panel", None),
        ("#memory-manage-trigger", "#memory-manage-menu", None),
        ("#memory-role-panel-trigger", "#memory-role-panel", None),
    ):
        steps = mock_page.evaluate(walk, [trigger, surface, close])
        shown = {"hidden": False, "expanded": open_, "drawn": True, "leaving": False, "reachable": True}
        assert steps["opened"] == shown, surface
        assert steps["enters"] is True, surface
        assert steps["closed"] == {"hidden": True, "expanded": closed, "drawn": True, "leaving": True, "reachable": False}, surface
        assert steps["reopened"] == shown and steps["solid"] is True, surface
        assert steps["gone"] == {"hidden": True, "expanded": closed, "drawn": False, "leaving": False, "reachable": True}, surface

    # the side window keeps its content while it fades, it does not go empty first
    _open_side_window(mock_page, "vault")
    assert mock_page.evaluate("""() => {
        document.getElementById('memory-side-toggle').click();
        return document.getElementById('memory-vault-section').getBoundingClientRect().height > 0;
    }""") is True

    # With motion reduced there is nothing to wait for.
    mock_page.emulate_media(reduced_motion="reduce")
    assert mock_page.evaluate("""() => {
        const panel = document.getElementById('memory-guide-panel');
        document.getElementById('memory-guide-trigger').click();
        const still = getComputedStyle(panel).animationName;
        panel.querySelector('[data-memory-panel-close]').click();
        return [still, panel.hidden, getComputedStyle(panel).display, panel.classList.contains('nk-surface-leave')];
    }""") == ["none", True, "none", False]


@pytest.mark.frontend
def test_memory_browser_guide_panel_skips_hidden_options_when_trapping_tab(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    """The fifteen day buttons join the keyboard order only when the guide is expanded."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.goto(f"{running_server}/memory_browser")
    _open_auxiliary_panel(mock_page, "guide")

    panel = mock_page.locator("#memory-guide-panel")
    close_button = panel.locator("[data-memory-panel-close]")
    week = panel.locator("#memory-guide-week-toggle")
    days = panel.locator("#memory-guide-days")
    rows = panel.locator(".memory-guide-row")
    # the old picker and its "reset" button are gone, and so is the choice between two kinds behind one button
    expect(panel.locator("select, .tutorial-cascader, .nk-btn--primary, .nk-btn--tonal")).to_have_count(0)
    expect(panel.locator("#memory-guide-panel-title")).to_have_text("新手引导")
    expect(rows.locator(".memory-panel-name")).to_have_text(
        ["主页的点击引导", "模型设置", "捏脸系统", "情感管理", "角色管理", "AI 服务", "语音克隆", "记忆浏览"]
    )
    assert [row.get_attribute("data-tutorial-reset") for row in rows.all()] == [
        "click", "model_manager", "parameter_editor", "emotion_manager", "chara_manager", "settings", "voice_clone", "memory_browser",
    ]

    expect(week.locator(".memory-panel-name")).to_have_text("主页的十五天教程")
    expect(week).to_have_attribute("aria-controls", "memory-guide-days")
    expect(days).to_have_attribute("role", "group")
    expect(days).to_have_attribute("aria-label", "只重看某一天")

    # Tab skips all of the collapsed days and goes straight to the short guide.
    expect(panel).to_be_focused()
    mock_page.keyboard.press("Tab")
    expect(close_button).to_be_focused()
    mock_page.keyboard.press("Tab")
    expect(_tutorial_row(mock_page, "all")).to_be_focused()
    mock_page.keyboard.press("Tab")
    expect(week).to_be_focused()
    expect(week).to_have_attribute("aria-expanded", "false")
    assert days.evaluate("node => node.inert && node.getBoundingClientRect().height < 1") is True
    mock_page.keyboard.press("Tab")
    expect(_tutorial_row(mock_page, "home-all")).to_be_focused()
    mock_page.keyboard.press("Tab")
    expect(rows.first).to_be_focused()
    # the last thing is "pick her personality again", in a section of its own; after it comes the first again
    _tutorial_row(mock_page, "current_personality").focus()
    mock_page.keyboard.press("Tab")
    expect(close_button).to_be_focused()

    # All fifteen days must be reachable in order, including the finale.
    week.click()
    expect(week).to_have_attribute("aria-expanded", "true")
    day_buttons = days.locator("[data-tutorial-reset='home-day']")
    numbers = [str(day) for day in range(1, 16)]
    expect(day_buttons).to_have_text(numbers)
    assert day_buttons.evaluate_all("buttons => buttons.map(b => b.dataset.tutorialDay)") == numbers
    expect(day_buttons.nth(2)).to_have_attribute("aria-label", "第 3 天 · 我保证不指挥")
    expect(day_buttons.last).to_have_attribute("title", "第 15 天 · 教程小剧场 · 雨还没停？")
    week.press("Tab")
    expect(_tutorial_row(mock_page, "home-all")).to_be_focused()
    for button in day_buttons.all():
        mock_page.keyboard.press("Tab")
        expect(button).to_be_focused()
    mock_page.keyboard.press("Tab")
    expect(rows.first).to_be_focused()
    week.click()
    expect(week).to_have_attribute("aria-expanded", "false")
    assert days.evaluate("node => node.inert") is True

    # A row says what pressing it does only while it is pointed at or reached by keyboard; nothing moves for it.
    _settle_animations(days)
    row, word = rows.nth(1), rows.nth(1).locator(".memory-guide-word")
    mock_page.mouse.move(2, 2)
    close_button.focus()
    expect(word).to_have_css("opacity", "0")
    place = row.locator(".memory-panel-name").bounding_box()
    row.hover()
    expect(word).to_have_css("opacity", "1")
    expect(word).to_have_text("重看")
    assert row.locator(".memory-panel-name").bounding_box() == place
    mock_page.mouse.move(2, 2)
    expect(word).to_have_css("opacity", "0")
    _tutorial_row(mock_page, "click").focus()
    mock_page.keyboard.press("Tab")
    expect(row).to_be_focused()
    expect(word).to_have_css("opacity", "1")


@pytest.mark.frontend
@pytest.mark.parametrize("size", [(1240, 940), (720, 560), (720, 440)])
def test_memory_browser_small_panels_scroll_inside_a_low_window(
    mock_page: Page, running_server: str, seed_memory_file, size,
):
    """However low the window is, a small panel ends inside it and its last control can be scrolled to."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.emulate_media(reduced_motion="reduce")
    mock_page.set_viewport_size({"width": size[0], "height": size[1]})
    mock_page.goto(f"{running_server}/memory_browser")
    for name, last in (
        ("guide", "#memory-guide-panel [data-tutorial-reset='current_personality']"),
        ("settings", "#storage-location-open-btn"),
        ("import", "#external-memory-import-btn"),
    ):
        _open_auxiliary_panel(mock_page, name)
        if name == "guide":
            mock_page.locator("#memory-guide-week-toggle").click()
            days = mock_page.locator("#memory-guide-days")
            _settle_animations(days)
            # The grid is clipped by its fold, so overflow can make a visible button unreachable.
            buttons = days.locator("[data-tutorial-day]")
            expect(buttons).to_have_count(15)
            assert days.evaluate("""fold => {
                const bounds = fold.getBoundingClientRect();
                const boxes = [...fold.querySelectorAll('button')].map(b => b.getBoundingClientRect());
                return boxes.at(-1).top > boxes[0].top && boxes.every((b, i) =>
                    b.width > 0 && b.height > 0 && b.left >= bounds.left && b.right <= bounds.right
                    && b.top >= bounds.top && b.bottom <= bounds.bottom
                    && boxes.slice(0, i).every(p => b.left >= p.right || b.top >= p.bottom));
            }"""), size
            buttons.last.scroll_into_view_if_needed()
            expect(buttons.last).to_be_in_viewport(ratio=1)
        box = mock_page.locator(f"#memory-{name}-panel").bounding_box()
        assert box["y"] + box["height"] <= size[1] and box["x"] + box["width"] <= size[0], (name, box)
        mock_page.locator(last).scroll_into_view_if_needed()
        reached = mock_page.locator(last).bounding_box()
        assert reached["y"] + reached["height"] <= box["y"] + box["height"], (name, reached)
        mock_page.keyboard.press("Escape")


@pytest.mark.frontend
@pytest.mark.parametrize("dark", [False, True])
def test_memory_browser_storage_dialog_is_the_shared_dialog_with_library_controls(
    mock_page: Page, running_server: str, seed_memory_file, dark,
):
    """Scrim, shell, field and buttons of "change storage location" are the style library's, by day and by night."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    if dark:
        mock_page.add_init_script("window.localStorage.setItem('neko-dark-mode', 'true')")
    mock_page.emulate_media(reduced_motion="reduce")
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    assert mock_page.evaluate("document.documentElement.dataset.theme === 'dark'") is dark
    _open_auxiliary_panel(mock_page, "settings")
    panel_scrim = mock_page.locator("#memory-aux-panel-backdrop")
    expect(panel_scrim).to_have_css("background-color", _library_color(mock_page, "--nk-scrim"))
    expect(panel_scrim).to_have_css("backdrop-filter", "blur(6px)")
    for name in ("review", "strong-memory", "advanced-diagnostics"):
        _assert_looks_like_library(mock_page, f"#{name}-toggle-checkbox", "nk-switch", tag="input")

    expect(mock_page.locator("#storage-location-manage-btn")).to_be_enabled()
    mock_page.locator("#storage-location-manage-btn").click()
    modal = mock_page.locator("#storage-location-modal")
    expect(modal).to_be_visible()
    mock_page.mouse.move(2, 2)
    expect(modal).to_have_css("background-color", _library_color(mock_page, "--nk-scrim"))
    expect(modal).to_have_css("background-image", "none")
    expect(modal).to_have_css("backdrop-filter", "blur(6px)")
    _assert_wears_the_shared_dialog(mock_page, ".storage-location-modal-card")
    # nothing is drawn over the shell any more (it used to carry paw prints of its own)
    assert modal.locator(".storage-location-modal-card").evaluate(
        "card => ['::before', '::after'].map(part => getComputedStyle(card, part).content)"
    ) == ["none", "none"]
    _assert_looks_like_library(mock_page, "#storage-location-pick-btn", "nk-btn nk-btn--secondary")
    _assert_looks_like_library(mock_page, "#storage-location-restart-btn", "nk-btn nk-btn--primary")
    _assert_looks_like_library(mock_page, "#storage-location-modal-close", "nk-winbtn nk-winbtn--close")
    _assert_looks_like_library(mock_page, "#storage-location-cancel-btn", "nk-btn nk-btn--ghost")
    # it says what is going to happen before anything is typed
    expect(modal.locator(".storage-location-modal-body > p").first).to_have_text(
        "应用会重启一次，把全部数据搬到新位置。旧位置的数据默认保留。"
    )
    # one lit button, and it is the one that does it
    expect(modal.locator(".nk-btn--primary")).to_have_count(1)
    # the field: the theme's paper and ink, lit up while the caret is in it
    field = modal.locator("#storage-target-root-input")
    expect(field).to_be_focused()
    expect(field).to_have_css("background-color", _library_color(mock_page, "--nk-surface-solid"))
    expect(field).to_have_css("color", _library_color(mock_page, "--nk-ink"))
    expect(field).to_have_css("border-top-color", _library_color(mock_page, "--nk-primary"))
    # the way to pick a folder sits beside the field, on its row
    field_box, pick_box = field.bounding_box(), modal.locator("#storage-location-pick-btn").bounding_box()
    assert pick_box["x"] >= field_box["x"] + field_box["width"]
    assert pick_box["y"] == pytest.approx(field_box["y"], abs=1)

    # a refusal is said in the danger ink, without a slab of colour behind it; busy, the buttons are dimmed the library's way
    held: list = []
    mock_page.route("**/api/storage/location/preflight", lambda route: held.append(route))
    modal.locator("#storage-location-restart-btn").click()
    result = modal.locator("#storage-location-preflight-result")
    expect(result).to_have_class(re.compile(r"\bis-error\b"))
    expect(result).to_have_css("color", _library_color(mock_page, "--nk-danger"))
    expect(result).to_have_css("background-color", "rgba(0, 0, 0, 0)")
    field.fill("D:/somewhere-else")
    with mock_page.expect_request("**/api/storage/location/preflight"):
        modal.locator("#storage-location-restart-btn").click()
    expect(modal.locator("#storage-location-pick-btn")).to_be_disabled()
    expect(modal.locator("#storage-location-restart-btn")).to_be_disabled()
    expect(result).to_have_css("color", _library_color(mock_page, "--nk-ink-2"))
    mock_page.mouse.move(2, 2)
    field.focus()
    for button, classes in (
        ("#storage-location-pick-btn", "nk-btn nk-btn--secondary"), ("#storage-location-restart-btn", "nk-btn nk-btn--primary"),
    ):
        _settle_animations(mock_page.locator(button))
        _assert_looks_like_library(mock_page, button, classes)


@pytest.mark.frontend
def test_memory_browser_storage_dialog_can_be_called_off(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """Cancel, Escape, the cross and the scrim all close it, only it, and calling it off during the check means no restart."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    held: list = []
    restarts: list = []
    mock_page.route("**/api/storage/location/preflight", lambda route: held.append(route))
    mock_page.route("**/api/storage/location/restart", lambda route: restarts.append(route))
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    _open_auxiliary_panel(mock_page, "settings")
    settings = mock_page.locator("#memory-settings-panel")
    manage = mock_page.locator("#storage-location-manage-btn")
    modal = mock_page.locator("#storage-location-modal")
    field = mock_page.locator("#storage-target-root-input")
    lands = mock_page.locator("#storage-target-root-lands")
    result = mock_page.locator("#storage-location-preflight-result")
    for call_off in (
        lambda: modal.locator("#storage-location-cancel-btn").click(),
        lambda: mock_page.keyboard.press("Escape"),
        lambda: modal.locator("#storage-location-modal-close").click(),
        lambda: modal.click(position={"x": 5, "y": 5}),
    ):
        manage.click()
        expect(field).to_be_focused()
        call_off()
        expect(modal).to_be_hidden()
        expect(settings).to_be_visible()
        expect(manage).to_be_focused()

    # Where it ends up is said as long as the path does not say it itself; the line keeps its place.
    manage.click()
    expect(lands).to_have_text("会放在里面的 N.E.K.O 文件夹")
    expect(lands).to_be_visible()
    _settle_animations(modal.locator(".storage-location-modal-card"))
    height = modal.locator(".storage-location-modal-card").bounding_box()["height"]
    field.fill("E:/elsewhere/N.E.K.O")
    expect(lands).to_have_css("visibility", "hidden")
    assert modal.locator(".storage-location-modal-card").bounding_box()["height"] == height
    field.fill("E:/elsewhere")
    expect(lands).to_have_css("visibility", "visible")

    modal.locator("#storage-location-restart-btn").click()
    _wait_until_parked(mock_page, {"parked": held})
    expect(result).to_have_text("正在预检...")
    modal.locator("#storage-location-cancel-btn").click()
    expect(modal).to_be_hidden()
    # opened anew before the old answer is in: that answer neither restarts anything nor writes into the new dialog
    manage.click()
    with mock_page.expect_response("**/api/storage/location/preflight"):
        held.pop().fulfill(json={
            "ok": True, "result": "restart_required", "selected_root": "E:/elsewhere/N.E.K.O", "target_root": "E:/elsewhere/N.E.K.O",
        })
    mock_page.wait_for_timeout(200)
    assert restarts == []
    expect(result).to_have_text("")
    expect(modal.locator("#storage-location-restart-btn")).to_be_enabled()

    # Once the restart itself has been asked for there is nothing to call off until it has answered.
    field.fill("E:/elsewhere")
    modal.locator("#storage-location-restart-btn").click()
    _wait_until_parked(mock_page, {"parked": held})
    held.pop().fulfill(json={
        "ok": True, "result": "restart_required", "selected_root": "E:/elsewhere/N.E.K.O", "target_root": "E:/elsewhere/N.E.K.O",
    })
    _wait_until_parked(mock_page, {"parked": restarts})
    expect(modal.locator("#storage-location-cancel-btn")).to_be_disabled()
    mock_page.keyboard.press("Escape")
    expect(modal).to_be_visible()
    restarts[0].fulfill(status=500, json={"ok": False})
    expect(result).to_have_class(re.compile(r"\bis-error\b"))
    expect(modal.locator("#storage-location-restart-btn")).to_be_focused()
    mock_page.keyboard.press("Escape")
    expect(modal).to_be_hidden()


@pytest.mark.frontend
def test_memory_browser_storage_restart_without_an_answer_lets_the_dialog_go(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """After a minute the dialog can be closed and says why; the answer still counts when it comes, whatever it is."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    target = "E:/elsewhere/N.E.K.O"
    restarts: list = []
    mock_page.route("**/api/storage/location/preflight", lambda route: route.fulfill(json={
        "ok": True, "result": "restart_required", "selected_root": target, "target_root": target,
    }))
    mock_page.route("**/api/storage/location/restart", lambda route: restarts.append(route))
    mock_page.route("**/api/storage/location/status", lambda route: route.fulfill(json={
        "ok": True, "ready": False, "status": "maintenance", "lifecycle_state": "maintenance", "migration_stage": "pending",
        "poll_interval_ms": 500, "blocking_reason": "migration_pending", "migration": {"status": "pending", "target_root": target},
    }))
    mock_page.clock.install()
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    _open_auxiliary_panel(mock_page, "settings")
    manage = mock_page.locator("#storage-location-manage-btn")
    modal = mock_page.locator("#storage-location-modal")
    result = mock_page.locator("#storage-location-preflight-result")
    confirm = modal.locator("#storage-location-restart-btn")
    cancel = modal.locator("#storage-location-cancel-btn")
    waiting = "重启请求还没有回应，可以先关掉这个弹窗，请求通过后会照常重启"

    def ask_for_a_restart() -> None:
        manage.click()
        modal.locator("#storage-target-root-input").fill("E:/elsewhere")
        confirm.click()
        _wait_until(mock_page, lambda: restarts)
        expect(result).to_have_text("正在准备重启...")
        mock_page.clock.fast_forward(50000)
        expect(cancel).to_be_disabled()
        mock_page.clock.fast_forward(10000)
        expect(result).to_have_text(waiting)
        expect(cancel).to_be_enabled()
        # no second one while the first is still under way, not even from a dialog that was opened anew
        expect(confirm).to_be_disabled()
        mock_page.keyboard.press("Escape")
        expect(modal).to_be_hidden()
        manage.click()
        expect(result).to_have_text(waiting)
        modal.locator("#storage-target-root-input").fill("E:/third")
        expect(result).to_have_text(waiting)
        expect(confirm).to_be_disabled()
        # nor another place picked for it
        expect(modal.locator("#storage-location-pick-btn")).to_be_disabled()

    # Refused in the end: that is said, and it can be asked for again.
    ask_for_a_restart()
    restarts.pop().fulfill(status=500, json={"ok": False})
    expect(result).to_have_text("重启请求失败")
    expect(result).to_have_class(re.compile(r"\bis-error\b"))
    expect(confirm).to_be_enabled()
    expect(modal.locator("#storage-location-pick-btn")).to_be_enabled()
    cancel.click()
    expect(modal).to_be_hidden()
    # with the dialog closed by then, the line about the storage location says so
    ask_for_a_restart()
    cancel.click()
    expect(modal).to_be_hidden()
    restarts.pop().fulfill(status=500, json={"ok": False})
    expect(mock_page.locator("#storage-location-status")).to_have_text("重启请求失败")
    expect(manage).to_be_enabled()

    # Accepted in the end, with the dialog long closed: the page goes into maintenance all the same.
    ask_for_a_restart()
    cancel.click()
    expect(modal).to_be_hidden()
    restarts.pop().fulfill(json={"ok": True, "result": "restart_initiated", "selected_root": target, "target_root": target})
    overlay = mock_page.locator("#storage-location-overlay")
    expect(overlay).to_be_visible(timeout=10_000)
    expect(overlay.locator(".storage-location-close")).to_be_focused()
    assert restarts == []


@pytest.mark.frontend
def test_memory_browser_auxiliary_panels_use_existing_icon_assets(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.goto(f"{running_server}/memory_browser")

    close_buttons = mock_page.locator("[data-memory-panel-close]")
    expect(close_buttons).to_have_count(5)
    # the cross is a line icon that takes the colour of the library's close button, not a picture
    expect(close_buttons.locator("svg.nk-icon[aria-hidden='true']")).to_have_count(5)
    expect(close_buttons.locator("img")).to_have_count(0)
    # The little cat pictures that had to be pointed at to read what a switch does are gone; the words stand there.
    expect(mock_page.locator(".memory-aux-panel img[src='/static/icons/exclamation.png']")).to_have_count(0)

    # Pointed at, every close button (the drawer's too) says what it does, and says it in the language in use.
    closers = mock_page.locator("[data-memory-panel-close], #memory-lineage-drawer-close")
    expect(closers).to_have_count(6)
    for button in closers.all():
        expect(button).to_have_attribute("title", "关闭面板")
    mock_page.wait_for_function("window.i18next && window.i18next.isInitialized")
    mock_page.evaluate("() => window.i18next.changeLanguage('en')")
    for button in closers.all():
        expect(button).to_have_attribute("title", "Close panel")
        expect(button).to_have_attribute("aria-label", "Close panel")


@pytest.mark.frontend
def test_memory_browser_wide_workspace_keeps_roles_and_save_actions_in_view(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _use_classic_layout(mock_page)
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.set_viewport_size({"width": 1280, "height": 720})

    mock_page.goto(f"{running_server}/memory_browser?tab=recent")
    mock_page.wait_for_selector("#memory-file-list button.cat-btn", state="attached", timeout=10000)

    # Her, the tabs and "manage" share one row under the header; the role list stays folded behind her name.
    _assert_memory_layout(mock_page, bar="row")
    role_trigger = mock_page.locator("#memory-role-panel-trigger")
    expect(role_trigger).to_be_visible()
    expect(role_trigger).to_have_attribute("aria-expanded", "false")
    expect(role_trigger).to_have_text("测试猫娘", use_inner_text=True)
    expect(mock_page.locator("#memory-file-list button.cat-btn[aria-current='true']")).to_have_count(
        1,
        timeout=10000,
    )
    expect(mock_page.locator("#memory-her-face")).to_be_in_viewport()
    expect(mock_page.locator("#memory-manage-trigger")).to_be_in_viewport()
    expect(mock_page.locator("#memory-recent-refresh")).to_be_in_viewport()
    expect(mock_page.locator("#save-row")).to_be_in_viewport()
    expect(mock_page.locator("#save-memory-btn")).to_be_hidden()
    result = _run_and_observe_row_exit(mock_page, "#clear-memory-btn", 0)
    expect(mock_page.locator("#save-memory-btn")).to_be_in_viewport()
    assert result["elapsed"] <= 320
    assert result["scheduledDelays"]
    assert 300 in result["scheduledDelays"]
    expect(mock_page.locator("#save-status")).not_to_be_empty()
    expect(mock_page.locator("#save-status")).to_be_in_viewport()
    assert mock_page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )


@pytest.mark.frontend
def test_memory_browser_wide_role_button_toggles_the_full_sidebar(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.set_viewport_size({"width": 1280, "height": 720})
    mock_page.goto(f"{running_server}/memory_browser")

    trigger = mock_page.locator("#memory-role-panel-trigger")
    sidebar = mock_page.locator("#memory-role-sidebar")
    panel = mock_page.locator("#memory-role-panel")
    expect(mock_page.locator("#memory-file-list .cat-btn[aria-current='true']")).to_have_count(
        1,
        timeout=10000,
    )
    expect(trigger).to_be_visible()
    expect(trigger).to_have_attribute("aria-expanded", "false")
    expect(sidebar).to_be_hidden()

    def workspace() -> dict:
        return mock_page.evaluate(
            """
            () => {
                const bar = document.getElementById('memory-bar').getBoundingClientRect();
                const editor = document.querySelector('.editor').getBoundingClientRect();
                return {
                    barHeight: bar.height,
                    editorTop: editor.top,
                    editorLeft: editor.left,
                    editorWidth: editor.width,
                    noPageOverflow:
                        document.documentElement.scrollWidth
                        <= document.documentElement.clientWidth,
                };
            }
            """
        )

    closed_workspace = workspace()

    # Wide windows used to fold a whole role column away. Now the list is a popup under her name:
    # it floats over the page and the workspace does not move.
    trigger.click()
    expect(trigger).to_have_attribute("aria-expanded", "true")
    expect(sidebar).to_be_visible()
    expect(panel).to_be_visible()
    expect(mock_page.locator("body.memory-browser-page")).not_to_have_attribute(
        "data-memory-sidebar",
        re.compile(r".*"),
    )
    assert workspace() == closed_workspace
    _settle_animations(panel)
    popup = mock_page.evaluate(
        """
        () => {
            const panel = document.getElementById('memory-role-panel').getBoundingClientRect();
            const trigger = document.getElementById('memory-role-panel-trigger').getBoundingClientRect();
            return {
                floats: getComputedStyle(document.getElementById('memory-role-panel')).position === 'fixed',
                belowName: panel.top >= trigger.bottom && panel.top - trigger.bottom <= 9,
                alignedWithName: Math.abs(panel.left - trigger.left) <= 1,
                insideViewport: panel.right <= window.innerWidth - 12 && panel.bottom <= window.innerHeight - 12,
            };
        }
        """
    )
    assert popup == {
        "floats": True,
        "belowName": True,
        "alignedWithName": True,
        "insideViewport": True,
    }

    trigger.click()
    expect(trigger).to_have_attribute("aria-expanded", "false")
    expect(sidebar).to_be_hidden()
    assert workspace() == closed_workspace

    trigger.click()
    expect(sidebar).to_be_visible()
    mock_page.locator(".nk-page-header__title").click()
    expect(trigger).to_have_attribute("aria-expanded", "false")
    expect(sidebar).to_be_hidden()


@pytest.mark.frontend
@pytest.mark.parametrize(
    ("width", "height"),
    [(720, 560), (768, 600), (839, 600), (1280, 720)],
)
def test_memory_browser_compact_role_panel_reuses_selection_and_restores_focus(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
    width: int,
    height: int,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.set_viewport_size({"width": width, "height": height})
    mock_page.emulate_media(reduced_motion="no-preference")

    mock_page.goto(f"{running_server}/memory_browser?tab=recent")
    selected_role = mock_page.locator("#memory-file-list button.cat-btn[aria-current='true']")
    expect(selected_role).to_have_count(1, timeout=10000)
    expect(mock_page.locator("#memory-role-sidebar")).to_be_hidden()
    expect(mock_page.locator("#memory-recent-refresh")).to_be_in_viewport()
    expect(mock_page.locator("#memory-compact-current-role-name")).not_to_be_empty()
    expect(mock_page.locator("#save-row")).to_be_in_viewport()

    trigger = mock_page.locator("#memory-role-panel-trigger")
    panel = mock_page.locator("#memory-role-panel")
    expect(trigger).to_be_visible()
    expect(trigger).to_be_in_viewport()
    expect(trigger).to_have_attribute("aria-expanded", "false")
    expect(panel).to_be_hidden()

    trigger.click()
    expect(panel).to_be_visible()
    expect(trigger).to_have_attribute("aria-expanded", "true")
    expect(panel).to_have_css("transform", "none")
    _settle_animations(panel)
    geometry = mock_page.evaluate(
        """
        () => {
            const panel = document.getElementById('memory-role-panel');
            const trigger = document.getElementById('memory-role-panel-trigger');
            const panelRect = panel.getBoundingClientRect();
            const triggerRect = trigger.getBoundingClientRect();
            const isHit = (element) => {
                const rect = element.getBoundingClientRect();
                const hit = document.elementFromPoint(
                    rect.left + rect.width / 2,
                    rect.top + rect.height / 2,
                );
                return element.contains(hit);
            };
            return {
                panelBelowName: panelRect.top >= triggerRect.bottom,
                panelStartsAtName:
                    Math.abs(panelRect.left - triggerRect.left) <= 1 && panelRect.width <= 321,
                panelInsideViewport:
                    panelRect.right <= window.innerWidth && panelRect.bottom <= window.innerHeight - 12,
                triggerHit: isHit(trigger),
                guideHit: isHit(document.getElementById('memory-guide-trigger')),
                // No desktop host in this test, so the export entry is disabled and takes no hits:
                // check by geometry that the popup leaves it uncovered.
                exportClear: (() => {
                    const rect = document.getElementById('memory-export-logs-trigger').getBoundingClientRect();
                    return rect.bottom <= panelRect.top || rect.left >= panelRect.right
                        || rect.right <= panelRect.left || rect.top >= panelRect.bottom;
                })(),
                settingsHit: isHit(document.getElementById('memory-settings-trigger')),
            };
        }
        """
    )
    assert geometry == {
        "panelBelowName": True,
        "panelStartsAtName": True,
        "panelInsideViewport": True,
        "triggerHit": True,
        "guideHit": True,
        "exportClear": True,
        "settingsHit": True,
    }

    trigger.click()
    expect(panel).to_be_hidden()
    expect(trigger).to_have_attribute("aria-expanded", "false")
    expect(trigger).to_be_focused()

    trigger.click()
    with mock_page.expect_request("**/api/memory/recent_file?**"):
        selected_role.click()
    expect(panel).to_be_hidden()

    trigger.click()
    mock_page.keyboard.press("Escape")
    expect(panel).to_be_hidden()
    expect(trigger).to_be_focused()

    trigger.click()
    mock_page.mouse.click(width - 20, 120)
    expect(panel).to_be_hidden()
    result = _run_and_observe_row_exit(mock_page, "#clear-memory-btn", 0)
    expect(mock_page.locator("#save-memory-btn")).to_be_in_viewport()
    assert result["elapsed"] <= 320
    assert result["scheduledDelays"]
    assert 300 in result["scheduledDelays"]
    expect(mock_page.locator("#save-status")).not_to_be_empty()
    expect(mock_page.locator("#save-status")).to_be_in_viewport()
    assert mock_page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )


@pytest.mark.frontend
@pytest.mark.parametrize("count", [1, 2])
def test_memory_browser_short_role_list_fits_with_source_tooltip(
    mock_page: Page, running_server: str, seed_memory_file, count: int,
):
    _install_ready_memory_browser_routes(
        mock_page, seed_memory_file, recent_files=["recent_测试猫娘.json", "recent_另一位.json"][:count],
    )
    mock_page.set_viewport_size({"width": 1280, "height": 800})
    mock_page.goto(f"{running_server}/memory_browser")
    roles = mock_page.locator("#memory-file-list")
    expect(roles.locator('.cat-btn[aria-current="true"]')).to_have_count(1, timeout=10000)
    sources = roles.locator(".memory-role-source")
    expect(sources).to_have_count(count)
    _open_role_list(mock_page)
    _settle_animations(mock_page.locator("#memory-role-panel"))

    overflow = "list => list.scrollHeight - list.clientHeight"
    assert roles.evaluate(overflow) == 0
    tooltip = sources.last.locator(".memory-role-source-tooltip")
    sources.last.hover()
    expect(tooltip).to_be_visible()
    expect(tooltip).to_be_in_viewport(ratio=1)
    assert roles.evaluate(overflow) == 0
    roles.locator(".cat-btn").last.hover()
    expect(tooltip).to_be_hidden()


@pytest.mark.frontend
def test_memory_browser_role_name_scrolls_only_while_source_takes_its_space(
    mock_page: Page, running_server: str, seed_memory_file,
):
    name = "测试来源提示前后名字宽度变化"
    _install_ready_memory_browser_routes(
        mock_page, seed_memory_file, recent_files=[f"recent_{name}.json"], current_catgirl=name,
    )
    mock_page.goto(f"{running_server}/memory_browser")
    role = mock_page.locator('#memory-file-list .cat-btn[aria-current="true"]')
    expect(role.locator(".memory-role-source")).to_have_count(1, timeout=10000)
    _open_role_list(mock_page)
    _settle_animations(mock_page.locator("#memory-role-panel"))

    # Moving between the name and its source never leaves the button.
    overflow = re.compile(r"\bis-name-overflowing\b")
    role.hover()
    expect(role).not_to_have_class(overflow)
    label = role.locator(".memory-role-name")
    width = label.evaluate("el => el.clientWidth")
    source = role.locator(".memory-role-source")
    # Sample on entry, before the tooltip delay expires, even if the test runner is busy.
    source.evaluate("""el => el.addEventListener('pointerenter', () => {
        el.dataset.entryWidth = el.closest('button').querySelector('.memory-role-name').clientWidth;
    }, { once: true })""")
    source.hover()
    assert source.get_attribute("data-entry-width") == str(width)
    expect(role).to_have_class(overflow)
    assert label.evaluate(
        """name => parseFloat(name.style.getPropertyValue('--memory-role-name-shift'))
            === name.parentElement.clientWidth - name.scrollWidth"""
    )
    role.hover()
    expect(role).not_to_have_class(overflow)


@pytest.mark.frontend
@pytest.mark.parametrize("motion", ["reduce", "no-preference"])
def test_memory_browser_keyboard_focus_keeps_role_name_width(
    mock_page: Page, running_server: str, seed_memory_file, motion: str,
):
    name = "Commander Alexandra W"
    mock_page.emulate_media(reduced_motion=motion)
    _install_ready_memory_browser_routes(
        mock_page, seed_memory_file, recent_files=[f"recent_{name}.json", "recent_另一位.json"],
        current_catgirl=name, card_origins={name: "steam", "另一位": "steam"},
    )
    mock_page.goto(f"{running_server}/memory_browser")
    roles = mock_page.locator("#memory-file-list")
    role = roles.locator('.cat-btn[aria-current="true"]')
    expect(role.locator(".memory-role-source.is-steam")).to_have_count(1, timeout=10000)
    trigger = mock_page.locator("#memory-role-panel-trigger")
    trigger.focus()
    mock_page.keyboard.press("Enter")
    _settle_animations(mock_page.locator("#memory-role-panel"))
    label = role.locator(".memory-role-name")
    width = label.evaluate("el => el.clientWidth")
    mock_page.keyboard.press("Tab")
    expect(role).to_be_focused()
    _settle_animations(role.locator(".memory-role-name-viewport"))
    assert label.evaluate("el => el.clientWidth") == width
    assert label.evaluate("el => el.scrollWidth <= el.clientWidth")
    source = role.locator(".memory-role-source-tooltip")
    expect(source).to_be_visible()
    assert label.evaluate("el => el.getBoundingClientRect().bottom") <= source.bounding_box()["y"]
    assert roles.evaluate("list => list.scrollHeight === list.clientHeight")
    # Waiting for the tooltip to disappear would miss a bubble flashing over the previous name.
    source.evaluate("""el => document.addEventListener('focusin', () => {
        el.dataset.onBlur = getComputedStyle(el).visibility;
    }, { once: true })""")
    mock_page.keyboard.press("Tab")
    expect(roles.locator('.cat-btn[data-catname="另一位"]')).to_be_focused()
    assert source.get_attribute("data-on-blur") == "hidden"
    if motion == "reduce":
        trigger.focus()
        role.locator(".memory-role-source").hover()
        expect(source).to_be_visible()
        expect(role).to_have_class(re.compile(r"\bis-name-overflowing\b"))
        expect(label).to_have_css("text-overflow", "ellipsis")
        expect(label).to_have_css("animation-name", "none")


@pytest.mark.frontend
def test_memory_browser_compact_role_panel_stays_inside_low_viewport(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _install_ready_memory_browser_routes(
        mock_page,
        seed_memory_file,
        recent_files=[
            "recent_测试猫娘.json",
            *[f"recent_角色{index}.json" for index in range(1, 9)],
        ],
    )
    mock_page.set_viewport_size({"width": 720, "height": 300})

    mock_page.goto(f"{running_server}/memory_browser")
    expect(mock_page.locator("#memory-file-list button.cat-btn[aria-current='true']")).to_have_count(
        1,
        timeout=10000,
    )
    trigger = mock_page.locator("#memory-role-panel-trigger")
    panel = mock_page.locator("#memory-role-panel")
    trigger.click()
    expect(panel).to_be_visible()
    _settle_animations(panel)

    geometry = mock_page.evaluate(
        """
        () => {
            const panelRect = document.getElementById('memory-role-panel').getBoundingClientRect();
            const triggerRect = document.getElementById('memory-role-panel-trigger').getBoundingClientRect();
            const list = document.getElementById('memory-file-list');
            return {
                panelBelowName: panelRect.top >= triggerRect.bottom,
                panelWithinViewport: panelRect.bottom <= window.innerHeight - 12,
                listScrollsInside: list.scrollHeight > list.clientHeight,
            };
        }
        """
    )
    assert geometry == {
        "panelBelowName": True,
        "panelWithinViewport": True,
        "listScrollsInside": True,
    }
    first = panel.locator(".cat-btn").first
    first.hover()
    scrollbar = panel.locator(".nk-floatbar--y.is-on")
    expect(scrollbar).to_be_visible()
    row = first.bounding_box()
    assert row["x"] + row["width"] <= scrollbar.bounding_box()["x"]


@pytest.mark.frontend
def test_memory_browser_role_list_hands_the_focus_back_after_a_keyboard_pick(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """Picking a role with the keyboard folds the list away and leaves the focus on the button that opened it."""
    _install_ready_memory_browser_routes(
        mock_page, seed_memory_file, recent_files=["recent_测试猫娘.json", "recent_另一位.json"],
    )
    mock_page.goto(f"{running_server}/memory_browser?tab=recent", wait_until="networkidle")
    expect(mock_page.locator("#memory-file-list button.cat-btn[aria-current='true']")).to_have_count(1, timeout=10000)
    trigger = mock_page.locator("#memory-role-panel-trigger")
    panel = mock_page.locator("#memory-role-panel")
    other = mock_page.locator("#memory-file-list button.cat-btn[data-catname='另一位']")
    # the page selected the current role by itself as it opened: that moved no focus anywhere
    assert mock_page.evaluate("document.activeElement === document.body")

    trigger.focus()
    mock_page.keyboard.press("Enter")
    expect(panel).to_be_visible()
    for _ in range(12):
        if other.evaluate("button => button === document.activeElement"):
            break
        mock_page.keyboard.press("Tab")
    expect(other).to_be_focused()
    with mock_page.expect_request("**/api/memory/recent_file?**"):
        mock_page.keyboard.press("Enter")
    expect(panel).to_be_hidden()
    expect(mock_page.locator("#memory-compact-current-role-name")).to_have_text("另一位")
    # the list is gone, and the focus is not lost with it: Tab goes on from her name
    expect(trigger).to_be_focused()


@pytest.mark.frontend
@pytest.mark.parametrize("answer", ["cancel", "discard", "save"])
@pytest.mark.parametrize("picked_with", ["keyboard", "mouse"])
def test_memory_browser_role_pick_through_the_unsaved_question_ends_where_a_plain_pick_does(
    mock_page: Page, running_server: str, seed_memory_file, answer, picked_with,
):
    """The "switch role?" question comes in between, and the focus still ends where it would have without it."""
    _install_ready_memory_browser_routes(
        mock_page, seed_memory_file, recent_files=["recent_测试猫娘.json", "recent_另一位.json"],
    )
    mock_page.goto(f"{running_server}/memory_browser?tab=recent", wait_until="networkidle")
    trigger = mock_page.locator("#memory-role-panel-trigger")
    panel = mock_page.locator("#memory-role-panel")
    dialog = mock_page.locator("#memory-unsaved-switch-dialog")
    name = mock_page.locator("#memory-compact-current-role-name")
    expect(name).to_have_text("测试猫娘", timeout=10000)

    def row(role: str):
        return mock_page.locator(f"#memory-file-list button.cat-btn[data-catname='{role}']")

    def pick(role: str) -> None:
        if picked_with == "mouse":
            trigger.click()
            expect(panel).to_be_visible()
            row(role).click()
            return
        trigger.focus()
        mock_page.keyboard.press("Enter")
        expect(panel).to_be_visible()
        for _ in range(12):
            if row(role).evaluate("button => button === document.activeElement"):
                break
            mock_page.keyboard.press("Tab")
        expect(row(role)).to_be_focused()
        mock_page.keyboard.press("Enter")

    def where_the_focus_is() -> str:
        return mock_page.evaluate("document.activeElement === document.body ? 'page' : document.activeElement.id")

    # with nothing to save, the role is switched at once; where that leaves the focus is what the question is held to
    pick("另一位")
    expect(name).to_have_text("另一位")
    expect(panel).to_be_hidden()
    plain = where_the_focus_is()
    assert plain == ("memory-role-panel-trigger" if picked_with == "keyboard" else "page")
    expect(mock_page.locator(RECENT_NOTE)).to_contain_text("这是测试备忘录内容。", timeout=5000)

    _edit_memo(mock_page).fill("改了一半还没保存的一段话")
    expect(mock_page.locator("#memory-unsaved-status")).to_be_visible()
    pick("测试猫娘")
    expect(dialog).to_be_visible()
    expect(mock_page.locator("#memory-unsaved-switch-cancel")).to_be_focused()
    button = mock_page.locator(f"#memory-unsaved-switch-{answer}")
    if picked_with == "mouse":
        button.click()
    else:
        for _ in range(3):
            if button.evaluate("button => button === document.activeElement"):
                break
            mock_page.keyboard.press("Tab")
        expect(button).to_be_focused()
        mock_page.keyboard.press("Enter")
    expect(dialog).to_be_hidden()
    if answer == "cancel":
        # nothing was switched: the list is still there, with the focus on the row that was picked
        expect(panel).to_be_visible()
        expect(row("测试猫娘")).to_be_focused()
        expect(name).to_have_text("另一位")
        return
    expect(name).to_have_text("测试猫娘")
    expect(panel).to_be_hidden()
    assert where_the_focus_is() == plain


@pytest.mark.frontend
@pytest.mark.parametrize(("height", "fits"), [(240, False), (300, False), (600, True)])
def test_memory_browser_manage_menu_stays_reachable_in_a_low_window(
    mock_page: Page, running_server: str, seed_memory_file, height, fits,
):
    """With a role picked, every row of the manage menu can be reached and used, however low the window is.

    Too low for the menu, it ends at the window's edge and scrolls inside itself; with room it is simply whole.
    """
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.set_viewport_size({"width": 720, "height": height})
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    expect(mock_page.locator("#memory-compact-current-role-name")).to_have_text("测试猫娘", timeout=10000)
    menu = mock_page.locator("#memory-manage-menu")
    # the imprint tab's own entry sits last, under the four that are always there
    last = mock_page.locator("#memory-manage-extra button")
    expect(last).to_have_text("刷新星团名称", timeout=10000)
    _open_manage_menu(mock_page)
    _settle_animations(menu)

    def geometry() -> dict:
        return mock_page.evaluate(
            """
            () => {
                const menu = document.getElementById('memory-manage-menu');
                const box = menu.getBoundingClientRect();
                const last = menu.querySelector('#memory-manage-extra button').getBoundingClientRect();
                const hit = document.elementFromPoint(last.left + last.width / 2, last.top + last.height / 2);
                return {
                    endsInsideWindow: box.bottom <= window.innerHeight,
                    scrollsInside: menu.scrollHeight > menu.clientHeight,
                    lastRowInSight: last.top >= box.top && last.bottom <= box.bottom,
                    lastRowTakesThePointer: Boolean(hit && hit.closest('#memory-manage-extra button')),
                    // reaching for a row must not drag the page itself upwards under its fixed frame
                    pageStaysPut: Math.round(document.querySelector('.container-header').getBoundingClientRect().top) === 0,
                };
            }
            """
        )

    assert geometry() == {
        "endsInsideWindow": True,
        "scrollsInside": not fits,
        "lastRowInSight": fits,
        "lastRowTakesThePointer": fits,
        "pageStaysPut": True,
    }
    last.scroll_into_view_if_needed()
    assert geometry() == {
        "endsInsideWindow": True,
        "scrollsInside": not fits,
        "lastRowInSight": True,
        "lastRowTakesThePointer": True,
        "pageStaysPut": True,
    }
    # and the rows can be used from there: the last one sends its request ...
    asked: list = []
    mock_page.route(
        "**/api/memory/star_map/label_clusters/**",
        lambda route: (asked.append(route.request.url), route.fulfill(json={"success": True})),
    )
    with mock_page.expect_request("**/api/memory/star_map/label_clusters/**"):
        last.click()
    expect(menu).to_be_hidden()
    assert len(asked) == 1
    # ... and "import", above it, opens its panel
    _open_manage_menu(mock_page)
    mock_page.locator("#memory-import-trigger").click()
    expect(mock_page.locator("#memory-import-panel")).to_be_visible()
    assert mock_page.evaluate(
        "Math.round(document.querySelector('.container-header').getBoundingClientRect().top)"
    ) == 0

    # a window with room shows the whole menu, as before
    mock_page.keyboard.press("Escape")
    mock_page.set_viewport_size({"width": 1240, "height": 800})
    _open_manage_menu(mock_page)
    assert menu.evaluate("menu => menu.scrollHeight <= menu.clientHeight")


@pytest.mark.frontend
def test_memory_browser_manage_menu_entry_keeps_the_focus_through_a_background_refresh(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """The last row is a new button after every repaint: the focus moves to the new one, or to the manage button if it is gone."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    star_map = {"payload": _star_map_payload()}
    mock_page.route("**/api/memory/star_map/**", lambda route: route.fulfill(json=star_map["payload"]))
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    trigger = mock_page.locator("#memory-manage-trigger")
    menu = mock_page.locator("#memory-manage-menu")
    relabel = mock_page.locator("#memory-manage-extra button")
    expect(relabel).to_have_text("刷新星团名称", timeout=10000)

    def refresh() -> None:
        # both answers of one refresh (the overview and the star map) repaint the panel: wait for the two of them
        relabel.evaluate("button => { button.dataset.stale = '1'; }")
        with mock_page.expect_response("**/api/memory/star_map/**"), mock_page.expect_response("**/api/memory/overview/**"):
            mock_page.evaluate("() => { window.nekoMemoryImprint.refresh(); }")
        mock_page.wait_for_load_state("networkidle")
        expect(mock_page.locator("#memory-manage-extra [data-stale]")).to_have_count(0)

    _open_manage_menu(mock_page)
    relabel.focus()
    refresh()
    expect(menu).to_be_visible()
    expect(relabel).to_be_focused()

    # the refresh finds no clusters any more, so the row does not come back
    star_map["payload"] = {"success": True, "ready": False, "embedded_count": 3, "min_required": 15, "points": [], "clusters": []}
    refresh()
    expect(relabel).to_have_count(0)
    expect(trigger).to_be_focused()

    # a refresh while the focus is somewhere else does not fetch it
    star_map["payload"] = _star_map_payload()
    mock_page.locator("#memory-tab-profile").focus()
    with mock_page.expect_response("**/api/memory/star_map/**"):
        mock_page.evaluate("() => { window.nekoMemoryImprint.refresh(); }")
    expect(relabel).to_have_count(1)
    expect(mock_page.locator("#memory-tab-profile")).to_be_focused()


@pytest.mark.frontend
def test_memory_browser_manage_menu_keeps_the_focus_somewhere_after_every_entry(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """An entry that repaints itself away hands the focus to the manage button; one that opens a panel leaves it there."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    held: list = []
    mock_page.route("**/api/memory/star_map/label_clusters/**", lambda route: held.append(route))
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    trigger = mock_page.locator("#memory-manage-trigger")
    menu = mock_page.locator("#memory-manage-menu")
    relabel = mock_page.locator("#memory-manage-extra button")
    expect(relabel).to_have_text("刷新星团名称", timeout=10000)

    # "refresh cluster names" repaints the panel at once, and with it the very button that was pressed
    trigger.focus()
    mock_page.keyboard.press("Enter")
    expect(menu).to_be_visible()
    relabel.focus()
    mock_page.keyboard.press("Enter")
    expect(menu).to_be_hidden()
    expect(trigger).to_be_focused()
    for _ in range(50):
        if held:
            break
        mock_page.wait_for_timeout(100)
    assert len(held) == 1
    held.pop().fulfill(json={"success": True})
    expect(mock_page.locator("#memory-imprint-toast-slot")).to_contain_text("星团名称已更新")
    # the answer repainted the panel once more: the focus is still where it was put
    expect(trigger).to_be_focused()

    # an entry that opens a floating panel puts the focus into that panel, and it is left there
    mock_page.keyboard.press("Enter")
    expect(menu).to_be_visible()
    mock_page.locator("#memory-import-trigger").focus()
    mock_page.keyboard.press("Enter")
    expect(menu).to_be_hidden()
    expect(mock_page.locator("#memory-import-panel")).to_be_focused()
    mock_page.keyboard.press("Escape")

    # and so does one that opens the side window
    _open_manage_menu(mock_page)
    mock_page.locator("#memory-vault-trigger").focus()
    mock_page.keyboard.press("Enter")
    expect(menu).to_be_hidden()
    expect(mock_page.locator("#memory-side-panel")).to_be_focused()


CARD_FACE_PNG = Path(__file__).parents[2] / "static/default/card_faces/YUI.png"


def _serve_card_faces(page: Page, names: list) -> None:
    """Answer the card face list with these names, and every card face with one picture from the source tree."""
    page.route("**/api/characters/card-faces", lambda route: route.fulfill(json={"success": True, "names": names}))
    page.route(
        "**/api/characters/catgirl/*/card-face",
        lambda route: route.fulfill(status=200, content_type="image/png", path=str(CARD_FACE_PNG)),
    )


def _hold_her_face_fallback_timers(page: Page) -> None:
    """Keep the round face's fallback timers from firing by themselves, so that a test decides when they come due.

    Every timer of that length set by the page's main script is recorded in ``window.heldFaceTimers`` with its
    callback; whether it was cleared since is recorded too.
    """
    js = (Path(__file__).parents[2] / "static/js/memory_browser.js").read_text(encoding="utf-8")
    delay = int(re.search(r"const MEMORY_HER_FACE_SETTLE_AFTER_MS = (\d+);", js).group(1))
    page.add_init_script(
        """(() => {
            const delay = %d;
            const setTimer = window.setTimeout.bind(window);
            const clearTimer = window.clearTimeout.bind(window);
            window.heldFaceTimers = [];
            window.setTimeout = (callback, ms, ...rest) => {
                const mine = ms === delay && typeof callback === 'function'
                    && String(new Error().stack).includes('/static/js/memory_browser.js');
                if (!mine) return setTimer(callback, ms, ...rest);
                // a real timer id, of a timer that never comes due on its own
                const held = { id: setTimer(() => {}, 2 ** 30), callback, cleared: false };
                window.heldFaceTimers.push(held);
                return held.id;
            };
            window.clearTimeout = (id) => {
                const held = window.heldFaceTimers.find(timer => timer.id === id);
                if (held) held.cleared = true;
                return clearTimer(id);
            };
        })()""" % delay
    )


@pytest.mark.frontend
def test_memory_browser_her_face_belongs_to_the_latest_selection(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """However fast the role is changed, the round face ends up with the last role's picture and nothing else."""
    first, second = "测试猫娘", "另一位"
    _install_ready_memory_browser_routes(
        mock_page, seed_memory_file, recent_files=[f"recent_{first}.json", f"recent_{second}.json"],
    )
    _serve_card_faces(mock_page, [first, second])
    _hold_her_face_fallback_timers(mock_page)
    mock_page.emulate_media(reduced_motion="no-preference")
    mock_page.goto(f"{running_server}/memory_browser?tab=recent", wait_until="networkidle")
    # a picture that fades in never finishes by itself here: the test says when it has
    mock_page.add_style_tag(content="#memory-her-face img { animation-duration: 600s !important; }")
    face = mock_page.locator("#memory-her-face")
    pictures = face.locator("img")
    expect(face).to_have_attribute("data-state", "image", timeout=10000)

    def whose() -> list:
        # whose pictures are in the round frame, the one underneath first
        return pictures.evaluate_all(
            "nodes => nodes.map(node => decodeURIComponent(node.dataset.herImage).split('/').at(-2))"
        )

    def pick(name: str) -> None:
        _open_role_list(mock_page)
        mock_page.locator(f"#memory-file-list button.cat-btn[data-catname='{name}']").click()
        expect(mock_page.locator("#memory-compact-current-role-name")).to_have_text(name)

    def fallback_timers() -> list:
        return mock_page.evaluate("window.heldFaceTimers.map(timer => timer.cleared)")

    def come_due(cleared_too: bool = False) -> None:
        # let the fallback timers run out: the ones still set, or every one ever set
        mock_page.evaluate(
            "all => window.heldFaceTimers.filter(timer => all || !timer.cleared).forEach(timer => timer.callback())",
            cleared_too,
        )

    assert whose() == [first] and fallback_timers() == []

    # the second role's picture is fading in over the first one's when the first role is picked again: the
    # picture wanted is the one underneath, so the one on top of it goes
    pick(second)
    expect(pictures).to_have_count(2)
    assert whose() == [first, second]
    pick(first)
    expect(pictures).to_have_count(1)
    assert whose() == [first]
    # the second picture's fallback timer comes due after that: it is no longer its turn to tidy up
    come_due()
    assert whose() == [first]
    expect(face).to_have_attribute("data-state", "image")

    # twice within the fallback's delay: the second role's picture has faded in and tidied up, its fallback
    # timer has not come due yet, and the first role is picked again
    pick(second)
    expect(pictures).to_have_count(2)
    pictures.last.dispatch_event("animationend")
    expect(pictures).to_have_count(1)
    assert whose() == [second]
    # the fade-in finished, so the timer standing in for it is called off
    assert fallback_timers()[-1] is True
    pick(first)
    expect(pictures).to_have_count(2)
    assert whose() == [second, first]
    pictures.last.dispatch_event("animationend")
    expect(pictures).to_have_count(1)
    assert whose() == [first]
    # whatever is still due, and even a timer that was called off, cannot take the current picture away
    come_due()
    assert whose() == [first]
    come_due(cleared_too=True)
    assert whose() == [first]
    expect(face).to_have_attribute("data-state", "image")
    expect(mock_page.locator("#memory-compact-current-role-name")).to_have_text(first)


@pytest.mark.frontend
def test_memory_browser_her_card_asks_again_after_the_card_face_list_failed(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """A card face list that could not be fetched is not remembered as "she has no card face"."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    _serve_card_faces(mock_page, ["测试猫娘"])
    asked: list = []
    list_is_down = {"now": True}

    def card_faces(route):
        asked.append(list_is_down["now"])
        if list_is_down["now"]:
            route.fulfill(status=500, json={"success": False, "error": "busy"})
        else:
            route.fulfill(json={"success": True, "names": ["测试猫娘"]})

    mock_page.route("**/api/characters/card-faces", card_faces)
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    panel = mock_page.locator("#memory-panel-imprint")
    expect(panel.locator(".imprint-spread")).to_be_visible(timeout=10_000)
    _turn_imprint_page(mock_page, "letter")
    card = panel.locator(".imprint-her-card")
    # the list is down: the round face and her card both show the star that stands for "no picture"
    expect(mock_page.locator("#memory-her-face")).to_have_attribute("data-state", "empty")
    expect(card).not_to_have_class(re.compile(r"\bhas-image\b"))
    expect(card.locator("img")).to_have_count(0)
    assert asked and all(asked)

    # the list is back. The panel is painted again (here: the language changed) and her card asks again
    list_is_down["now"] = False
    mock_page.evaluate("() => window.dispatchEvent(new Event('localechange'))")
    expect(card).to_have_class(re.compile(r"\bhas-image\b"))
    assert asked[-1] is False
    # only a list that was fetched and does not name her means "no card face", and that answer is kept
    answered = len(asked)
    mock_page.evaluate("() => window.dispatchEvent(new Event('localechange'))")
    expect(card).to_have_class(re.compile(r"\bhas-image\b"))
    assert len(asked) == answered


@pytest.mark.frontend
@pytest.mark.parametrize(
    ("width", "height", "bar"),
    [
        (720, 560, "folded"),
        (839, 600, "folded"),
        (840, 600, "folded"),
        (1079, 720, "folded"),
        (1080, 720, "row"),
        (1240, 560, "row"),
    ],
)
def test_memory_browser_role_layout_uses_exact_two_state_boundary(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
    width: int,
    height: int,
    bar: str,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.set_viewport_size({"width": width, "height": height})

    mock_page.goto(f"{running_server}/memory_browser")
    expect(mock_page.locator("#memory-file-list .cat-btn[aria-current='true']")).to_have_count(
        1,
        timeout=10000,
    )
    _assert_memory_layout(mock_page, bar=bar)


def _assert_memory_layout(page: Page, bar: str) -> None:
    """The role list is a popup at every width; ``bar`` says how the bar under the header sits.

    ``row``: her, the four tabs and "manage" on one row (window at least 1080 wide). ``folded``: her
    and "manage" on the first row, the tabs on a second one.
    """
    assert bar in {"row", "folded"}
    expect(page.locator("body.memory-browser-page")).to_have_attribute(
        "data-memory-layout",
        "compact",
    )
    expect(page.locator("#memory-role-panel-trigger")).to_be_visible()
    assert page.locator("#memory-role-panel-trigger").get_attribute("aria-expanded") == "false"
    expect(page.locator("#memory-role-panel")).to_be_hidden()
    if bar == "row" and page.locator(".memory-wave").is_visible():
        who = page.locator("#memory-role-panel-trigger").bounding_box()
        manage = page.locator("#memory-manage-trigger").bounding_box()
        assert manage["y"] + manage["height"] < who["y"]
        # The orbit uses a zero-size anchor, so check the actual bounds of all four tabs.
        tabs = page.locator("#memory-view-tabs [role=tab]")
        expect(tabs).to_have_count(4)
        for tab in tabs.all():
            rect = tab.bounding_box()
            assert who["x"] + who["width"] <= rect["x"]
            assert rect["x"] + rect["width"] <= manage["x"]
        assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
        return
    page.wait_for_function(
        """
        (bar) => {
            const who = document.getElementById('memory-role-panel-trigger').getBoundingClientRect();
            const tabs = document.getElementById('memory-view-tabs').getBoundingClientRect();
            return (tabs.top >= who.bottom - 1) === (bar === 'folded');
        }
        """,
        arg=bar,
    )
    geometry = page.evaluate(
        """
        () => {
            const rect = selector => document.querySelector(selector).getBoundingClientRect();
            const bar = rect('#memory-bar');
            const who = rect('#memory-role-panel-trigger');
            const tabs = rect('#memory-view-tabs');
            const manage = rect('#memory-manage-trigger');
            const editor = rect('.editor');
            const folded = tabs.top >= who.bottom - 1;
            return {
                manageOnFirstRow: manage.top < who.bottom && manage.bottom > who.top,
                manageAtTheEnd: bar.right - manage.right <= 32 && manage.right <= bar.right,
                nothingOverlaps: folded
                    ? who.right <= manage.left
                    : who.right <= tabs.left && tabs.right <= manage.left,
                barInsideViewport: bar.left >= 0 && bar.right <= window.innerWidth,
                panelsBelowBar: Math.abs(editor.top - bar.bottom) <= 1
                    && Math.abs(window.innerHeight - editor.bottom) <= 1,
                leftColumnGone: document.getElementById('memory-her-col') === null,
            };
        }
        """
    )
    assert geometry == {
        "manageOnFirstRow": True,
        "manageAtTheEnd": True,
        "nothingOverlaps": True,
        "barInsideViewport": True,
        "panelsBelowBar": True,
        "leftColumnGone": True,
    }
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )


@pytest.mark.frontend
def test_memory_browser_responsive_breakpoint_does_not_use_view_transition(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.add_init_script(
        """
        (() => {
            window.__memoryLayoutTransitionCalls = 0;
            document.startViewTransition = update => {
                window.__memoryLayoutTransitionCalls += 1;
                update();
                return {
                    finished: Promise.resolve(),
                    skipTransition() {},
                };
            };
        })();
        """
    )
    mock_page.set_viewport_size({"width": 1080, "height": 720})

    mock_page.goto(f"{running_server}/memory_browser")
    expect(mock_page.locator("#memory-file-list .cat-btn[aria-current='true']")).to_have_count(
        1,
        timeout=10000,
    )
    _assert_memory_layout(mock_page, bar="row")
    mock_page.evaluate(
        """
        () => {
            window.__memoryResponsiveClassSnapshots = [];
            const body = document.body;
            window.__memoryResponsiveClassObserver = new MutationObserver(() => {
                window.__memoryResponsiveClassSnapshots.push(body.className);
            });
            window.__memoryResponsiveClassObserver.observe(body, {
                attributes: true,
                attributeFilter: ['class', 'data-memory-layout', 'data-memory-sidebar'],
            });
        }
        """
    )

    mock_page.set_viewport_size({"width": 1079, "height": 720})

    _assert_memory_layout(mock_page, bar="folded")
    mock_page.set_viewport_size({"width": 1080, "height": 720})

    _assert_memory_layout(mock_page, bar="row")
    assert mock_page.evaluate("window.__memoryLayoutTransitionCalls") == 0
    # Crossing the boundary is plain CSS: the script neither stages a transition on <body>
    # nor rewrites the layout attributes.
    snapshots = mock_page.evaluate(
        """
        () => {
            window.__memoryResponsiveClassObserver.disconnect();
            return window.__memoryResponsiveClassSnapshots;
        }
        """
    )
    assert not any("is-memory-" in value for value in snapshots), snapshots
    expect(mock_page.locator("body.memory-browser-page")).not_to_have_class(
        re.compile(r"\bis-memory-(?:layout|responsive|manual-sidebar)-")
    )


@pytest.mark.frontend
def test_memory_browser_responsive_transition_reverses_without_snapshot_restart(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.add_init_script(
        """
        (() => {
            window.__memoryLayoutTransitionCalls = 0;
            document.startViewTransition = update => {
                window.__memoryLayoutTransitionCalls += 1;
                update();
                return {
                    finished: Promise.resolve(),
                    skipTransition() {},
                };
            };
        })();
        """
    )
    mock_page.set_viewport_size({"width": 1080, "height": 720})
    mock_page.goto(f"{running_server}/memory_browser")
    expect(mock_page.locator("#memory-file-list .cat-btn[aria-current='true']")).to_have_count(
        1,
        timeout=10000,
    )
    _assert_memory_layout(mock_page, bar="row")

    # Back and forth across the boundary without waiting in between, with the role popup open.
    mock_page.locator("#memory-role-panel-trigger").click()
    expect(mock_page.locator("#memory-role-panel")).to_be_visible()
    for width in (1079, 1080, 1079, 1080):
        mock_page.set_viewport_size({"width": width, "height": 720})
    mock_page.wait_for_function(
        """
        () => {
            const panel = document.getElementById('memory-role-panel').getBoundingClientRect();
            const trigger = document.getElementById('memory-role-panel-trigger').getBoundingClientRect();
            const tabs = document.getElementById('memory-view-tabs').getBoundingClientRect();
            return tabs.top < trigger.bottom - 1
                && document.getElementById('memory-role-panel').getAnimations().every(animation => animation.playState === 'finished')
                && Math.abs(panel.left - trigger.left) <= 1
                && panel.top >= trigger.bottom && panel.top - trigger.bottom <= 9;
        }
        """
    )
    # The popup followed her name to its new place and is still the one open thing.
    expect(mock_page.locator("#memory-role-panel-trigger")).to_have_attribute("aria-expanded", "true")
    mock_page.keyboard.press("Escape")
    _assert_memory_layout(mock_page, bar="row")
    expect(mock_page.locator("body.memory-browser-page")).not_to_have_class(
        re.compile(r"\bis-memory-(?:layout|responsive|manual-sidebar)-")
    )
    assert mock_page.evaluate("window.__memoryLayoutTransitionCalls") == 0


@pytest.mark.frontend
def test_memory_browser_manual_wide_sidebar_toggle_uses_live_layout_transition(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.add_init_script(
        """
        (() => {
            window.__memoryLayoutTransitionCalls = 0;
            document.startViewTransition = update => {
                window.__memoryLayoutTransitionCalls += 1;
                update();
                return {
                    finished: Promise.resolve(),
                    skipTransition() {},
                };
            };
        })();
        """
    )
    mock_page.set_viewport_size({"width": 1280, "height": 720})

    mock_page.goto(f"{running_server}/memory_browser")
    expect(mock_page.locator("#memory-file-list .cat-btn[aria-current='true']")).to_have_count(
        1,
        timeout=10000,
    )
    _assert_memory_layout(mock_page, bar="row")
    mock_page.evaluate(
        """
        () => {
            window.__memoryManualSidebarClassSnapshots = [];
            const body = document.body;
            window.__memoryManualSidebarObserver = new MutationObserver(() => {
                window.__memoryManualSidebarClassSnapshots.push(body.className);
            });
            window.__memoryManualSidebarObserver.observe(body, {
                attributes: true,
                attributeFilter: ['class'],
            });
        }
        """
    )

    trigger = mock_page.locator("#memory-role-panel-trigger")
    expect(trigger).to_have_attribute("aria-label", "角色列表 · 测试猫娘")
    expect(trigger).to_contain_text("测试猫娘")
    # Opening is settled in the same task as the click: there is no staged collapse any more.
    open_start = mock_page.evaluate(
        """
        () => {
            const trigger = document.getElementById('memory-role-panel-trigger');
            trigger.click();
            return {
                ariaExpanded: trigger.getAttribute('aria-expanded'),
                panelHidden: document.getElementById('memory-role-panel').hidden,
                sidebarState: document.body.dataset.memorySidebar || null,
                staged: /\\bis-memory-(?:manual-sidebar|responsive)-/.test(document.body.className),
                marksOpen: document.body.classList.contains('memory-role-panel-open'),
            };
        }
        """
    )
    assert open_start == {
        "ariaExpanded": "true",
        "panelHidden": False,
        "sidebarState": None,
        "staged": False,
        "marksOpen": True,
    }
    expect(mock_page.locator("#memory-role-sidebar")).to_be_visible()

    trigger.click()
    expect(mock_page.locator("#memory-role-sidebar")).to_be_hidden()
    expect(trigger).to_have_attribute("aria-expanded", "false")
    expect(trigger).to_contain_text("测试猫娘")
    snapshots = mock_page.evaluate(
        """
        () => {
            window.__memoryManualSidebarObserver.disconnect();
            return window.__memoryManualSidebarClassSnapshots;
        }
        """
    )
    assert any("memory-role-panel-open" in value for value in snapshots)
    assert not any("is-memory-manual-sidebar-" in value for value in snapshots), snapshots
    assert not any("is-memory-responsive-" in value for value in snapshots), snapshots
    assert mock_page.evaluate("window.__memoryLayoutTransitionCalls") == 0


@pytest.mark.frontend
def test_memory_browser_wide_collapsed_sidebar_has_hover_preview_without_reflow(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.add_init_script(
        "window.localStorage.setItem('neko_tutorial_memory_browser', 'true')"
    )
    mock_page.set_viewport_size({"width": 1000, "height": 700})

    mock_page.goto(f"{running_server}/memory_browser")
    expect(mock_page.locator("#memory-file-list .cat-btn[aria-current='true']")).to_have_count(
        1,
        timeout=10000,
    )
    _assert_memory_layout(mock_page, bar="folded")

    trigger = mock_page.locator("#memory-role-panel-trigger")
    sidebar = mock_page.locator("#memory-role-sidebar")
    editor = mock_page.locator(".editor")
    body = mock_page.locator("body.memory-browser-page")

    # The left-edge hover preview is retired together with the fixed role column: there is no
    # invisible strip to hit, and no pointer path along the left edge opens the list.
    expect(mock_page.locator("#memory-role-hover-target")).to_have_count(0)
    expect(mock_page.locator(".left-column")).to_have_count(0)
    editor_box = editor.bounding_box()
    assert editor_box is not None

    mock_page.evaluate(
        """
        () => {
            const move = new MouseEvent('mousemove', { bubbles: true, clientX: 80, clientY: 200 });
            Object.defineProperty(move, 'movementX', { value: 100 });
            document.dispatchEvent(move);
            document.dispatchEvent(new MouseEvent('mouseleave', { clientX: 0, clientY: 300, relatedTarget: null }));
            document.dispatchEvent(new MouseEvent('mouseenter', { clientX: 0, clientY: 300 }));
        }
        """
    )
    mock_page.mouse.move(2, 300)
    mock_page.mouse.move(40, 300)
    mock_page.wait_for_timeout(200)
    expect(sidebar).to_be_hidden()
    expect(trigger).to_have_attribute("aria-expanded", "false")
    expect(body).not_to_have_class(re.compile(r"\bis-memory-role-hover-preview-open\b"))

    # The list opens from her name only, floats over the page and leaves the editor where it was.
    trigger.click()
    expect(sidebar).to_be_visible()
    expect(trigger).to_have_attribute("aria-expanded", "true")
    open_editor_box = editor.bounding_box()
    assert open_editor_box is not None
    assert open_editor_box["x"] == pytest.approx(editor_box["x"], abs=0.5)
    assert open_editor_box["width"] == pytest.approx(editor_box["width"], abs=0.5)
    role_list_box = mock_page.locator("#memory-file-list").bounding_box()
    selected_role_box = mock_page.locator(
        "#memory-file-list .cat-btn[aria-current='true']"
    ).bounding_box()
    assert role_list_box is not None
    assert selected_role_box is not None
    assert selected_role_box["y"] >= role_list_box["y"] - 0.5

    # Hovering does not close it either: only a click outside, Escape or her name do.
    editor.hover()
    mock_page.wait_for_timeout(200)
    expect(sidebar).to_be_visible()
    mock_page.evaluate("window.dispatchEvent(new Event('blur'))")
    mock_page.wait_for_timeout(180)
    expect(sidebar).to_be_visible()
    mock_page.keyboard.press("Escape")
    expect(sidebar).to_be_hidden()
    expect(trigger).to_be_focused()

    mock_page.set_viewport_size({"width": 839, "height": 700})
    _assert_memory_layout(mock_page, bar="folded")


@pytest.mark.frontend
def test_memory_browser_manual_sidebar_does_not_require_view_transition(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.add_init_script(
        """
        (() => {
            Object.defineProperty(document, 'startViewTransition', {
                configurable: true,
                value: undefined,
            });
        })();
        """
    )
    mock_page.set_viewport_size({"width": 1280, "height": 720})

    mock_page.goto(f"{running_server}/memory_browser")
    expect(mock_page.locator("#memory-file-list .cat-btn[aria-current='true']")).to_have_count(
        1,
        timeout=10000,
    )
    _assert_memory_layout(mock_page, bar="row")

    trigger = mock_page.locator("#memory-role-panel-trigger")
    trigger.click()
    expect(mock_page.locator("#memory-role-sidebar")).to_be_visible()
    trigger.click()
    expect(mock_page.locator("#memory-role-sidebar")).to_be_hidden()
    mock_page.set_viewport_size({"width": 900, "height": 720})
    _assert_memory_layout(mock_page, bar="folded")
    expect(mock_page.locator("body.memory-browser-page")).not_to_have_class(
        re.compile(r"\bis-memory-(?:layout|responsive|manual-sidebar)-")
    )


@pytest.mark.frontend
def test_memory_browser_compact_drawer_coalesces_position_measurement(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.set_viewport_size({"width": 839, "height": 600})

    mock_page.goto(f"{running_server}/memory_browser")
    expect(mock_page.locator("#memory-file-list .cat-btn[aria-current='true']")).to_have_count(
        1,
        timeout=10000,
    )
    _assert_memory_layout(mock_page, bar="folded")
    # The popup hangs under her name and the floating panels under the page header: both anchors
    # are measured together, once per frame.
    mock_page.evaluate(
        """
        (() => {
            window.__memoryRolePanelPositionReads = { name: 0, header: 0 };
            const watch = (element, key) => {
                const original = element.getBoundingClientRect.bind(element);
                element.getBoundingClientRect = () => {
                    window.__memoryRolePanelPositionReads[key] += 1;
                    return original();
                };
            };
            watch(document.getElementById('memory-role-panel-trigger'), 'name');
            watch(document.querySelector('.container-header'), 'header');
        })()
        """
    )

    burst = """
        Promise.all([
            ...Array.from({ length: 5 }, () => window.dispatchEvent(new Event('resize'))),
            new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))),
        ])
        """
    mock_page.evaluate(burst)
    # The shared measurement also positions settings/guide/import panels, so it
    # runs while the role popup is closed, but burst events coalesce.
    assert mock_page.evaluate("window.__memoryRolePanelPositionReads") == {"name": 1, "header": 1}

    mock_page.locator("#memory-role-panel-trigger").click()
    expect(mock_page.locator("#memory-role-panel")).to_be_visible()
    mock_page.evaluate("window.__memoryRolePanelPositionReads = { name: 0, header: 0 }")
    mock_page.evaluate(burst)

    assert mock_page.evaluate("window.__memoryRolePanelPositionReads") == {"name": 1, "header": 1}
    panel = mock_page.locator("#memory-role-panel")
    assert panel.evaluate(
        "element => element.style.getPropertyValue('--memory-role-panel-top')"
    ).endswith("px")
    assert panel.evaluate(
        "element => element.style.getPropertyValue('--memory-role-panel-left')"
    ).endswith("px")
    assert mock_page.evaluate(
        "document.body.style.getPropertyValue('--memory-floating-panel-top')"
    ).endswith("px")


@pytest.mark.frontend
def test_memory_browser_manual_sidebar_rapidly_reverses_without_stuck_state(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.set_viewport_size({"width": 1280, "height": 720})

    mock_page.goto(f"{running_server}/memory_browser")
    expect(mock_page.locator("#memory-file-list .cat-btn[aria-current='true']")).to_have_count(
        1,
        timeout=10000,
    )
    _assert_memory_layout(mock_page, bar="row")
    trigger = mock_page.locator("#memory-role-panel-trigger")
    panel = mock_page.locator("#memory-role-panel")
    body = mock_page.locator("body.memory-browser-page")

    def state() -> dict:
        return mock_page.evaluate(
            """
            () => {
                const trigger = document.getElementById('memory-role-panel-trigger');
                const panel = document.getElementById('memory-role-panel');
                return {
                    expanded: trigger.getAttribute('aria-expanded'),
                    hidden: panel.hidden,
                    isOpen: panel.classList.contains('is-open'),
                    marksOpen: document.body.classList.contains('memory-role-panel-open'),
                    staged: /\\bis-memory-(?:manual-sidebar|responsive)-/.test(document.body.className),
                };
            }
            """
        )

    closed = {"expanded": "false", "hidden": True, "isOpen": False, "marksOpen": False, "staged": False}
    opened = {"expanded": "true", "hidden": False, "isOpen": True, "marksOpen": True, "staged": False}

    # Clicks faster than any animation: every click lands on a settled state.
    mock_page.evaluate(
        """
        () => {
            const trigger = document.getElementById('memory-role-panel-trigger');
            trigger.click();
            trigger.click();
        }
        """
    )
    assert state() == closed
    mock_page.evaluate(
        """
        () => {
            const trigger = document.getElementById('memory-role-panel-trigger');
            trigger.click();
            trigger.click();
            trigger.click();
        }
        """
    )
    assert state() == opened
    expect(panel).to_be_visible()

    # Leaving the page (or a cancelled attempt to) finds nothing half-done to commit.
    mock_page.evaluate("window.dispatchEvent(new Event('beforeunload'))")
    assert state() == opened
    trigger.click()
    assert state() == closed
    expect(panel).to_be_hidden()

    trigger.click()
    mock_page.evaluate("window.dispatchEvent(new Event('pagehide'))")
    expect(body).not_to_have_class(re.compile(r"\bis-memory-(?:manual-sidebar|responsive)-"))
    mock_page.keyboard.press("Escape")
    assert state() == closed
    trigger.click()
    assert state() == opened


@pytest.mark.frontend
def test_memory_browser_manual_sidebar_respects_reduced_motion(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.emulate_media(reduced_motion="reduce")
    mock_page.set_viewport_size({"width": 1280, "height": 720})

    mock_page.goto(f"{running_server}/memory_browser")
    expect(mock_page.locator("#memory-file-list .cat-btn[aria-current='true']")).to_have_count(
        1,
        timeout=10000,
    )
    _assert_memory_layout(mock_page, bar="row")
    trigger = mock_page.locator("#memory-role-panel-trigger")
    panel = mock_page.locator("#memory-role-panel")
    trigger.click()
    expect(mock_page.locator("#memory-role-sidebar")).to_be_visible()
    expect(panel).to_have_css("animation-name", "none")
    trigger.click()
    expect(mock_page.locator("#memory-role-sidebar")).to_be_hidden()

    mock_page.emulate_media(reduced_motion="no-preference")
    trigger.click()
    expect(panel).to_be_visible()
    expect(panel).not_to_have_css("animation-name", "none")
    mock_page.emulate_media(reduced_motion="reduce")
    expect(panel).to_be_visible()
    expect(panel).to_have_css("animation-name", "none")
    expect(trigger).to_have_attribute("aria-expanded", "true")

    css = (
        Path(__file__).parents[2] / "static/css/memory_browser.css"
    ).read_text(encoding="utf-8")
    reduced_motion_css = css.rsplit("@media (prefers-reduced-motion: reduce)", 1)[1]
    assert "body.memory-browser-page .memory-her-who" in reduced_motion_css
    # what comes and goes (the role list, the "manage" menu, the panels) stands still in one place, for all of them
    panels_css = (
        Path(__file__).parents[2] / "static/css/memory_browser_panels.css"
    ).read_text(encoding="utf-8")
    assert "body.memory-browser-page .nk-surface-enter" in panels_css.rsplit("@media (prefers-reduced-motion: reduce)", 1)[1]
    assert "animation: none" in reduced_motion_css
    assert "transition: none" in reduced_motion_css


@pytest.mark.frontend
def test_memory_browser_runtime_reduced_motion_commits_pending_sidebar_toggle(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.set_viewport_size({"width": 1280, "height": 720})

    mock_page.goto(f"{running_server}/memory_browser")
    expect(mock_page.locator("#memory-file-list .cat-btn[aria-current='true']")).to_have_count(
        1,
        timeout=10000,
    )
    _assert_memory_layout(mock_page, bar="row")

    # Reduced motion switched on right after a click: the popup is already fully open (nothing was
    # pending), it only stops animating; closing it works as before.
    trigger = mock_page.locator("#memory-role-panel-trigger")
    trigger.click()
    expect(trigger).to_have_attribute("aria-expanded", "true")

    mock_page.emulate_media(reduced_motion="reduce")

    expect(mock_page.locator("#memory-role-sidebar")).to_be_visible()
    expect(mock_page.locator("#memory-role-panel")).to_have_css("animation-name", "none")
    expect(mock_page.locator("body.memory-browser-page")).not_to_have_class(
        re.compile(r"\bis-memory-(?:manual-sidebar|responsive)-")
    )
    trigger.click()
    expect(mock_page.locator("#memory-role-sidebar")).to_be_hidden()
    expect(trigger).to_have_attribute("aria-expanded", "false")


@pytest.mark.frontend
def test_memory_browser_cancelled_beforeunload_commits_pending_sidebar_toggle(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.set_viewport_size({"width": 1280, "height": 720})

    mock_page.goto(f"{running_server}/memory_browser")
    expect(mock_page.locator("#memory-file-list .cat-btn[aria-current='true']")).to_have_count(
        1,
        timeout=10000,
    )
    _assert_memory_layout(mock_page, bar="row")

    trigger = mock_page.locator("#memory-role-panel-trigger")
    trigger.click()
    expect(mock_page.locator("#memory-role-sidebar")).to_be_visible()

    # A leave attempt that the user cancels changes nothing: the popup stays as the click left it
    # and keeps answering to her name, Escape and outside clicks.
    mock_page.evaluate(
        "window.dispatchEvent(new Event('beforeunload', { cancelable: true }))"
    )

    expect(mock_page.locator("#memory-role-sidebar")).to_be_visible()
    expect(trigger).to_have_attribute("aria-expanded", "true")
    expect(mock_page.locator("body.memory-browser-page")).not_to_have_class(
        re.compile(r"\bis-memory-(?:manual-sidebar|responsive)-")
    )
    mock_page.locator(".nk-page-header__title").click()
    expect(mock_page.locator("#memory-role-sidebar")).to_be_hidden()
    expect(trigger).to_have_attribute("aria-expanded", "false")


@pytest.mark.frontend
def test_memory_browser_beforeunload_blocks_unsaved_memory_changes(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.goto(f"{running_server}/memory_browser?tab=recent")
    expect(mock_page.locator("#memory-file-list .cat-btn[aria-current='true']")).to_have_count(
        1,
        timeout=10000,
    )

    memo = _edit_memo(mock_page)
    memo.evaluate(
        """
        element => {
            element.focus();
            element.value = '仍在输入中的备忘录';
            element.dispatchEvent(new Event('input', { bubbles: true }));
        }
        """
    )
    assert memo.evaluate("element => document.activeElement === element") is True
    expect(mock_page.locator("#memory-unsaved-status")).to_be_visible()

    result = mock_page.evaluate(
        """
        () => {
            const event = new Event('beforeunload', { cancelable: true });
            const dispatched = window.dispatchEvent(event);
            return {
                defaultPrevented: event.defaultPrevented,
                dispatched,
            };
        }
        """
    )

    assert result == {
        "defaultPrevented": True,
        "dispatched": False,
    }


@pytest.mark.frontend
@pytest.mark.parametrize(
    ("partial_import", "edit_during_import", "refresh_failure"),
    [
        (False, False, False),
        (True, False, False),
        (False, True, False),
        (False, False, True),
    ],
)
def test_external_import_refreshes_open_memory_after_persisting(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
    partial_import: bool,
    edit_during_import: bool,
    refresh_failure: bool,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    memory_content = {"value": seed_memory_file.read_text(encoding="utf-8")}
    request_counts = {"recent_files": 0, "recent_file": 0}
    commit_payloads = []

    def handle_recent_files(route):
        request_counts["recent_files"] += 1
        route.fulfill(
            status=200,
            content_type="application/json",
            json={"files": ["recent_测试猫娘.json"]},
        )

    def handle_recent_file(route):
        request_counts["recent_file"] += 1
        route.fulfill(
            status=200,
            content_type="application/json",
            json={"content": memory_content["value"]},
        )

    def handle_preview(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "success": True,
                "character_name": "测试猫娘",
                "counts": {"persona": 0, "facts": 1, "daily": 0},
                "warning_count": 0,
                "warnings": [],
                "persona_fusion_calls": 0,
                "persona_candidate_tokens": 0,
                "daily_extraction_calls": 0,
                "daily_candidate_tokens": 0,
            },
        )

    def handle_commit(route):
        commit_payloads.append(route.request.post_data_json)
        memory_content["value"] = json.dumps(
            [
                {
                    "type": "system",
                    "data": {"content": "先前对话的备忘录: 导入后立即可见。"},
                }
            ],
            ensure_ascii=False,
        )
        if partial_import:
            route.fulfill(
                status=500,
                content_type="application/json",
                json={
                    "success": False,
                    "error_code": "external_import_partial",
                    "partial_import": {
                        "added_persona": 0,
                        "added_facts": 1,
                        "character_name": "测试猫娘",
                    },
                },
            )
            return
        route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "success": True,
                "character_name": "测试猫娘",
                "added_persona": 0,
                "added_facts": 1,
                "skipped_duplicates": 0,
                "warning_count": 0,
            },
        )

    mock_page.unroute("**/api/memory/recent_files")
    mock_page.unroute("**/api/memory/recent_file?**")
    mock_page.route("**/api/memory/recent_files", handle_recent_files)
    mock_page.route("**/api/memory/recent_file?**", handle_recent_file)
    mock_page.route("**/api/memory/external_import/preview", handle_preview)
    mock_page.route("**/api/memory/external_import/commit", handle_commit)

    mock_page.goto(f"{running_server}/memory_browser?tab=recent")
    mock_page.wait_for_function("window.i18next && window.i18next.isInitialized")
    mock_page.evaluate("() => window.i18next.changeLanguage('zh-TW')")
    mock_page.evaluate(
        "() => { window.i18n = { language: '   ', on: () => undefined }; }"
    )
    memo = mock_page.locator(f"{RECENT_NOTE} .recent-note-sheet")
    expect(memo).to_contain_text("这是测试备忘录内容。", timeout=10000)
    if edit_during_import or refresh_failure:
        mock_page.evaluate(
            """({ editDuringImport, refreshFailure }) => {
                window.showConfirm = async () => {
                    if (editDuringImport) {
                        document.querySelector('#memory-recent-note .recent-note-pen').click();
                        const memo = document.querySelector('#memory-recent-note .memo-textarea');
                        memo.value = '导入期间的未保存编辑。';
                        memo.dispatchEvent(new Event('input', { bubbles: true }));
                    }
                    if (refreshFailure) {
                        document.getElementById('memory-file-list').remove();
                    }
                    return true;
                };
            }""",
            {
                "editDuringImport": edit_during_import,
                "refreshFailure": refresh_failure,
            },
        )

    _open_auxiliary_panel(mock_page, "import")
    mock_page.locator("#external-memory-files").set_input_files(
        {
            "name": "MEMORY.md",
            "mimeType": "text/markdown",
            "buffer": b"# imported memory",
        }
    )
    expect(mock_page.locator("#external-memory-import-btn")).to_be_enabled()
    mock_page.locator("#external-memory-import-btn").click()
    if not (edit_during_import or refresh_failure):
        # the question is the shared dialog: what comes in, for whom, and the button says the same
        dialog = mock_page.locator(".modal-overlay .modal-dialog")
        expect(dialog.locator(".modal-body")).to_contain_text("0 條人設和 1 條事實")
        expect(dialog.locator(".modal-btn-primary")).to_have_text("匯入到测试猫娘")
        assert commit_payloads == []
        dialog.locator(".modal-btn-primary").click()

    expected_status = "is-error" if partial_import else "is-success"
    expect(mock_page.locator("#external-memory-import-status")).to_have_class(
        re.compile(rf"\b{expected_status}\b"),
        timeout=10000,
    )
    expected_memo = "导入后立即可见。"
    if edit_during_import:
        expected_memo = "导入期间的未保存编辑。"
    elif refresh_failure:
        expected_memo = "这是测试备忘录内容。"
    if edit_during_import:
        expect(mock_page.locator(f"{RECENT_NOTE} .memo-textarea")).to_have_value(expected_memo, timeout=10000)
    else:
        expect(memo).to_contain_text(expected_memo, timeout=10000)
    expect(mock_page.locator("#external-memory-files")).to_be_enabled()
    expect(mock_page.locator("#external-memory-format")).to_be_enabled()
    assert mock_page.evaluate("window._memoryImportInProgress") is False
    # The page locale is only an effective fallback. External import must not
    # submit it as an explicit per-character prompt locale.
    assert "language" not in commit_payloads[0]
    assert commit_payloads[0]["render_language"] == "zh-TW"
    if refresh_failure:
        assert request_counts["recent_files"] == 1
    else:
        assert request_counts["recent_files"] >= 2
    if edit_during_import:
        expect(mock_page.locator("#memory-unsaved-status")).to_be_visible()
    if edit_during_import or refresh_failure:
        assert request_counts["recent_file"] == 1
    else:
        assert request_counts["recent_file"] >= 2


@pytest.mark.frontend
def test_memory_browser_import_shows_what_was_picked_and_asks_in_the_shared_dialog(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """Files are picked or dropped, listed, and nothing is written before the dialog has been answered; its keys stay its own."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    commits: list = []
    mock_page.route("**/api/memory/external_import/preview", lambda route: route.fulfill(json={
        "success": True, "character_name": "测试猫娘", "counts": {"persona": 2, "facts": 5, "daily": 3}, "warning_count": 1,
        "warnings": [{"source_file": "MEMORY.md", "text": "可疑的一句", "patterns": ["override"]}],
        "persona_fusion_calls": 1, "persona_candidate_tokens": 100, "daily_extraction_calls": 3, "daily_candidate_tokens": 100,
    }))
    mock_page.route("**/api/memory/external_import/commit", lambda route: commits.append(route))
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    _open_auxiliary_panel(mock_page, "import")
    panel = mock_page.locator("#memory-import-panel")
    drop = panel.locator("#external-memory-drop")
    picked = panel.locator("#external-memory-picked")
    files = panel.locator("#external-memory-file-list > li")
    status = panel.locator("#external-memory-import-status")
    go = panel.locator("#external-memory-import-btn")
    expect(picked).to_be_hidden()

    # "Choose files" opens the browser's own picker.
    with mock_page.expect_file_chooser() as chooser:
        drop.locator("#external-memory-pick-btn").click()
    chooser.value.set_files([{"name": "MEMORY.md", "mimeType": "text/markdown", "buffer": b"# m" + b"x" * 3000}])
    expect(drop).to_be_hidden()
    expect(panel.locator("#external-memory-selection")).to_have_text("选好了 1 个文件")
    expect(files).to_have_text(["MEMORY.md3 KB"])
    expect(status).to_have_text("先给你看会导入几条，确认了才写进去")
    expect(go).to_be_enabled()
    # one lit button at a time: it is this one now
    expect(panel.locator(".nk-btn--primary:visible")).to_have_count(1)
    expect(go).to_be_focused()

    # Files dropped on the box count as picked.
    mock_page.locator("#external-memory-files").set_input_files([])
    expect(drop).to_be_visible()
    over = mock_page.evaluate(
        """() => {
            const drop = document.getElementById('external-memory-drop');
            const data = new DataTransfer();
            data.items.add(new File(['# one'], '2026-12-09 下雨天.md', { type: 'text/markdown' }));
            data.items.add(new File(['# two'], 'USER.md', { type: 'text/markdown' }));
            const send = type => drop.dispatchEvent(new DragEvent(type, { dataTransfer: data, bubbles: true, cancelable: true }));
            const taken = !send('dragover');
            const marked = drop.classList.contains('is-over');
            send('drop');
            return [taken, marked, drop.classList.contains('is-over')];
        }"""
    )
    assert over == [True, True, False]
    expect(files).to_have_count(2)
    expect(files.first.locator(".memory-import-file-name")).to_have_text("2026-12-09 下雨天.md")

    def ask():
        go.click()
        dialog = mock_page.locator(".modal-overlay .modal-dialog")
        expect(dialog.locator(".modal-title")).to_have_text("导入外部记忆")
        return dialog

    dialog = ask()
    for said in ("将 2 条人设和 5 条事实导入 测试猫娘？检测到 1 条可疑内容警告。", "每日日记（3 篇）", "- MEMORY.md: 可疑的一句 [override]"):
        expect(dialog.locator(".modal-body")).to_contain_text(said)
    expect(dialog.locator(".modal-btn-primary")).to_be_focused()
    # While it is up the choices below are frozen; Tab goes round in it and Escape closes it and nothing else.
    for control in ("#external-memory-repick-btn", "#external-memory-format", "#external-memory-files"):
        expect(mock_page.locator(control)).to_be_disabled()
    for key in ("Tab", "Tab", "Shift+Tab"):
        mock_page.keyboard.press(key)
        assert dialog.evaluate("node => node.contains(document.activeElement)"), key
    mock_page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    expect(panel).to_be_visible()
    expect(status).to_have_text("已取消导入")
    assert commits == []
    expect(go).to_be_focused()

    # Agreed: the progress is told where the note stood, and the panel cannot be left meanwhile.
    ask().locator(".modal-btn-primary").click()
    expect(status).to_have_class(re.compile(r"\bis-working\b"))
    expect(status).to_contain_text("正在融合记忆，请勿关闭本窗口或退出程序，否则导入会失败。")
    _wait_until_parked(mock_page, {"parked": commits})
    mock_page.keyboard.press("Escape")
    expect(panel).to_be_visible()
    commits[0].fulfill(json={
        "success": True, "character_name": "测试猫娘", "added_persona": 2, "added_facts": 5, "skipped_duplicates": 1, "warning_count": 0,
    })
    expect(status).to_have_text("已导入 2 条人设和 5 条事实，跳过 1 条重复内容。")
    expect(go).to_be_enabled()
    expect(go).to_be_focused()
    mock_page.keyboard.press("Escape")
    expect(panel).to_be_hidden()


def test_memory_browser_responsive_motion_static_performance_contract() -> None:
    project_root = Path(__file__).parents[2]
    css = (project_root / "static/css/memory_browser.css").read_text(encoding="utf-8")
    js = _memory_browser_source(project_root)
    template = (project_root / "templates/memory_browser.html").read_text(encoding="utf-8")

    # The role list is a popup under the name at every width. The fixed left column, its collapse
    # toggle and the left-edge hover preview are retired, together with their layout transitions.
    for retired in (
        "is-memory-responsive-",
        "is-memory-manual-sidebar-",
        "is-memory-role-hover-preview-open",
        'data-memory-layout="wide"',
        "data-memory-sidebar",
        ".left-column",
        "memory-role-hover-target",
        ".memory-utility-bar",
    ):
        assert retired not in css, retired
    for retired in (
        "MEMORY_RESPONSIVE_LAYOUT_MS",
        "memoryWideSidebarExpanded",
        "updateMemoryLayoutMode",
        "updateWideMemorySidebarExpanded",
        "runMemoryLayoutTransition",
        "setMemoryRoleHoverPreviewOpen",
        "memorySidebar",
        "memory-utility-bar",
    ):
        assert retired not in js, retired
    assert "memory-role-hover-target" not in template
    assert "data-memory-sidebar" not in template and "memorySidebar" not in template
    assert re.search(r"transition\s*:\s*all\b", css) is None
    assert "::view-transition" not in css
    assert "document.startViewTransition" not in js

    # One switch decides the layout, and it always matches.
    assert template.count("window.__memoryRoleCompactMediaQuery = 'all';") == 1
    assert "document.body.dataset.memoryLayout = 'compact';" in template
    assert "'(max-width: 839px)'" not in template
    assert "window.__memoryRoleCompactMediaQuery" in js
    open_panel = re.search(
        r"function setMemoryRolePanelOpen\(open, restoreFocus\)\s*\{(?P<body>[\s\S]*?)\n    \}",
        js,
    )
    assert open_panel is not None
    assert "isCompactRolePanelMode()" in open_panel.group("body")
    assert "memoryLayout" not in open_panel.group("body")

    # The popup hangs under the name button, the floating panels under the page header; both are
    # measured in one coalesced frame.
    position_sync = re.search(
        r"function syncMemoryRolePanelPosition\(\)\s*\{(?P<body>[\s\S]*?)\n    \}",
        js,
    )
    assert position_sync is not None
    assert "document.querySelector('.container-header')" in position_sync.group("body")
    assert "document.getElementById('memory-role-panel-trigger')" in position_sync.group("body")
    assert "--memory-floating-panel-top" in position_sync.group("body")
    assert "--memory-role-panel-top" in position_sync.group("body")
    assert "--memory-role-panel-left" in position_sync.group("body")
    position_scheduler = re.search(
        r"function scheduleMemoryRolePanelPositionSync\(\)\s*\{(?P<body>[\s\S]*?)\n    \}",
        js,
    )
    assert position_scheduler is not None
    assert "requestAnimationFrame" in position_scheduler.group("body")
    assert "trigger.getAttribute('aria-expanded') !== 'true'" not in position_scheduler.group("body")
    assert "window.addEventListener('resize', scheduleMemoryRolePanelPositionSync)" in js
    assert "window.addEventListener('localechange', scheduleMemoryRolePanelPositionSync)" in js
    assert "window.addEventListener('resize', syncMemoryRolePanelPosition)" not in js
    assert "new ResizeObserver(syncMemoryRolePanelPosition)" not in js
    assert "@media (max-width: 767px)" not in css
    assert "@media (max-width: 839px)" in css
    assert "var(--memory-floating-panel-top, 70px)" in css
    assert "var(--memory-floating-panel-top, 148px)" not in css
    assert "top: var(--memory-role-panel-top, 116px);" in css

    # The page takes its ground, scrollbars and focus ring from the style library.
    for own in ("::-webkit-scrollbar", "scrollbar-width", "scrollbar-color", "scrollbar-gutter", "base.css"):
        assert own not in css, own
    assert re.search(r"^\[data-theme=\"dark\"\]\s*\{", css, flags=re.M) is None
    assert '<body class="nk nk-standalone-page memory-browser-page"' in template
    assert 'class="container-header nk-page-header"' in template
    for sheet in ("neko-ui.css", "window_controls.css", "neko-page.css", "memory_browser.css"):
        assert f"/static/css/{sheet}?v=" in template, sheet
    assert template.index("/static/css/neko-ui.css") < template.index("/static/css/neko-page.css")
    assert template.index("/static/css/neko-page.css") < template.index("/static/css/memory_browser.css")
    assert "/static/neko-ui.js?v=" in template
    assert "/static/common_dialogs.js?v=" in template
    assert "dark-mode.css" not in template

    # One bar under the page header: her (the button that opens the role list), the four tabs,
    # "manage" with its small menu. Below 1080 wide the tabs fold to a second row.
    bar = template[template.index('<div id="memory-bar"'):template.index('<div class="main">')]
    order = [
        bar.index(marker)
        for marker in (
            'id="memory-role-panel-trigger"',
            'id="memory-her-face"',
            'id="memory-compact-current-role-name"',
            'id="memory-role-panel"',
            'id="memory-view-tabs"',
            'id="memory-manage-trigger"',
            'id="memory-manage-menu"',
            'id="memory-vault-trigger"',
            'id="memory-character-card-trigger"',
            'id="memory-visit-trigger"',
            'id="memory-import-trigger"',
            'id="memory-manage-extra"',
        )
    ]
    assert order == sorted(order)
    # The slot at the foot of the menu ships empty: the current tab's script fills it.
    assert '<div id="memory-manage-extra" class="memory-manage-extra"></div>' in bar
    assert css.count("@media (max-width: 1079px)") == 1

    # The left column of the abandoned layout, its page nav and its script are gone for good.
    for dropped in (
        "memory-her-col",
        "memory-her-card",
        "memory-her-stage",
        "memory-her-stats",
        "memory-page-nav",
        "memory_browser_sidebar",
        "nekoMemorySidebar",
        "memory_browser_screens",
        "nekoMemoryScreens",
    ):
        assert dropped not in template and dropped not in css and dropped not in js, dropped
    assert not (project_root / "static/js/memory_browser_sidebar.js").exists()

    # Her image comes from one replaceable function; the round face asks through the global.
    assert "window.nekoMemoryHer = { image: resolveMemoryHerImage };" in js
    render_face = re.search(
        r"function renderMemoryHerFace\(name\)\s*\{(?P<body>[\s\S]*?)\n    \}",
        js,
    )
    assert render_face is not None
    assert "window.nekoMemoryHer.image(name)" in render_face.group("body")
    assert "resolveMemoryHerImage(" not in render_face.group("body")

    # The imprint panel is a bare region: no padding, no frame, no scrolling of its own.
    imprint_panel = re.search(
        r"body\.memory-browser-page #memory-panel-imprint \{(?P<body>[^}]*)\}",
        css,
    )
    assert imprint_panel is not None
    for declaration in ("padding: 0;", "overflow: hidden;", "border: 0;", "background: none;", "box-shadow: none;"):
        assert declaration in imprint_panel.group("body"), declaration


def test_memory_browser_post_merge_cleanup_static_contract() -> None:
    project_root = Path(__file__).parents[2]
    js = _memory_browser_source(project_root)
    template = (project_root / "templates/memory_browser.html").read_text(encoding="utf-8")

    export_trigger = re.search(
        r'<button[^>]+id="memory-export-logs-trigger"[^>]*>',
        template,
    )
    assert export_trigger is not None
    assert 'data-i18n-title="memory.exportLogsReview"' in export_trigger.group(0)
    assert 'data-i18n-aria="memory.exportLogsAria"' in export_trigger.group(0)
    assert 'data-memory-export-label data-i18n="memory.exportLogs"' in template
    assert "statusState || window.t" not in js
    assert "document.querySelector('.tutorial-section .file-list-title')" not in js
    assert "pendingMemorySelection.li" not in js
    assert "pendingMemorySelection = { filename, catName }" in js
    # what each switch does is a line of its own under the name, and it is what the switch is described by
    for name, note in (("review", "autoReviewNote"), ("strong-memory", "strongMemoryNote")):
        assert f'id="{name}-toggle-hint" class="memory-panel-hint" data-i18n="memory.{note}"' in template
        assert f'aria-describedby="{name}-toggle-hint {name}-toggle-status"' in template


@pytest.mark.frontend
def test_memory_browser_small_panels_stay_readable_by_night(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    """Names, notes and the quiet controls of the small panels reach 4.5 against the ground they stand on, in the night theme."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.add_init_script("window.localStorage.setItem('neko-dark-mode', 'true')")
    mock_page.emulate_media(reduced_motion="reduce")
    mock_page.goto(f"{running_server}/memory_browser")
    assert mock_page.evaluate("document.documentElement.getAttribute('data-theme')") == "dark"

    contrast = """
        ([panel, selectors]) => {
            const numbers = color => color.match(/[0-9.]+/g).slice(0, 3).map(Number);
            const luminance = color => {
                const [r, g, b] = numbers(color).map(value => {
                    const channel = value / 255;
                    return channel <= 0.03928 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
                });
                return 0.2126 * r + 0.7152 * g + 0.0722 * b;
            };
            const ground = getComputedStyle(document.querySelector(panel)).backgroundColor;
            return { ground, ratios: selectors.map(selector => {
                const node = document.querySelector(panel + ' ' + selector);
                const [light, dark] = [luminance(getComputedStyle(node).color), luminance(ground)].sort((a, b) => b - a);
                return [selector, (light + 0.05) / (dark + 0.05)];
            }) };
        }
    """
    for name, selectors in (
        ("guide", [".memory-panel-hint", ".memory-guide-row .memory-panel-name", ".memory-guide-word", "#memory-guide-persona-title"]),
        ("settings", [".memory-settings-scope", ".memory-setting .memory-panel-name", ".memory-setting .memory-panel-hint", "#storage-current-root"]),
        ("import", ["#external-memory-target", ".memory-import-drop .memory-panel-note", "#external-memory-format", "#external-memory-import-status"]),
    ):
        _open_auxiliary_panel(mock_page, name)
        seen = mock_page.evaluate(contrast, [f"#memory-{name}-panel", selectors])
        assert seen["ground"] == _library_color(mock_page, "--nk-surface-solid")
        for selector, ratio in seen["ratios"]:
            assert ratio >= 4.5, (name, selector, ratio)
        mock_page.keyboard.press("Escape")


@pytest.mark.frontend
def test_memory_browser_dark_components_resolve_from_semantic_tokens(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.add_init_script("window.localStorage.setItem('neko-dark-mode', 'true')")

    mock_page.goto(f"{running_server}/memory_browser?tab=recent")
    expect(mock_page.locator("#memory-chat-edit .delete-btn")).to_have_count(2, timeout=10000)
    # something to save, so that the bar with the lit button is there to be read
    line = mock_page.locator('.chat-item[data-role="ai"] .chat-bubble')
    line.dblclick()
    mock_page.locator(".chat-bubble-inline-input").fill("夜里改过的一句")
    mock_page.keyboard.press("Control+Enter")
    memo = _edit_memo(mock_page)
    # the box she writes in is the library's text area: lit edge and a soft halo of it while the caret is inside
    _settle_animations(memo)
    expect(memo).to_have_css("border-top-color", _library_color(mock_page, "--nk-primary"))
    expect(memo).to_have_css("box-shadow", f"{_library_color(mock_page, '--nk-primary-soft')} 0px 0px 0px 4px")
    mock_page.evaluate("document.activeElement.blur()")
    mock_page.mouse.move(2, 2)
    _settle_animations(memo)
    # The page no longer carries night overrides of its own: every component below is painted with
    # the same rules by day and by night, through the variables of the style library. The role list is a popup now; open it so that its surface can be read.
    _open_role_list(mock_page)
    styles = mock_page.evaluate(
        """
        () => {
            const resolveToken = name => {
                const probe = document.createElement('span');
                probe.style.color = `var(${name})`;
                document.body.appendChild(probe);
                const value = getComputedStyle(probe).color;
                probe.remove();
                return value;
            };
            const read = (selector, property) => getComputedStyle(
                document.querySelector(selector)
            )[property];
            return {
                scopedBody: document.body.classList.contains('memory-browser-page'),
                tokens: {
                    sidebar: resolveToken('--nk-card'),
                    surface: resolveToken('--nk-surface-solid'),
                    surfaceSubtle: resolveToken('--nk-surface-2'),
                    controlRadius: getComputedStyle(document.documentElement)
                        .getPropertyValue('--nk-r-ctl').trim(),
                    text: resolveToken('--nk-ink'),
                    secondary: resolveToken('--nk-ink-2'),
                    tertiary: resolveToken('--nk-ink-3'),
                    border: resolveToken('--nk-line'),
                    accent: resolveToken('--nk-primary-ink'),
                    accentBrand: resolveToken('--nk-primary'),
                    accentForeground: resolveToken('--nk-primary-ink'),
                    onBrand: resolveToken('--nk-on-lit'),
                    danger: resolveToken('--nk-danger'),
                    dangerSoft: resolveToken('--nk-danger-soft'),
                    clearSurface: resolveToken('--nk-danger-soft'),
                },
                actual: {
                    retiredShell: document.querySelectorAll('.tips-container, .tip-text, .left-column').length,
                    countText: read('#memory-recent-count', 'color'),
                    fileListSurface: read('#memory-role-panel', 'backgroundColor'),
                    fileTitleText: read('#memory-role-panel-title', 'color'),
                    storageSectionSurface: read(
                        '#memory-settings-panel .storage-location-section',
                        'backgroundColor'
                    ),
                    storageSectionEdge: read(
                        '#memory-settings-panel .storage-location-section',
                        'borderTopColor'
                    ),
                    editorSurface: read('.editor', 'backgroundColor'),
                    noteSurface: read('.recent-note-sheet', 'backgroundColor'),
                    memoSurface: read('.memo-textarea', 'backgroundColor'),
                    memoText: read('.memo-textarea', 'color'),
                    memoResize: read('.memo-textarea', 'resize'),
                    herSurface: read('.chat-item[data-role="ai"] > .chat-bubble', 'backgroundColor'),
                    herText: read('.chat-item[data-role="ai"] > .chat-bubble', 'color'),
                    yourText: read('.chat-item[data-role="human"] > .chat-bubble', 'color'),
                    timeText: read('.chat-time', 'color'),
                    changedText: read('.chat-item.is-changed .recent-changed', 'color'),
                    barSurface: read('#memory-save-bar', 'backgroundColor'),
                    deleteText: read('.delete-btn', 'color'),
                    reviewTitle: read('.memory-setting .memory-panel-name', 'color'),
                },
            };
        }
        """
    )

    assert styles["scopedBody"] is True
    tokens = styles["tokens"]
    actual = styles["actual"]
    # The standing notice bar and the fixed role column are gone: the role list is a popup on the
    # opaque surface with a quiet group label.
    assert actual["retiredShell"] == 0
    assert actual["countText"] == tokens["secondary"]
    assert actual["fileListSurface"] == tokens["surface"]
    assert actual["fileTitleText"] == tokens["tertiary"]
    # the storage part of the settings is set off by a line, not by a box of its own
    assert actual["storageSectionSurface"] == "rgba(0, 0, 0, 0)"
    assert actual["storageSectionEdge"] == tokens["border"]
    # The panels sit straight on the page's glass; the editor is no card of its own any more.
    assert actual["editorSurface"] == "rgba(0, 0, 0, 0)"
    for opaque in ("noteSurface", "memoSurface", "herSurface", "barSurface"):
        assert actual[opaque] == tokens["surface"], opaque
    for ink in ("memoText", "herText", "yourText"):
        assert actual[ink] == tokens["text"], ink
    assert actual["memoResize"] == "none"
    assert actual["timeText"] == tokens["tertiary"]
    assert actual["changedText"] == tokens["accentForeground"]
    assert actual["deleteText"] == tokens["danger"]
    assert actual["reviewTitle"] == tokens["text"]
    _assert_looks_like_library(mock_page, "#clear-memory-btn", "nk-btn nk-btn--secondary nk-btn--sm")
    _assert_looks_like_library(mock_page, "#save-memory-btn", "nk-btn nk-btn--primary")
    # A button that cannot be pressed is the library's disabled one by night as well: no pale slab on the dark panel.
    expect(mock_page.locator("#external-memory-import-btn")).to_be_disabled()
    _assert_looks_like_library(mock_page, "#external-memory-import-btn", "nk-btn nk-btn--primary")


@pytest.mark.frontend
def test_memory_browser_contextual_delete_labels_and_quiet_panel_close(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)

    mock_page.goto(f"{running_server}/memory_browser?tab=recent")
    delete_buttons = mock_page.locator("#memory-chat-edit .delete-btn")
    expect(delete_buttons).to_have_count(2, timeout=10000)

    expect(mock_page.locator(".container-header h2")).to_have_attribute("aria-label", "记忆浏览")
    delete_labels = delete_buttons.evaluate_all(
        "buttons => buttons.map(button => button.getAttribute('aria-label'))"
    )
    assert delete_labels == [
        "删除 我 的第 1 条记忆",
        "删除 测试猫娘 的第 2 条记忆",
    ]
    delete_sizes = delete_buttons.evaluate_all(
        "buttons => buttons.map(button => ({ width: button.offsetWidth, height: button.offsetHeight }))"
    )
    assert delete_sizes == [
        {"width": 32, "height": 32},
        {"width": 32, "height": 32},
    ]

    _open_auxiliary_panel(mock_page, "settings")
    close_button = mock_page.locator("#memory-settings-panel .memory-aux-panel-close")
    expect(close_button).to_be_visible()
    expect(mock_page.locator("#memory-settings-panel")).to_be_focused()
    quiet_style = close_button.evaluate(
        "button => ({ background: getComputedStyle(button).backgroundColor, border: getComputedStyle(button).borderTopWidth })"
    )
    assert quiet_style == {
        "background": "rgba(0, 0, 0, 0)",
        "border": "0px",
    }

    # pointed at, it is the close button of every window in the product: a soft danger ground under a danger cross
    ground = _library_color(mock_page, "--nk-danger-soft")
    assert ground != "rgba(0, 0, 0, 0)"
    close_button.hover()
    expect(close_button).to_have_css("background-color", ground)
    expect(close_button).to_have_css("color", _library_color(mock_page, "--nk-danger"))


@pytest.mark.frontend
def test_memory_browser_current_personality_reset_requests_home_reselect(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    request_log = []

    def handle_reselect(route):
        request_log.append({
            "url": route.request.url,
            "method": route.request.method,
        })
        route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "success": True,
                "state": {
                    "status": "completed",
                    "handled_at": "2026-04-29T12:00:00Z",
                    "manual_reselect_character_name": "测试猫娘",
                    "manual_reselect_requested_at": "2026-04-29T12:10:00Z",
                },
            },
        )

    mock_page.route("**/api/characters/persona-reselect-current", handle_reselect)
    mock_page.goto(f"{running_server}/memory_browser")
    _open_auxiliary_panel(mock_page, "guide")
    # It is about the character the app is using now, which need not be the one being looked at: the title names her.
    expect(mock_page.locator("#memory-guide-persona-title")).to_have_text("测试猫娘的性格")
    with mock_page.expect_response(
        lambda r: "/api/characters/persona-reselect-current" in r.url
        and r.request.method == "POST"
        and r.status == 200
    ):
        _tutorial_row(mock_page, "current_personality").click()

    assert request_log == [{
        "url": f"{running_server}/api/characters/persona-reselect-current",
        "method": "POST",
    }]
    _assert_tutorial_reset_notice(mock_page, "已记录当前角色的性格重选请求，请回到主页刷新后继续。")


@pytest.mark.frontend
def test_memory_browser_reset_notice_replaces_open_notice_without_pending_promise(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.goto(f"{running_server}/memory_browser")
    mock_page.wait_for_function("typeof window.showTutorialResetNotice === 'function'")

    result = mock_page.evaluate(
        """
        async () => {
            const opener = document.createElement('button');
            opener.type = 'button';
            opener.textContent = 'Open notice';
            document.body.appendChild(opener);
            opener.focus();
            const first = window.showTutorialResetNotice('First message');
            // The first one has taken the focus by the time the second arrives.
            await new Promise((resolve) => window.setTimeout(resolve, 200));
            const firstTookFocus = document.activeElement
                === document.querySelector('.modal-overlay .modal-btn-primary');
            const second = window.showTutorialResetNotice('Second message');
            // Counted at once: the first must not go on fading under the second, two scrims on top of each other.
            const visibleNotices = document.querySelectorAll('.modal-overlay').length;
            const firstResult = await Promise.race([
                first,
                new Promise((resolve) => window.setTimeout(() => resolve('timeout'), 250)),
            ]);
            await new Promise((resolve) => window.setTimeout(resolve, 0));
            const message = document.querySelector('.modal-overlay .modal-body')?.textContent || '';
            const ok = document.querySelector('.modal-overlay .modal-btn-primary');
            const tabEvent = new KeyboardEvent('keydown', {
                key: 'Tab',
                bubbles: true,
                cancelable: true,
            });
            ok?.dispatchEvent(tabEvent);
            const tabStayedInDialog = tabEvent.defaultPrevented && document.activeElement === ok;
            ok?.click();
            const secondResult = await Promise.race([
                second,
                new Promise((resolve) => window.setTimeout(() => resolve('timeout'), 500)),
            ]);
            const result = {
                firstTookFocus,
                firstResult,
                secondResult,
                visibleNotices,
                message,
                tabStayedInDialog,
                focusRestored: document.activeElement === opener,
                remainingNotices: document.querySelectorAll('.modal-overlay').length,
            };
            opener.remove();
            return result;
        }
        """
    )

    assert result == {
        "firstTookFocus": True,
        "firstResult": False,
        "secondResult": True,
        "visibleNotices": 1,
        "message": "Second message",
        "tabStayedInDialog": True,
        "focusRestored": True,
        "remainingNotices": 0,
    }


def _open_guide_with_progress(page: Page, running_server: str, memory_file: Path, *, stopped: bool = False):
    """Seed the authoritative progress endpoint. Let the real schedule and reset APIs write back."""
    _install_ready_memory_browser_routes(page, memory_file)
    last_day = 15 if stopped else 8
    seed = {
        "version": 3, "legacyMigrationCompleted": True, "autoStopped": stopped,
        "firstSeenDate": "2020-01-01", "lastAutoShownDate": f"2020-01-{last_day:02}",
        "completedRounds": [d for d in range(1, last_day + 1) if d not in (2, 8)],
        "skippedRounds": [2, 8], "lastAutoShownRound": last_day,
        "lastEndState": {"day": last_day, "status": "completed" if stopped else "skipped"},
    }
    writes, choices = [], []

    def progress(route):
        if route.request.method == "PUT":
            payload = route.request.post_data_json
            assert payload["expectedRevision"] == len(writes) + 1
            writes.append(payload["state"])
        route.fulfill(json={
            "ok": True, "initialized": True, "storeVersion": 1, "revision": len(writes) + 1,
            "state": writes[-1] if writes else seed,
        })

    def guide_choice(route):
        if route.request.method == "POST":
            payload = route.request.post_data_json
            assert payload["action"] == "choose" and payload["expectedRevision"] == len(choices)
            choices.append(payload["choice"])
        state = {"choice": choices[-1] if choices else None, "pending": False, "revision": len(choices)}
        route.fulfill(json={"ok": True, "state": state} if route.request.method == "POST" else state)

    page.route("**/api/seven-day-tutorial/state", progress)
    page.route("**/api/click-guide/state", guide_choice)
    page.goto(f"{running_server}/memory_browser")
    original = page.evaluate("() => window.NekoSevenDayTutorialState.ready()")
    assert all(original[k] == v for k, v in seed.items())
    _open_auxiliary_panel(page, "guide")
    return original, writes, choices


@pytest.mark.frontend
@pytest.mark.parametrize("kind, source, message", [
    ("all", "manual_all_tutorial_reset", "已重置所有引导，下次进入各页面时将重新显示引导。"),
    ("home-all", "memory_browser_reset_home_all", "十五天教程已重置。刷新主页即可从第 1 天开始。"),
])
def test_memory_browser_home_all_reset_restarts_avatar_guide_from_day_one(
    mock_page: Page, running_server: str, seed_memory_file, kind, source, message,
):
    """Both full resets restart the calendar once. Only the global one also clears page guides."""
    _, writes, choices = _open_guide_with_progress(mock_page, running_server, seed_memory_file, stopped=True)
    row = _tutorial_row(mock_page, kind)
    if kind == "home-all":
        expect(row).to_have_attribute("aria-label", "从第 1 天重看十五天教程")
    row.click()
    _assert_tutorial_reset_notice(mock_page, message)
    expect(row).not_to_have_attribute("aria-busy", "true")
    expect(row).to_be_focused()
    assert choices == ["seven-day"]
    assert len(writes) == 1
    state = writes[0]
    assert state == mock_page.evaluate("() => window.NekoSevenDayTutorialState.loadState()")
    assert state["firstSeenDate"] == mock_page.evaluate("() => window.NekoSevenDayTutorialState.getTodayLocalDate()")
    assert state["autoStopped"] is False
    assert state["completedRounds"] == state["skippedRounds"] == []
    assert state["pendingRound"] == state["manualResetRound"] == 1
    assert state["lastAutoShownRound"] is None and state["lastAutoShownDate"] == ""
    assert state["resetHistory"] == [{"day": "all", "source": source, "resetAt": state["updatedAt"]}]
    assert mock_page.evaluate("localStorage.getItem('neko_tutorial_memory_browser')") == (
        None if kind == "all" else "true"
    )


@pytest.mark.frontend
def test_avatar_guide_all_reset_refreshes_first_seen_date(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _, writes, _ = _open_guide_with_progress(mock_page, running_server, seed_memory_file)
    state = mock_page.evaluate(
        """
        async () => {
            const key = 'neko_avatar_floating_guide_v1';
            const today = (() => {
                const now = new Date();
                const year = now.getFullYear();
                const month = String(now.getMonth() + 1).padStart(2, '0');
                const day = String(now.getDate()).padStart(2, '0');
                return `${year}-${month}-${day}`;
            })();
            window.localStorage.setItem(key, JSON.stringify({
                version: 1,
                firstSeenDate: '2020-01-01',
                completedRounds: [1],
                skippedRounds: [2],
                lastAutoShownRound: 2,
                lastAutoShownDate: '2020-01-02',
            }));
            await window.AvatarFloatingGuideReset.resetAllAvatarFloatingGuideDays({
                source: 'test_reset_all',
            });
            return {
                today,
                state: JSON.parse(window.localStorage.getItem(key)),
            };
        }
        """
    )

    assert writes == [state["state"]]
    assert state["state"]["firstSeenDate"] == state["today"]
    assert state["state"]["completedRounds"] == []
    assert state["state"]["skippedRounds"] == []
    assert state["state"]["pendingRound"] == 1
    assert state["state"]["manualResetRound"] == 1


@pytest.mark.frontend
@pytest.mark.parametrize("stopped", [False, True], ids=["in-progress", "finished"])
def test_memory_browser_home_day_replay_preserves_calendar_progress(
    mock_page: Page, running_server: str, seed_memory_file, stopped,
):
    """Queue each lesson, including skipped, future and finale days, without resetting the calendar."""
    original, writes, choices = _open_guide_with_progress(
        mock_page, running_server, seed_memory_file, stopped=stopped,
    )
    mock_page.locator("#memory-guide-week-toggle").click()
    history = []
    for day in range(1, 16):
        button = mock_page.locator(f"#memory-guide-days [data-tutorial-day='{day}']")
        button.click()
        _assert_tutorial_reset_notice(mock_page, f"已安排重播第 {day} 天，刷新主页即可开始。")
        expect(button).to_be_focused()
        assert choices == ["seven-day"] * day
        assert len(writes) == day
        saved = writes[-1]
        assert saved["updatedAt"]
        history.append({"day": day, "source": "yui15_replay", "resetAt": saved["updatedAt"]})
        assert saved == {
            **original, "manualResetRound": day, "resetHistory": history, "updatedAt": saved["updatedAt"],
        }
        assert mock_page.evaluate("""() => {
            const api = window.NekoSevenDayTutorialState;
            const state = api.loadState();
            return [state, api.isReplayPending(state), api.getNextAutoRound(state)];
        }""") == [saved, True, day]


@pytest.mark.frontend
def test_memory_browser_home_day_uses_avatar_reset_only_without_the_schedule(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _, writes, choices = _open_guide_with_progress(mock_page, running_server, seed_memory_file)
    mock_page.evaluate(
        """
        () => {
            window.NekoYui15Schedule = undefined;
            window.__tutorialResetCalls = [];
            window.AvatarFloatingGuideReset = Object.assign({}, window.AvatarFloatingGuideReset || {}, {
                resetAvatarFloatingGuideDay: async (day, options) => {
                    window.__tutorialResetCalls.push({ type: 'avatar-day', day, options });
                }
            });
        }
        """
    )

    mock_page.locator("#memory-guide-week-toggle").click()
    button = mock_page.locator("#memory-guide-days [data-tutorial-day='3']")
    button.click()
    expect(button).not_to_have_attribute("aria-busy", "true")
    assert choices == ["seven-day"]
    assert writes == []
    assert mock_page.evaluate("window.__tutorialResetCalls") == [
        {"type": "avatar-day", "day": 3, "options": {"source": "memory_browser_reset_select"}},
    ]


@pytest.mark.frontend
def test_memory_browser_guide_days_are_named_in_the_language_in_use(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    """English puts its word in front of the number, Korean behind it: the row of numbers follows the language's own phrase."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.goto(f"{running_server}/memory_browser")
    mock_page.wait_for_function("window.i18next && window.i18next.isInitialized")
    _open_auxiliary_panel(mock_page, "guide")
    mock_page.locator("#memory-guide-week-toggle").click()
    before = mock_page.locator("[data-tutorial-day-before]")
    after = mock_page.locator("[data-tutorial-day-after]")
    buttons = mock_page.locator("#memory-guide-days [data-tutorial-day]")
    static = Path(__file__).resolve().parents[2] / "static"
    for language, pattern in (
        ("zh-CN", "第 {} 天"), ("zh-TW", "第 {} 天"), ("en", "Day {}"), ("ko", "{}일차"),
        ("ja", "{}日目"), ("ru", "День {}"), ("pt", "Dia {}"), ("es", "Día {}"),
    ):
        locale = json.loads((static / "locales" / f"{language}.json").read_text(encoding="utf-8"))
        labels = []
        for day in range(1, 16):
            title = locale["tutorial15"]["days"][f"d{day}"]
            assert title.strip(), (language, day)
            if day < 15:
                lesson = static / "tutorial/yui15/lessons" / f"{day:02}" / f"{language}.json"
                assert title == json.loads(lesson.read_text(encoding="utf-8"))["title"], (language, day)
            labels.append(f"{pattern.format(day)} · {title}")
        mock_page.evaluate("language => window.i18next.changeLanguage(language)", language)
        expect(buttons.first).to_have_attribute("aria-label", labels[0])
        expect(mock_page.locator("#memory-guide-week-toggle .memory-panel-name")).to_have_text(
            locale["memory"]["guideSevenDay"]
        )
        expect(_tutorial_row(mock_page, "home-all")).to_have_attribute(
            "aria-label", locale["memory"]["guideReplaySevenDay"]
        )
        prefix, suffix = pattern.split("{}")
        expect(before).to_have_text(prefix.strip())
        expect(after).to_have_text(suffix.strip())
        expect(buttons).to_have_text([str(day) for day in range(1, 16)])
        assert buttons.evaluate_all("bs => bs.map(b => b.getAttribute('aria-label'))") == labels, language
        assert buttons.evaluate_all("bs => bs.map(b => b.title)") == labels, language


@pytest.mark.frontend
def test_memory_browser_guide_replays_the_click_guide_and_single_pages_from_their_rows(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """The short guide and the individual page rows leave the long tutorial untouched."""
    original, writes, choices = _open_guide_with_progress(mock_page, running_server, seed_memory_file)
    mock_page.evaluate(
        """() => {
            window.calls = [];
            window.clickGuideFails = false;
            const guide = window.NekoClickGuideState;
            window.NekoClickGuideState = Object.assign({}, guide, {
                refresh: async () => {
                    window.calls.push('refresh');
                    if (window.clickGuideFails) throw new Error('offline');
                    return guide.refresh();
                },
                update: async (action, body) => {
                    window.calls.push([action, body]);
                    return guide.update(action, body);
                },
            });
            window.AvatarFloatingGuideReset = Object.assign({}, window.AvatarFloatingGuideReset, {
                resetAllAvatarFloatingGuideDays: async () => { window.calls.push('seven-day'); },
            });
            window.resetTutorialForPage = page => new Promise(done => { window.calls.push(page); window.finishPage = done; });
        }"""
    )
    click_row = _tutorial_row(mock_page, "click")
    click_row.click()
    _assert_tutorial_reset_notice(mock_page, "点击引导已重置，刷新主页即可开始。十五天教程进度保持不变。")
    # The short guide must keep the long guide's progress without offering a choice dialog.
    assert mock_page.evaluate("window.calls") == ["refresh", ["choose", {"choice": "click"}]]
    assert choices == ["click"]
    assert mock_page.evaluate("() => window.NekoSevenDayTutorialState.loadState()") == original
    expect(mock_page.locator(".click-guide-choice")).to_have_count(0)
    expect(click_row).to_be_focused()

    mock_page.evaluate("() => { window.calls = []; window.clickGuideFails = true; }")
    click_row.click()
    _assert_tutorial_reset_notice(mock_page, "保存失败，请重试。")
    assert mock_page.evaluate("window.calls") == ["refresh"]
    assert choices == ["click"]

    # A page's row passes the page on. Until that is through, nothing else is started.
    mock_page.evaluate("() => { window.calls = []; }")
    _tutorial_row(mock_page, "settings").click()
    expect(_tutorial_row(mock_page, "settings")).to_have_attribute("aria-busy", "true")
    _tutorial_row(mock_page, "voice_clone").click()
    assert mock_page.evaluate("window.calls") == ["settings"]
    mock_page.evaluate("() => window.finishPage()")
    expect(_tutorial_row(mock_page, "settings")).not_to_have_attribute("aria-busy", "true")
    _tutorial_row(mock_page, "voice_clone").click()
    assert mock_page.evaluate("window.calls") == ["settings", "voice_clone"]
    mock_page.evaluate("() => window.finishPage()")
    expect(_tutorial_row(mock_page, "voice_clone")).not_to_have_attribute("aria-busy", "true")
    assert mock_page.evaluate("() => window.NekoSevenDayTutorialState.loadState()") == original
    assert writes == []


@pytest.mark.frontend
def test_memory_browser_select_file(mock_page: Page, running_server: str, seed_memory_file):
    """Test that selecting a memory file loads and renders its chat content."""
    mock_page.on("console", lambda msg: print(f"Browser Console: {msg.text}"))
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    
    mock_page.goto(f"{running_server}/memory_browser?tab=recent")
    
    # Wait for the file list
    mock_page.wait_for_selector("#memory-file-list button.cat-btn", state="attached", timeout=10000)
    
    # Click the cat button to load the memory file
    target_cat_btn = mock_page.locator("#memory-file-list button.cat-btn", has_text="测试猫娘")
    expect(target_cat_btn).to_have_count(1, timeout=5000)
    _open_role_list(mock_page)
    target_cat_btn.first.click()
    
    # Wait for the chat content to render in the editor area
    # The chat items should appear in #memory-chat-edit
    mock_page.wait_for_selector("#memory-chat-edit .chat-item", timeout=5000)
    
    # Verify that what was seeded is displayed: the memo on her note, one line each in the chat
    chat_items = mock_page.locator("#memory-chat-edit .chat-item")
    expect(chat_items).to_have_count(2, timeout=5000)
    expect(mock_page.locator(f"{RECENT_NOTE} .recent-note-text")).to_have_text("这是测试备忘录内容。")

    message_surfaces = mock_page.evaluate(
        """
        () => {
            const human = document.querySelector('.chat-item[data-role="human"]');
            const ai = document.querySelector('.chat-item[data-role="ai"]');
            const humanBubble = human.querySelector('.chat-bubble');
            const aiBubble = ai.querySelector('.chat-bubble');
            const human_ = human.getBoundingClientRect();
            const ai_ = ai.getBoundingClientRect();
            const humanBox = humanBubble.getBoundingClientRect();
            const aiBox = aiBubble.getBoundingClientRect();
            const face = ai.querySelector('.recent-face').getBoundingClientRect();
            return {
                humanRowBackground: getComputedStyle(human).backgroundColor,
                aiRowBackground: getComputedStyle(ai).backgroundColor,
                humanBubbleGround: getComputedStyle(humanBubble).backgroundImage,
                aiBubbleGround: getComputedStyle(aiBubble).backgroundColor,
                humanPaddingTop: getComputedStyle(humanBubble).paddingTop,
                aiPaddingTop: getComputedStyle(aiBubble).paddingTop,
                // you on the right, she on the left behind her small portrait
                humanAtTheEnd: Math.abs(human_.right - humanBox.right) <= 1,
                herAtTheStart: Math.abs(ai_.left - face.left) <= 1 && aiBox.left >= face.right,
                neverFullWidth: humanBox.width < human_.width * 0.7 && aiBox.width < ai_.width * 0.7,
                herHand: getComputedStyle(aiBubble).fontFamily !== getComputedStyle(humanBubble).fontFamily,
                rowGap: Math.round((ai_.top - human_.bottom) * 10) / 10,
            };
        }
        """
    )
    assert message_surfaces["humanRowBackground"] == "rgba(0, 0, 0, 0)"
    assert message_surfaces["aiRowBackground"] == "rgba(0, 0, 0, 0)"
    assert message_surfaces["humanBubbleGround"] != "none"
    assert message_surfaces["aiBubbleGround"] == _library_color(mock_page, "--nk-surface-solid")
    assert message_surfaces["humanPaddingTop"] == "8px"
    assert message_surfaces["aiPaddingTop"] == "8px"
    for side in ("humanAtTheEnd", "herAtTheStart", "neverFullWidth", "herHand"):
        assert message_surfaces[side] is True, side
    assert message_surfaces["rowGap"] == 16

    # Verify the save row is now visible
    expect(mock_page.locator("#save-row")).to_be_visible()


@pytest.mark.frontend
def test_memory_browser_clear_fades_batch_without_crumpling_and_keeps_system_memo(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    """Clear folds the lines away one after another without collapsing rows and preserves the memo."""
    memory_data = json.loads(seed_memory_file.read_text(encoding="utf-8"))
    original_turns = memory_data[1:]
    for _ in range(3):
        memory_data.extend(json.loads(json.dumps(original_turns)))
    atomic_write_json(seed_memory_file, memory_data, ensure_ascii=False, indent=2)
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)

    mock_page.goto(f"{running_server}/memory_browser?tab=recent")
    mock_page.wait_for_selector("#memory-chat-edit .chat-item", timeout=5000)
    expect(mock_page.locator("#memory-chat-edit .chat-item")).to_have_count(8)
    # the button says what it clears: the number of lines stands right in front of it
    expect(mock_page.locator("#memory-recent-count")).to_have_text("对话 8 句")
    clear_button = mock_page.locator("#clear-memory-btn")
    expect(clear_button).to_have_text("清空对话")
    expect(clear_button).to_have_attribute("title", "只清对话，备忘录和小剧场会留着")
    actions_before = clear_button.bounding_box()
    assert actions_before is not None

    result = _run_and_observe_row_exit(mock_page, "#clear-memory-btn", 0)

    assert result["sawLeaving"] is True
    assert result["sawParticleCanvas"] is False
    # there is nothing left to clear from the moment of the click: the button goes out once and stays out
    assert result["sawClearDisabled"] is True
    expect(clear_button).to_be_disabled()
    assert result["sawDeleteDisabled"] is True
    # The last row starts at 280 ms. Keep the 260 ms fallback exact, but allow
    # frame scheduling and layout before the observer sees the cleared list.
    assert 280 + 260 in result["scheduledDelays"]
    assert result["elapsed"] <= 700
    assert result["completionTransitions"] == 1
    assert abs(result["finalEditClientWidth"] - result["initialEditClientWidth"]) <= 0.5
    assert len(result["batchHeightSamples"]) >= 4
    assert max(result["batchHeightSamples"]) - min(result["batchHeightSamples"]) <= 1
    exit_options = [option for option in result["animationOptions"] if option["duration"] == 160]
    assert len(exit_options) == 8
    exit_delays = [option["delay"] for option in exit_options]
    assert exit_delays == sorted(exit_delays)
    assert len(set(exit_delays)) == len(exit_delays)
    assert exit_delays[0] == 0
    assert exit_delays[-1] == 280
    assert all(
        option["keyframes"][-1] == {"opacity": 0, "transform": "scale(0.86)"}
        for option in exit_options
    )
    expect(mock_page.locator("#memory-chat-edit .chat-item")).to_have_count(0)
    expect(mock_page.locator(f"{RECENT_NOTE} .recent-note-text")).to_have_text("这是测试备忘录内容。")
    # nothing is gone for good yet, and the empty stage says so
    expect(mock_page.locator("#memory-chat-edit")).to_contain_text("还没保存，点「放弃」就都回来")
    status = mock_page.locator("#save-status")
    expect(status).to_contain_text("已清空对话记录，备忘录已保留")
    expect(status).to_have_class(re.compile(r"\bis-info\b"))
    expect(status).to_have_class(re.compile(r"\bis-visible\b"))
    expect(status).to_have_attribute("aria-live", "polite")
    unsaved = mock_page.locator("#memory-unsaved-status")
    expect(unsaved).to_be_visible()
    expect(unsaved).to_have_text("有 8 处改动还没保存")
    expect(mock_page.locator("#save-memory-btn")).to_have_attribute(
        "aria-describedby",
        "memory-unsaved-status",
    )
    # In the centered toolbar, changing 8 to 0 can shift the button by a fraction of a pixel.
    assert clear_button.bounding_box() == {
        **actions_before,
        "x": pytest.approx(actions_before["x"], abs=0.5),
    }
    expect(status).to_be_empty(timeout=5000)
    expect(status).to_be_hidden()
    expect(unsaved).to_be_visible()

    with mock_page.expect_response(
        lambda response: "/api/memory/recent_file/save" in response.url
        and response.request.method == "POST"
        and response.status == 200
    ):
        mock_page.locator("#save-memory-btn").click()
    expect(unsaved).to_be_hidden()
    expect(mock_page.locator("#save-memory-btn")).not_to_have_attribute(
        "aria-describedby",
        "memory-unsaved-status",
    )
    expect(status).to_have_class(re.compile(r"\bis-success\b"))
    # saved: now there really is nothing, and nothing left to clear
    expect(mock_page.locator("#memory-chat-edit")).to_contain_text("最近还没有聊过")
    expect(clear_button).to_be_hidden()


@pytest.mark.frontend
def test_memory_browser_command_buttons_use_consistent_desktop_styles(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _install_ready_memory_browser_routes(
        mock_page,
        seed_memory_file,
        recent_files=["recent_测试猫娘.json", "recent_备用猫娘.json"],
        current_catgirl="测试猫娘",
    )
    mock_page.goto(f"{running_server}/memory_browser?tab=recent")
    expect(
        mock_page.locator("#memory-file-list .cat-btn", has_text="测试猫娘")
    ).to_have_attribute("aria-current", "true", timeout=10000)

    # Nothing changed, nothing to save: no lit button. Clearing only counts once it is saved, so it is a plain second button.
    expect(mock_page.locator(".nk-btn--primary:visible")).to_have_count(0)
    _assert_looks_like_library(mock_page, "#clear-memory-btn", "nk-btn nk-btn--secondary nk-btn--sm")
    mock_page.locator("#clear-memory-btn").click()
    mock_page.mouse.move(2, 2)
    _settle_animations(mock_page.locator("#clear-memory-btn"))
    _assert_looks_like_library(mock_page, "#save-memory-btn", "nk-btn nk-btn--primary")
    for button, height in (("#clear-memory-btn", 32), ("#save-memory-btn", 40)):
        box = mock_page.locator(button).bounding_box()
        assert box["height"] == height, button
        expect(mock_page.locator(button)).to_have_css("white-space", "nowrap")
    expect(mock_page.locator(".nk-btn--primary:visible")).to_have_text(["保存"])
    _open_role_list(mock_page)
    mock_page.locator("#memory-file-list .cat-btn", has_text="备用猫娘").click()
    dialog = mock_page.locator("#memory-unsaved-switch-dialog")
    expect(dialog).to_be_visible()
    mock_page.mouse.move(2, 2)
    _settle_animations(dialog)
    # the question wears the shared dialog: leaving is words only, throwing the changes away is the danger button,
    # and one button is lit
    _assert_looks_like_library(mock_page, "#memory-unsaved-switch-discard", "nk-btn nk-btn--danger")
    _assert_looks_like_library(mock_page, "#memory-unsaved-switch-save", "nk-btn nk-btn--primary")
    expect(mock_page.locator("#memory-unsaved-switch-cancel")).to_have_css("background-color", "rgba(0, 0, 0, 0)")
    expect(mock_page.locator("#memory-unsaved-switch-cancel")).to_have_css("color", _library_color(mock_page, "--nk-ink-2"))
    expect(dialog.locator(".nk-btn--primary")).to_have_count(1)
    _assert_wears_the_shared_dialog(mock_page, "#memory-unsaved-switch-dialog")
    boxes = [dialog.locator(f"#memory-unsaved-switch-{name}").bounding_box() for name in ("cancel", "discard", "save")]
    assert [box["height"] for box in boxes] == [40, 40, 40]
    # in this language the three fit on one row, in this order
    assert len({round(box["y"]) for box in boxes}) == 1
    assert boxes[0]["x"] < boxes[1]["x"] < boxes[2]["x"]
    assert dialog.bounding_box()["width"] == 420


@pytest.mark.frontend
def test_memory_browser_unsaved_close_dialog_guards_cancel_discard_and_save(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.goto(f"{running_server}/memory_browser?tab=recent")
    expect(mock_page.locator("#memory-file-list .cat-btn[aria-current='true']")).to_have_count(
        1,
        timeout=10000,
    )
    mock_page.evaluate(
        """
        () => {
            window.__memoryCloseAttempts = 0;
            const recordClose = () => { window.__memoryCloseAttempts += 1; };
            window.close = recordClose;
            window.history.back = recordClose;
        }
        """
    )

    mock_page.locator("#clear-memory-btn").click()
    expect(mock_page.locator("#memory-unsaved-status")).to_be_visible()
    close_button = mock_page.locator(".close-page-btn")
    close_button.click()

    dialog = mock_page.locator("#memory-unsaved-switch-dialog")
    expect(dialog).to_be_visible()
    expect(dialog.locator("#memory-unsaved-switch-title")).to_have_text("关闭记忆整理？")
    expect(dialog.locator("#memory-unsaved-switch-message")).to_have_text(
        "测试猫娘 的修改尚未保存"
    )
    expect(dialog.locator("#memory-unsaved-switch-save")).to_have_text("保存并关闭")
    expect(mock_page.locator("#memory-unsaved-switch-cancel")).to_be_focused()

    mock_page.locator("#memory-unsaved-switch-cancel").click()
    expect(dialog).to_be_hidden()
    expect(close_button).to_be_focused()
    expect(mock_page.locator("#memory-unsaved-status")).to_be_visible()
    assert mock_page.evaluate("window.__memoryCloseAttempts") == 0

    close_button.click()
    expect(dialog).to_be_visible()
    mock_page.locator("#memory-unsaved-switch-discard").click()
    expect(dialog).to_be_hidden()
    assert mock_page.evaluate("window.__memoryCloseAttempts") == 1
    expect(mock_page.locator("#memory-unsaved-status")).to_be_visible()
    discard_unload = mock_page.evaluate(
        """
        () => {
            const event = new Event('beforeunload', { cancelable: true });
            window.dispatchEvent(event);
            return event.defaultPrevented;
        }
        """
    )
    assert discard_unload is False

    close_button.click()
    expect(dialog).to_be_visible()
    with mock_page.expect_response(
        lambda response: "/api/memory/recent_file/save" in response.url
        and response.request.method == "POST"
        and response.status == 200
    ):
        mock_page.locator("#memory-unsaved-switch-save").click()
    expect(dialog).to_be_hidden(timeout=5000)
    expect(mock_page.locator("#memory-unsaved-status")).to_be_hidden()
    assert mock_page.evaluate("window.__memoryCloseAttempts") == 2


@pytest.mark.frontend
def test_memory_browser_stale_save_response_does_not_overwrite_new_selection(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _install_ready_memory_browser_routes(
        mock_page,
        seed_memory_file,
        recent_files=["recent_测试猫娘.json", "recent_备用猫娘.json"],
        current_catgirl="测试猫娘",
    )
    mock_page.goto(f"{running_server}/memory_browser?tab=recent")

    current = mock_page.locator("#memory-file-list .cat-btn", has_text="测试猫娘")
    target = mock_page.locator("#memory-file-list .cat-btn", has_text="备用猫娘")
    expect(current).to_have_attribute("aria-current", "true", timeout=10000)

    mock_page.evaluate(
        """
        () => {
            const originalFetch = window.fetch.bind(window);
            window.__memorySaveBodies = [];
            window.__firstMemorySaveStarted = false;
            window.__resolveFirstMemorySave = null;
            window.fetch = (input, init) => {
                const url = String(input && input.url ? input.url : input);
                if (!url.includes('/api/memory/recent_file/save')) {
                    return originalFetch(input, init);
                }
                window.__memorySaveBodies.push(JSON.parse(init.body));
                if (!window.__firstMemorySaveStarted) {
                    window.__firstMemorySaveStarted = true;
                    return new Promise(resolve => {
                        window.__resolveFirstMemorySave = () => resolve(new Response(
                            JSON.stringify({
                                success: true,
                                need_refresh: false,
                                fingerprint: 'fp:stale-a-response',
                                identity_token: 'token:stale-a-response',
                            }),
                            { status: 200, headers: { 'Content-Type': 'application/json' } }
                        ));
                    });
                }
                return originalFetch(input, init);
            };
        }
        """
    )

    _edit_memo(mock_page).fill("测试猫娘的新备忘录")
    mock_page.locator("#save-memory-btn").click()
    mock_page.wait_for_function("window.__firstMemorySaveStarted === true")
    expect(mock_page.locator("#memory-unsaved-status")).to_have_text("正在保存…")

    _open_role_list(mock_page)
    target.click()
    # the first change is still on its way to the file: switching asks, as it does for any unsaved change
    mock_page.locator("#memory-unsaved-switch-discard").click()
    expect(target).to_have_attribute("aria-current", "true", timeout=5000)
    expect(mock_page.locator("#memory-unsaved-status")).to_be_hidden()
    _edit_memo(mock_page).fill("备用猫娘的新备忘录")
    expect(mock_page.locator("#memory-unsaved-status")).to_have_text("有 1 处改动还没保存")

    mock_page.evaluate(
        """
        async () => {
            const resolveSave = window.__resolveFirstMemorySave;
            window.__resolveFirstMemorySave = null;
            resolveSave();
            await new Promise(resolve => requestAnimationFrame(resolve));
            await new Promise(resolve => requestAnimationFrame(resolve));
        }
        """
    )

    expect(mock_page.locator("#memory-unsaved-status")).to_be_visible()
    expect(mock_page.locator("#save-status")).not_to_contain_text("保存成功")

    with mock_page.expect_response(
        lambda response: "/api/memory/recent_file/save" in response.url
        and response.status == 200
    ):
        mock_page.locator("#save-memory-btn").click()

    bodies = mock_page.evaluate("window.__memorySaveBodies")
    assert bodies[0]["filename"] == "recent_测试猫娘.json"
    assert bodies[1]["filename"] == "recent_备用猫娘.json"
    assert bodies[1]["fingerprint"] == "fp:recent_备用猫娘.json"
    assert bodies[1]["identity_token"] == "token:recent_备用猫娘.json"


@pytest.mark.frontend
def test_memory_browser_serializes_concurrent_saves_for_same_file(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.goto(f"{running_server}/memory_browser?tab=recent")
    expect(mock_page.locator("#memory-file-list .cat-btn").first).to_have_attribute(
        "aria-current",
        "true",
        timeout=10000,
    )

    mock_page.evaluate(
        """
        () => {
            const originalFetch = window.fetch.bind(window);
            window.__memorySaveBodies = [];
            window.__memoryRefreshBroadcasts = [];
            window.__resolveFirstMemorySave = null;
            window.BroadcastChannel = class {
                postMessage(message) {
                    window.__memoryRefreshBroadcasts.push(message);
                }
                close() {}
            };
            window.fetch = (input, init) => {
                const url = String(input && input.url ? input.url : input);
                if (!url.includes('/api/memory/recent_file/save')) {
                    return originalFetch(input, init);
                }
                window.__memorySaveBodies.push(JSON.parse(init.body));
                const requestNumber = window.__memorySaveBodies.length;
                if (requestNumber === 1) {
                    return new Promise(resolve => {
                        window.__resolveFirstMemorySave = () => resolve(new Response(
                            JSON.stringify({
                                success: true,
                                need_refresh: true,
                                fingerprint: 'fp:stale-response',
                                identity_token: 'token:stale-response',
                            }),
                            { status: 200, headers: { 'Content-Type': 'application/json' } }
                        ));
                    });
                }
                const suffix = requestNumber === 2 ? 'second-response' : 'third-response';
                return Promise.resolve(new Response(
                    JSON.stringify({
                        success: true,
                        need_refresh: false,
                        fingerprint: `fp:${suffix}`,
                        identity_token: `token:${suffix}`,
                    }),
                    { status: 200, headers: { 'Content-Type': 'application/json' } }
                ));
            };
        }
        """
    )

    _edit_memo(mock_page).fill("第一版备忘录")

    mock_page.evaluate(
        """
        () => {
            const save = document.getElementById('save-memory-btn').onclick;
            save();
        }
        """
    )
    mock_page.wait_for_function("window.__memorySaveBodies.length === 1")
    _edit_memo(mock_page).fill("第二版备忘录")
    # Do not await the queued save: this test releases its predecessor below.
    mock_page.evaluate("() => { document.getElementById('save-memory-btn').onclick(); }")
    mock_page.wait_for_timeout(50)
    assert len(mock_page.evaluate("window.__memorySaveBodies")) == 1
    expect(mock_page.locator("#memory-unsaved-status")).to_be_visible()
    expect(mock_page.locator("#save-status")).not_to_contain_text("保存成功")

    mock_page.evaluate(
        """
        async () => {
            const resolveSave = window.__resolveFirstMemorySave;
            window.__resolveFirstMemorySave = null;
            resolveSave();
            await new Promise(resolve => requestAnimationFrame(resolve));
            await new Promise(resolve => requestAnimationFrame(resolve));
        }
        """
    )
    mock_page.wait_for_function("window.__memorySaveBodies.length === 2")
    expect(mock_page.locator("#save-status")).to_contain_text("保存成功")
    expect(mock_page.locator("#memory-unsaved-status")).to_be_hidden()

    bodies = mock_page.evaluate("window.__memorySaveBodies")
    assert "第一版备忘录" in bodies[0]["chat"][0]["text"]
    assert "第二版备忘录" in bodies[1]["chat"][0]["text"]
    assert bodies[1]["fingerprint"] == "fp:stale-response"
    assert bodies[1]["identity_token"] == "token:stale-response"
    assert len(mock_page.evaluate("window.__memoryRefreshBroadcasts")) == 1


@pytest.mark.frontend
def test_memory_browser_unsaved_switch_dialog_lines_up_when_the_role_list_is_still_sliding_in(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    """The list slides down a few pixels as it opens; a dialog placed meanwhile has to follow the row it belongs to."""
    _install_ready_memory_browser_routes(
        mock_page,
        seed_memory_file,
        recent_files=["recent_测试猫娘.json", "recent_备用猫娘.json"],
        current_catgirl="测试猫娘",
    )
    mock_page.goto(f"{running_server}/memory_browser?tab=recent")
    current = mock_page.locator("#memory-file-list .cat-btn", has_text="测试猫娘")
    target = mock_page.locator("#memory-file-list .cat-btn", has_text="备用猫娘")
    expect(current).to_have_attribute("aria-current", "true", timeout=10000)
    mock_page.locator("#clear-memory-btn").click()
    expect(mock_page.locator("#memory-unsaved-status")).to_be_visible()

    # Opened and picked in one go: the list's slide has not moved yet when the dialog is placed.
    # (A pointer click of the test driver waits for the row to stand still, which is what hides this.)
    target.evaluate(
        "row => { document.getElementById('memory-role-panel-trigger').click(); row.click(); }"
    )
    dialog = mock_page.locator("#memory-unsaved-switch-dialog")
    expect(dialog).to_be_visible()
    _settle_animations(mock_page.locator("#memory-role-panel"))
    _settle_animations(dialog)
    mock_page.wait_for_function(
        """
        () => {
            const row = document.querySelector('#memory-file-list .cat-btn.is-switch-target');
            const dialog = document.getElementById('memory-unsaved-switch-dialog');
            return Math.abs(dialog.getBoundingClientRect().top - Math.min(row.getBoundingClientRect().top - 8, innerHeight - dialog.offsetHeight - 12)) <= 1;
        }
        """,
        timeout=3000,
    )


@pytest.mark.frontend
def test_memory_browser_unsaved_role_switch_dialog_guards_discard_and_save(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _install_ready_memory_browser_routes(
        mock_page,
        seed_memory_file,
        recent_files=["recent_测试猫娘.json", "recent_备用猫娘.json"],
        current_catgirl="测试猫娘",
    )
    save_requests: list[dict] = []
    mock_page.on(
        "request",
        lambda request: save_requests.append(json.loads(request.post_data or "{}"))
        if "/api/memory/recent_file/save" in request.url
        else None,
    )
    mock_page.goto(f"{running_server}/memory_browser?tab=recent")

    current = mock_page.locator("#memory-file-list .cat-btn", has_text="测试猫娘")
    target = mock_page.locator("#memory-file-list .cat-btn", has_text="备用猫娘")
    expect(current).to_have_attribute("aria-current", "true", timeout=10000)
    expect(target).to_have_attribute("aria-current", "false")

    mock_page.locator("#clear-memory-btn").click()
    expect(mock_page.locator("#memory-unsaved-status")).to_be_visible()
    expect(mock_page.locator("#memory-chat-edit .chat-item")).to_have_count(0, timeout=3000)
    _open_role_list(mock_page)
    target.click()

    dialog = mock_page.locator("#memory-unsaved-switch-dialog")
    expect(dialog).to_be_visible()
    expect(dialog).to_have_attribute("role", "alertdialog")
    expect(dialog).to_have_attribute("aria-modal", "true")
    expect(dialog.locator("#memory-unsaved-switch-title")).to_have_text("切换角色？")
    expect(dialog.locator("#memory-unsaved-switch-message")).to_have_text(
        "测试猫娘 的修改尚未保存"
    )
    expect(target).to_have_class(re.compile(r"\bis-switch-target\b"))
    expect(current).to_have_attribute("aria-current", "true")
    expect(target).to_have_attribute("aria-current", "false")
    expect(mock_page.locator("#memory-unsaved-switch-cancel")).to_be_focused()

    # Measure the settled position; the entrance animation translates the dialog horizontally.
    dialog.evaluate("element => Promise.all(element.getAnimations().map(animation => animation.finished))")
    geometry = mock_page.evaluate(
        """
        () => {
            const target = Array.from(document.querySelectorAll('.cat-btn'))
                .find(button => button.textContent.includes('备用猫娘'));
            const dialog = document.getElementById('memory-unsaved-switch-dialog');
            const editor = document.querySelector('.editor');
            const targetRect = target.getBoundingClientRect();
            const dialogRect = dialog.getBoundingClientRect();
            const scrim = getComputedStyle(editor, '::after');
            return {
                anchoredRight: dialogRect.left >= targetRect.right + 8,
                nudgedTowardEditor: dialogRect.left >= targetRect.right + 40,
                alignedToTarget: Math.abs(dialogRect.top - Math.min(targetRect.top - 8, innerHeight - dialogRect.height - 12)) <= 1,
                insideViewport: dialogRect.right <= innerWidth - 12
                    && dialogRect.bottom <= innerHeight - 12,
                editorDimmed: scrim.display !== 'none' && scrim.content !== 'none'
                    && scrim.backgroundColor !== 'rgba(0, 0, 0, 0)',
                bodyLocked: document.body.classList.contains('is-memory-switch-confirming'),
            };
        }
        """
    )
    assert geometry == {
        "anchoredRight": True,
        "nudgedTowardEditor": True,
        "alignedToTarget": True,
        "insideViewport": True,
        "editorDimmed": True,
        "bodyLocked": True,
    }

    mock_page.locator("#memory-unsaved-switch-blocker").dispatch_event("click")
    expect(dialog).to_be_visible()
    mock_page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(target).not_to_have_class(re.compile(r"\bis-switch-target\b"))
    expect(target).to_be_focused()
    expect(mock_page.locator("#memory-unsaved-status")).to_be_visible()
    expect(current).to_have_attribute("aria-current", "true")

    _open_role_list(mock_page)
    target.click()
    expect(dialog).to_be_visible()
    target.evaluate(
        """
        button => {
            const item = button.closest('li');
            item.replaceWith(item.cloneNode(true));
        }
        """
    )
    mock_page.locator("#memory-unsaved-switch-discard").click()
    expect(dialog).to_be_hidden()
    expect(target).to_have_attribute("aria-current", "true", timeout=5000)
    expect(mock_page.locator("#memory-unsaved-status")).to_be_hidden()

    memo = _edit_memo(mock_page)
    memo.fill("备用猫娘的新备忘录")
    memo.press("Tab")
    expect(mock_page.locator("#memory-unsaved-status")).to_be_visible()
    _open_role_list(mock_page)
    current.click()
    expect(dialog).to_be_visible()
    with mock_page.expect_response(
        lambda response: "/api/memory/recent_file/save" in response.url
        and response.status == 200
    ):
        mock_page.locator("#memory-unsaved-switch-save").dispatch_event("click")
    expect(dialog).to_be_hidden(timeout=5000)
    expect(current).to_have_attribute("aria-current", "true", timeout=5000)
    assert save_requests[-1]["filename"] == "recent_备用猫娘.json"
    assert "clear_dialogue" not in save_requests[-1]


@pytest.mark.frontend
def test_memory_browser_unsaved_switch_dialog_keeps_compact_role_panel_open_on_cancel(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _install_ready_memory_browser_routes(
        mock_page,
        seed_memory_file,
        recent_files=["recent_测试猫娘.json", "recent_备用猫娘.json"],
        current_catgirl="测试猫娘",
    )
    mock_page.set_viewport_size({"width": 839, "height": 600})
    mock_page.goto(f"{running_server}/memory_browser?tab=recent")
    expect(
        mock_page.locator("#memory-file-list .cat-btn", has_text="测试猫娘")
    ).to_have_attribute("aria-current", "true", timeout=10000)

    trigger = mock_page.locator("#memory-role-panel-trigger")
    _edit_memo(mock_page).fill("尚未保存")
    _open_role_list(mock_page)
    mock_page.locator("#memory-file-list .cat-btn", has_text="备用猫娘").click()
    expect(mock_page.locator("#memory-unsaved-switch-dialog")).to_be_visible()

    mock_page.locator("#memory-unsaved-switch-cancel").click()
    expect(mock_page.locator("#memory-unsaved-switch-dialog")).to_be_hidden()
    expect(trigger).to_have_attribute("aria-expanded", "true")
    expect(mock_page.locator("#memory-role-panel")).to_be_visible()


@pytest.mark.frontend
def test_memory_browser_unsaved_switch_dialog_stays_open_when_save_fails(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _install_ready_memory_browser_routes(
        mock_page,
        seed_memory_file,
        recent_files=["recent_测试猫娘.json", "recent_备用猫娘.json"],
        current_catgirl="测试猫娘",
    )
    mock_page.unroute("**/api/memory/recent_file/save")
    mock_page.route(
        "**/api/memory/recent_file/save",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            json={"success": False, "error": "测试失败"},
        ),
    )
    mock_page.goto(f"{running_server}/memory_browser?tab=recent")
    current = mock_page.locator("#memory-file-list .cat-btn", has_text="测试猫娘")
    target = mock_page.locator("#memory-file-list .cat-btn", has_text="备用猫娘")
    expect(current).to_have_attribute("aria-current", "true", timeout=10000)

    memo = _edit_memo(mock_page)
    memo.fill("无法保存的修改")
    memo.press("Tab")
    _open_role_list(mock_page)
    target.click()
    dialog = mock_page.locator("#memory-unsaved-switch-dialog")
    expect(dialog).to_be_visible()
    mock_page.locator("#memory-unsaved-switch-save").dispatch_event("click")

    expect(dialog).to_be_visible()
    expect(dialog).to_have_attribute("aria-busy", "false")
    expect(dialog).to_have_class(re.compile(r"\bis-error\b"))
    expect(dialog.locator("#memory-unsaved-switch-message")).to_contain_text(
        "保存失败"
    )
    expect(dialog.locator("button:disabled")).to_have_count(0)
    expect(mock_page.locator("#memory-unsaved-switch-save")).to_be_focused()
    expect(current).to_have_attribute("aria-current", "true")
    expect(target).to_have_attribute("aria-current", "false")
    expect(mock_page.locator("#memory-unsaved-status")).to_be_visible()
    # the bar stays, with the reason right above it
    expect(mock_page.locator("#save-status")).to_have_attribute("role", "alert")
    expect(mock_page.locator("#save-status")).to_have_text("保存失败：测试失败")
    expect(mock_page.locator("#save-memory-btn")).to_be_visible()


@pytest.mark.frontend
def test_memory_browser_unsaved_switch_dialog_uses_dark_theme_tokens(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _install_ready_memory_browser_routes(
        mock_page,
        seed_memory_file,
        recent_files=["recent_测试猫娘.json", "recent_备用猫娘.json"],
        current_catgirl="测试猫娘",
    )
    mock_page.add_init_script("localStorage.setItem('neko-dark-mode', 'true')")
    mock_page.goto(f"{running_server}/memory_browser?tab=recent")
    expect(
        mock_page.locator("#memory-file-list .cat-btn", has_text="测试猫娘")
    ).to_have_attribute("aria-current", "true", timeout=10000)

    _line_action(mock_page, mock_page.locator(RECENT_LINES).first, "delete-btn").click()
    _open_role_list(mock_page)
    mock_page.locator("#memory-file-list .cat-btn", has_text="备用猫娘").click()
    dialog = mock_page.locator("#memory-unsaved-switch-dialog")
    expect(dialog).to_be_visible()
    colors = mock_page.evaluate(
        """
        () => {
            const dialog = document.getElementById('memory-unsaved-switch-dialog');
            const message = document.getElementById('memory-unsaved-switch-message');
            const editor = document.querySelector('.editor');
            return {
                theme: document.documentElement.dataset.theme,
                dialogBackground: getComputedStyle(dialog).backgroundColor,
                dialogText: getComputedStyle(dialog).color,
                messageText: getComputedStyle(message).color,
                editorScrim: getComputedStyle(editor, '::after').backgroundColor,
            };
        }
        """
    )
    # No night palette of the page's own any more: the dialog wears the library's night tokens.
    assert colors == {
        "theme": "dark",
        "dialogBackground": _library_color(mock_page, "--nk-surface-solid"),
        "dialogText": _library_color(mock_page, "--nk-ink"),
        "messageText": _library_color(mock_page, "--nk-ink-2"),
        "editorScrim": _library_color(mock_page, "--nk-scrim"),
    }
    assert colors["dialogBackground"] != "rgb(255, 255, 255)"
    assert colors["editorScrim"] != "rgba(0, 0, 0, 0)"


@pytest.mark.frontend
def test_memory_browser_pagehide_commits_pending_row_exit_for_bfcache_restore(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.goto(f"{running_server}/memory_browser?tab=recent")
    expect(mock_page.locator("#memory-chat-edit .chat-item")).to_have_count(2, timeout=10000)

    state = mock_page.evaluate(
        """
        () => {
            document.getElementById('clear-memory-btn').click();
            window.dispatchEvent(new PageTransitionEvent('pagehide', { persisted: true }));
            window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }));
            const rows = Array.from(document.querySelectorAll('#memory-chat-edit .chat-item'));
            return {
                rowCount: rows.length,
                pendingRows: rows.filter(row => (
                    row.classList.contains('is-exit-ready')
                    || row.classList.contains('is-leaving')
                    || row.classList.contains('is-reflowing')
                )).length,
                pointerBlockedRows: rows.filter(
                    row => getComputedStyle(row).pointerEvents === 'none'
                ).length,
                clearDisabled: document.getElementById('clear-memory-btn').disabled,
            };
        }
        """
    )
    assert state == {
        "rowCount": 0,
        "pendingRows": 0,
        "pointerBlockedRows": 0,
        "clearDisabled": True,  # nothing is left to clear
    }


@pytest.mark.frontend
def test_memory_browser_delete_single_chat_item_uses_flip_reflow(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    """Per-row delete exits intact, then smoothly moves the surviving row into place."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)

    mock_page.goto(f"{running_server}/memory_browser?tab=recent")
    mock_page.wait_for_selector("#memory-chat-edit .chat-item", timeout=5000)
    expect(mock_page.locator("#memory-chat-edit .chat-item")).to_have_count(2)

    result = _run_and_observe_row_exit(mock_page, "#memory-chat-edit .delete-btn", 1)

    assert result["sawLeaving"] is True
    assert result["sawReflowing"] is True
    assert result["sawParticleCanvas"] is False
    assert result["elapsed"] <= 520
    assert result["scheduledDelays"]
    assert result["completionTransitions"] == 1
    assert any(option["duration"] == 160 for option in result["animationOptions"])
    assert any(option["duration"] == 240 for option in result["animationOptions"])
    assert len(result["followingRowTops"]) >= 4
    assert all(
        current <= previous + 0.5
        for previous, current in zip(
            result["followingRowTops"],
            result["followingRowTops"][1:],
        )
    )
    assert abs(result["followingRowTops"][-1] - result["followingRowTops"][-2]) <= 3
    exits = [option for option in result["animationOptions"] if option["duration"] == 160]
    assert [option["keyframes"][-1] for option in exits] == [{"opacity": 0, "transform": "scale(0.86)"}]
    expect(mock_page.locator("#memory-chat-edit .chat-item")).to_have_count(1)
    expect(mock_page.locator("#memory-chat-edit")).not_to_contain_text("你好，测试猫娘！")
    expect(mock_page.locator("#memory-chat-edit")).to_contain_text("你好主人！我是测试猫娘喵~")
    # the library's icon, in its danger ink
    expect(mock_page.locator("#memory-chat-edit .delete-btn svg.nk-icon")).to_have_count(1)
    expect(mock_page.locator("#memory-chat-edit .delete-btn")).to_have_css("color", _library_color(mock_page, "--nk-danger"))


@pytest.mark.frontend
def test_memory_browser_delete_respects_reduced_motion_synchronously(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    """Reduced motion skips every visual exit state and removes synchronously."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.emulate_media(reduced_motion="reduce")

    mock_page.goto(f"{running_server}/memory_browser?tab=recent")
    mock_page.wait_for_selector("#memory-chat-edit .chat-item", timeout=5000)
    expect(mock_page.locator("#memory-chat-edit .chat-item")).to_have_count(2)

    result = mock_page.evaluate(
        """
        async () => {
            const edit = document.getElementById('memory-chat-edit');
            const nativeAdd = DOMTokenList.prototype.add;
            let sawLeaving = false;
            const startedAt = performance.now();
            DOMTokenList.prototype.add = function (...tokens) {
                if (tokens.includes('is-leaving')) sawLeaving = true;
                return nativeAdd.apply(this, tokens);
            };
            try {
                edit.querySelector('.delete-btn').click();
                await Promise.resolve();
                const remainingRow = edit.querySelector('.chat-item');
                const remainingDelete = edit.querySelector('.delete-btn');
                const rowStyle = getComputedStyle(remainingRow);
                const deleteStyle = getComputedStyle(remainingDelete);
                return {
                    elapsed: performance.now() - startedAt,
                    count: edit.querySelectorAll('.chat-item').length,
                    sawLeaving,
                    particle: !!document.getElementById('memory-particle-canvas'),
                    rowTransform: rowStyle.transform,
                    rowTransitionDuration: rowStyle.transitionDuration,
                    deleteTransform: deleteStyle.transform,
                    deleteTransitionDuration: deleteStyle.transitionDuration,
                };
            } finally {
                DOMTokenList.prototype.add = nativeAdd;
            }
        }
        """
    )

    assert result["count"] == 1
    assert result["elapsed"] < 50
    assert result["sawLeaving"] is False
    assert result["particle"] is False
    assert result["rowTransform"] == "none"
    # Under reduced motion the style library clamps every transition to 0.01ms instead of removing
    # it; either way there is nothing left to wait for.
    assert all(
        float(value.rstrip("s")) <= 0.00001
        for value in result["rowTransitionDuration"].split(", ")
    ), result["rowTransitionDuration"]
    assert result["deleteTransform"] == "none"
    assert all(
        float(value.rstrip("s")) <= 0.00001
        for value in result["deleteTransitionDuration"].split(", ")
    ), result["deleteTransitionDuration"]


@pytest.mark.frontend
def test_memory_browser_reclick_does_not_reselect(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    """Refreshing the current role must not replay selection state."""
    _install_ready_memory_browser_routes(
        mock_page,
        seed_memory_file,
        recent_files=["recent_测试猫娘.json", "recent_备用猫娘.json"],
        current_catgirl="测试猫娘",
    )
    mock_page.goto(f"{running_server}/memory_browser")
    selected = mock_page.locator("#memory-file-list .cat-btn[aria-current='true']")
    unselected = mock_page.locator("#memory-file-list .cat-btn[aria-current='false']")
    expect(selected).to_have_count(1, timeout=10000)
    expect(unselected).to_have_count(1)
    expect(selected.locator("img.memory-role-card-face")).to_have_count(0)
    expect(unselected.locator("img.memory-role-card-face")).to_have_count(0)

    mock_page.evaluate(
        """
        () => {
            window.__selectedRoleAttributeMutations = [];
            const selected = document.querySelector('#memory-file-list .cat-btn[aria-current="true"]');
            window.__selectedRoleObserver = new MutationObserver(records => {
                records.forEach(record => window.__selectedRoleAttributeMutations.push(record.oldValue));
            });
            window.__selectedRoleObserver.observe(selected, {
                attributes: true,
                attributeFilter: ['aria-current'],
                attributeOldValue: true,
            });
        }
        """
    )
    with mock_page.expect_request("**/api/memory/recent_file?**"):
        _open_role_list(mock_page)
        selected.click()
    mock_page.wait_for_timeout(25)
    mutations = mock_page.evaluate(
        """
        () => {
            window.__selectedRoleObserver.disconnect();
            return window.__selectedRoleAttributeMutations;
        }
        """
    )
    assert mutations == []
    expect(selected.locator("img.memory-role-card-face")).to_have_count(0)


@pytest.mark.frontend
def test_memory_browser_role_sources_and_overflow_name_have_compact_feedback(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    long_name = "这是一个用于验证角色名称悬停滚动效果的非常非常长的角色名称"
    recent_files = [
        f"recent_{long_name}.json",
        "recent_外部角色.json",
        "recent_创意工坊角色.json",
    ]
    _install_ready_memory_browser_routes(
        mock_page,
        seed_memory_file,
        recent_files=recent_files,
        current_catgirl=long_name,
        card_origins={
            long_name: "self",
            "外部角色": "imported",
            "创意工坊角色": "steam",
        },
    )
    mock_page.add_init_script(
        """
        (() => {
            const nativeFetch = window.fetch.bind(window);
            window.fetch = (input, init) => {
                if (String(input).includes('/api/characters/card-metas')) {
                    return new Promise(resolve => {
                        window.__releaseMemoryRoleMetas = () => {
                            resolve(nativeFetch(input, init));
                        };
                    });
                }
                return nativeFetch(input, init);
            };
        })();
        """
    )

    mock_page.goto(f"{running_server}/memory_browser")
    expect(mock_page.locator("#memory-file-list .cat-btn")).to_have_count(
        3,
        timeout=10000,
    )
    expect(mock_page.locator("#memory-file-list .memory-role-source")).to_have_count(0)
    mock_page.wait_for_function(
        "() => typeof window.__releaseMemoryRoleMetas === 'function'"
    )
    mock_page.evaluate("window.__releaseMemoryRoleMetas()")
    expect(mock_page.locator("#memory-file-list .memory-role-source")).to_have_count(
        3,
        timeout=10000,
    )
    expect(mock_page.locator(".memory-role-source.is-self")).to_have_count(1)
    expect(mock_page.locator(".memory-role-source.is-imported")).to_have_count(1)
    expect(mock_page.locator(".memory-role-source.is-steam")).to_have_count(1)
    expect(mock_page.locator(".memory-role-source.is-self svg")).to_have_count(1)
    expect(mock_page.locator(".memory-role-source.is-imported svg")).to_have_count(1)
    expect(mock_page.locator(".memory-role-source.is-steam svg")).to_have_count(1)
    expect(
        mock_page.locator(
            '.memory-role-source.is-steam svg path[fill="currentColor"]'
        )
    ).to_have_count(1)

    # The role list is folded behind her name: open it, then look at the rows.
    _open_role_list(mock_page)
    _settle_animations(mock_page.locator("#memory-role-panel"))
    source_layout = mock_page.locator(
        "#memory-file-list .cat-btn[data-catname='外部角色']"
    ).evaluate(
        """
        button => {
            const nameRect = button.querySelector('.memory-role-name-viewport').getBoundingClientRect();
            const sourceRect = button.querySelector('.memory-role-source').getBoundingClientRect();
            const buttonRect = button.getBoundingClientRect();
            return {
                rowIsLaidOut: buttonRect.width > 0 && sourceRect.width > 0,
                sourceAfterName: sourceRect.left >= nameRect.right,
                sourceAtTrailingEdge: buttonRect.right - sourceRect.right <= 13,
            };
        }
        """
    )
    assert source_layout == {
        "rowIsLaidOut": True,
        "sourceAfterName": True,
        "sourceAtTrailingEdge": True,
    }

    imported_source = mock_page.locator(".memory-role-source.is-imported")
    imported_source.hover()
    expect(imported_source.locator(".memory-role-source-tooltip")).to_be_visible()
    mock_page.evaluate(
        """
        () => {
            const originalTranslate = window.t;
            window.t = (key, params) => {
                if (key === 'character.cardOriginImported') return 'IMPORTED';
                if (key === 'memory.roleSourceTooltip') {
                    return `SOURCE: ${params.source}`;
                }
                return originalTranslate(key, params);
            };
            window.dispatchEvent(new Event('localechange'));
        }
        """
    )
    expect(imported_source.locator(".memory-role-source-tooltip")).to_have_text(
        "SOURCE: IMPORTED"
    )
    expect(
        mock_page.locator(
            "#memory-file-list .cat-btn[data-catname='外部角色']"
        )
    ).to_have_attribute("aria-label", "外部角色. SOURCE: IMPORTED")

    long_role = mock_page.locator(
        f"#memory-file-list .cat-btn[data-catname='{long_name}']"
    )
    long_role.hover()
    expect(long_role).to_have_class(re.compile(r"\bis-name-overflowing\b"))
    assert long_role.locator(".memory-role-name").evaluate(
        """
        element => Number.parseFloat(
            element.style.getPropertyValue('--memory-role-name-shift')
        ) < 0
        """
    )
    mock_page.wait_for_timeout(700)
    assert long_role.locator(".memory-role-name").evaluate(
        """
        element => {
            const style = getComputedStyle(element);
            return style.animationName === 'memory-role-name-marquee'
                && style.transform !== 'none';
        }
        """
    )
    mock_page.mouse.move(1, 1)
    assert long_role.locator(".memory-role-name").evaluate(
        """
        element => {
            const style = getComputedStyle(element);
            const matrix = new DOMMatrixReadOnly(style.transform);
            return Math.abs(matrix.m41) < 0.01
                && style.animationName === 'none'
                && style.transitionDuration === '0s';
        }
        """
    )


def test_memory_browser_task4_static_visual_contract() -> None:
    project_root = Path(__file__).parents[2]
    css = (project_root / "static/css/memory_browser.css").read_text(encoding="utf-8")
    dark_css = (project_root / "static/css/dark-mode.css").read_text(encoding="utf-8")
    js = _memory_browser_source(project_root)
    template = (project_root / "templates/memory_browser.html").read_text(encoding="utf-8")

    assert "transition: all" not in css
    assert "memory-particle-canvas" not in css
    assert "memory-particle-canvas" not in js
    assert "blur(" not in css
    assert "cubic-bezier(0.34, 1.56" not in css
    imprint_css = (project_root / "static/css/memory_browser_imprint.css").read_text(encoding="utf-8")
    assert "transition: all" not in imprint_css
    assert "blur(" not in imprint_css
    assert "cubic-bezier(0.34, 1.56" not in imprint_css
    history_css = (project_root / "static/css/memory_browser_history.css").read_text(encoding="utf-8")
    assert "transition: all" not in history_css
    assert "blur(" not in history_css
    assert "cubic-bezier(0.34, 1.56" not in history_css
    recent_css = (project_root / "static/css/memory_browser_recent.css").read_text(encoding="utf-8")
    assert '.cat-btn[aria-current="true"]::after' not in css
    assert "mask: url('/static/icons/paw_ui.png')" not in css
    assert "memory-role-source-tooltip" in css
    assert "memory-role-name-viewport" in js
    assert "/api/characters/card-metas" in js
    assert "await fetch('/api/characters/card-metas')" not in js
    assert "syncMemoryRoleSourceCopies();" in js
    assert "mask-image" not in css.split(".memory-role-source", 1)[1].split(
        ".memory-limited-state", 1
    )[0]
    row_exit_duration = int(re.search(r"MEMORY_ROW_EXIT_MS\s*=\s*(\d+)", js).group(1))
    assert 140 <= row_exit_duration <= 180
    # Both themes come from the style-library variables: the page does not load dark-mode.css,
    # and the block that page had in it is gone.
    assert "memory-browser-page" not in dark_css
    assert "dark-mode.css" not in template
    # No sheet writes a colour of its own anywhere, nor a second set for the dark theme: every colour is a
    # variable of the style library. The one literal left is the #000 of a fade mask, where it means "opaque".
    colour_literal = re.compile(
        r"#[0-9a-fA-F]{3,8}\b|\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch)\("
        r"|(?<![-\w])(?:white|black|gr[ae]y|silver|red|green|blue|orange|yellow|pink|purple|gold)(?![-\w])"
    )
    panels_css = (project_root / "static/css/memory_browser_panels.css").read_text(encoding="utf-8")
    profile_css = (project_root / "static/css/memory_browser_profile.css").read_text(encoding="utf-8")
    sheet_css = (project_root / "static/css/memory_browser_sheet.css").read_text(encoding="utf-8")
    for name, sheet in (
        ("memory_browser.css", css),
        ("memory_browser_imprint.css", imprint_css),
        ("memory_browser_recent.css", recent_css),
        ("memory_browser_history.css", history_css),
        ("memory_browser_panels.css", panels_css),
        ("memory_browser_profile.css", profile_css),
        ("memory_browser_sheet.css", sheet_css),
    ):
        rules = re.sub(r"/\*.*?\*/", "", sheet, flags=re.S)
        assert "[data-theme" not in rules, name
        literals = []
        for prop, value in re.findall(r"([-\w]+)\s*:\s*([^;{}]+)[;}]", rules):
            value = re.sub(r"url\([^)]*\)|\"[^\"]*\"|'[^']*'", "", value)
            if prop in ("mask-image", "-webkit-mask-image"):
                value = value.replace("#000", "")
            if colour_literal.search(value):
                literals.append(f"{prop}: {value.strip()}")
        assert literals == [], name
    # Colours, sizes and times are read from the library directly. What is still called --memory-* says where
    # something is or how wide it is on this page, and nothing else.
    geometry = {
        "--memory-page-min-width", "--memory-page-inline", "--memory-header-block", "--memory-window-buttons",
        "--memory-sheet-inline", "--memory-toc-before", "--memory-toc-after", "--memory-floating-panel-top",
        "--memory-manage-menu-room", "--memory-role-panel-top", "--memory-role-panel-left", "--memory-role-panel-width",
        "--memory-role-name-shift", "--memory-role-name-duration", "--memory-surface-display",
    }
    sheets = sorted((project_root / "static/css").glob("memory_browser*.css"))
    assert len(sheets) == 7
    scripts = [*sorted((project_root / "static/js").glob("memory_browser*.js")), project_root / "static/js/memory_habitual_phrases.js"]
    assert len(scripts) == 6
    modules = sorted((project_root / "static/js/memory_browser").glob("*.js"))
    assert modules
    scripts.extend(modules)
    markup = project_root / "templates/memory_browser.html"
    for path in (*sheets, *scripts, markup):
        text = re.sub(r"/\*.*?\*/|<!--.*?-->", "", path.read_text(encoding="utf-8"), flags=re.S)
        assert set(re.findall(r"--memory-[\w-]+", text)) <= geometry, path.name
    # Nor does the markup or a script colour anything by itself: it names a class, and the sheet says what that looks
    # like. Only the star map has colours of its own: it paints the clusters on a canvas, and the dots beside it alike.
    for path in (*scripts, markup):
        text = path.read_text(encoding="utf-8")
        assert "cssText" not in text, path.name
        assert "var(--" not in text, path.name
        inline = re.findall(r"\bstyle=(?:\"[^\"]*\"|'[^']*')", text)
        assert [style for style in inline if style != 'style="display:none;"'] == [], path.name
        if path.name != "memory_browser_star_map.js":
            assert re.findall(r"['\"]#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{3})['\"]|\b(?:rgba?|hsla?)\(", text) == [], path.name
            # a colour by its name counts as well: style.color = 'red', setProperty('background', 'white')
            assert re.findall(
                r"\.style\.(?:\w*[cC]olor|background|fill|stroke|border\w*|outline|boxShadow)\s*=\s*['\"`][^'\"`]"
                r"|setProperty\(\s*['\"](?:[\w-]*color|background|fill|stroke|border[\w-]*|outline|box-shadow)['\"]\s*,\s*['\"`][^'\"`]",
                text,
            ) == [], path.name

    ids = re.findall(r'\bid="([^"]+)"', template)
    assert len(ids) == len(set(ids))
    for asset in (
        "static/icons/delete.png",
        "static/icons/exclamation.png",
        "static/icons/close_button.png",
    ):
        assert (project_root / asset).is_file()


_BODY_SENTENCE = "博士正在和小猫娘一起挖铁矿，刚找到一批可以做铁镐。"
_OLDER_SENTENCE = "几天前两人养过一株窗台幼苗，并烤了草莓蛋糕。"


def _write_memo_seed(clean_user_data_dir, divider: str):
    """Seed a recent.json with a memo body, a `---` separator in the specified form, and older text.

    `divider` is the complete separator fragment between the body and older section (including surrounding newlines), so the test
    covers spacing variations an LLM might produce (missing blank lines / extra blank lines / multiple hyphens)."""
    app_root = Path(clean_user_data_dir) / "N.E.K.O"
    memory_dir = app_root / "memory"
    memory_dir.mkdir(parents=True, exist_ok=True)
    catgirl_dir = memory_dir / "测试猫娘"
    catgirl_dir.mkdir(parents=True, exist_ok=True)

    memo_text = f"先前对话的备忘录: {_BODY_SENTENCE}{divider}{_OLDER_SENTENCE}"
    test_data = [
        {
            "type": "system",
            "data": {
                "content": memo_text,
                "additional_kwargs": {},
                "response_metadata": {},
                "type": "system",
                "name": None,
                "id": None,
                "example": False,
            },
        }
    ]

    memory_file = catgirl_dir / "recent.json"
    atomic_write_json(memory_file, test_data, ensure_ascii=False, indent=2)
    return memory_file


@pytest.fixture
def seed_memory_file_with_older_divider(clean_user_data_dir, running_server):
    """Seed file: the memo uses the canonical `\\n\\n---\\n\\n` divider (the LLM strictly follows the prompt's format)."""
    return _write_memo_seed(clean_user_data_dir, "\n\n---\n\n")


@pytest.mark.frontend
@pytest.mark.parametrize("seed_fixture", ["seed_memory_file", "seed_memory_file_with_older_divider"])
def test_memory_seed_uses_the_ready_browser_policy(clean_user_data_dir, request, seed_fixture):
    policy_path = Path(clean_user_data_dir) / "N.E.K.O" / "state" / "storage_policy.json"
    initial_policy = policy_path.read_bytes()
    assert json.loads(initial_policy)["first_run_completed"] is True
    memory_file = request.getfixturevalue(seed_fixture)
    assert memory_file.is_file()
    assert policy_path.read_bytes() == initial_policy


@pytest.mark.frontend
def test_memory_browser_renders_older_section_when_divider_present(
    mock_page: Page,
    running_server: str,
    seed_memory_file_with_older_divider,
):
    """When a memo contains `\\n\\n---\\n\\n`, the frontend must render the \"Older\" section as a paragraph of its own,
    under a `memo-older-label` heading, and each of the two opens as an input box of its own.

    This implements the hard separator contract in SUMMARY_STALE_HINT — the end-to-end test pins the contract
    between LLM output and frontend recognition.
    """
    mock_page.on("console", lambda msg: print(f"Browser Console: {msg.text}"))
    _install_ready_memory_browser_routes(mock_page, seed_memory_file_with_older_divider)

    mock_page.goto(f"{running_server}/memory_browser?tab=recent")
    mock_page.wait_for_selector("#memory-file-list button.cat-btn", state="attached", timeout=10000)
    _open_role_list(mock_page)
    mock_page.locator("#memory-file-list button.cat-btn", has_text="测试猫娘").first.click()

    # Main part: excludes `---` and the trailing text
    texts = mock_page.locator(f"{RECENT_NOTE} .recent-note-text")
    expect(texts).to_have_count(2, timeout=5000)
    body_value = _edit_memo(mock_page).input_value()
    assert "正在和小猫娘一起挖铁矿" in body_value
    assert "---" not in body_value, "主体段不应含分隔符——已被 splitter 切掉"
    assert "草莓蛋糕" not in body_value, "尾段文本应只出现在 older textarea"

    # Separate "Older" label and input box
    expect(mock_page.locator(".memo-older-label")).to_have_text("较久前")
    older_value = _edit_memo(mock_page, older=True).input_value()
    assert "草莓蛋糕" in older_value
    assert "正在和小猫娘一起挖铁矿" not in older_value


@pytest.mark.frontend
@pytest.mark.parametrize(
    "divider",
    [
        pytest.param("\n---\n", id="single_newline_each_side"),
        pytest.param("\n\n---\n", id="blank_before_only"),
        pytest.param("\n---\n\n", id="blank_after_only"),
        pytest.param("\n\n\n---\n\n", id="extra_blank_before"),
        pytest.param("\n\n----\n\n", id="four_dashes"),
        pytest.param("\n\n-----\n\n", id="five_dashes"),
    ],
)
def test_memory_browser_splits_non_canonical_divider_spacing(
    mock_page: Page,
    running_server: str,
    clean_user_data_dir,
    divider,
):
    """LLM output often drifts in practice: missing blank lines, extra blank lines, or extra hyphens — the splitter must handle all of them.

    Regression for Codex review on PR #1358: the original regex
    required a blank line both before and after `---`; if either was missing it was not recognized, leaving the trailing section in the body
    textarea. The fixed regex requires only that `---` be on its own line (with at least one newline on each side)."""
    mock_page.on("console", lambda msg: print(f"Browser Console: {msg.text}"))
    memory_file = _write_memo_seed(clean_user_data_dir, divider)
    _install_ready_memory_browser_routes(mock_page, memory_file)

    mock_page.goto(f"{running_server}/memory_browser?tab=recent")
    mock_page.wait_for_selector("#memory-file-list button.cat-btn", state="attached", timeout=10000)
    _open_role_list(mock_page)
    mock_page.locator("#memory-file-list button.cat-btn", has_text="测试猫娘").first.click()
    expect(mock_page.locator(f"{RECENT_NOTE} .recent-note-text")).to_have_count(2, timeout=5000)

    older_value = _edit_memo(mock_page, older=True).input_value()
    body_value = _edit_memo(mock_page).input_value()
    assert _BODY_SENTENCE in body_value
    # Narrow this to separators with "≥3 hyphens" — one or two hyphens may be valid in body text
    # (dates, compound words), and should not trigger this assertion.
    assert "---" not in body_value, "body 不应残留分隔符"
    assert _OLDER_SENTENCE in older_value


@pytest.mark.frontend
def test_memory_browser_saves_memo_with_divider_roundtrip(
    mock_page: Page,
    running_server: str,
    seed_memory_file_with_older_divider,
):
    """After editing either textarea and saving, the payload sent to the backend must reassemble into canonical `\\n\\n---\\n\\n`
    form — do not omit the trailing section or use another separator."""
    mock_page.on("console", lambda msg: print(f"Browser Console: {msg.text}"))

    saved_payloads: list[dict] = []

    app_root = seed_memory_file_with_older_divider.parents[2]

    def handle_bootstrap(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "current_root": str(app_root),
                "recommended_root": str(app_root),
                "legacy_sources": [],
                "selection_required": False,
                "migration_pending": False,
                "recovery_required": False,
                "blocking_reason": "",
            },
        )

    def handle_recent_files(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            json={"files": ["recent_测试猫娘.json"]},
        )

    def handle_current_catgirl(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            json={"current_catgirl": "测试猫娘"},
        )

    def handle_recent_file(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "content": seed_memory_file_with_older_divider.read_text(encoding="utf-8"),
                "fingerprint": "fp",
                "identity_token": "token",
            },
        )

    def handle_review_config(route):
        route.fulfill(status=200, content_type="application/json", json={"enabled": True})

    def handle_save(route):
        saved_payloads.append(_request_json(route))
        route.fulfill(
            status=200,
            content_type="application/json",
            json={"success": True, "need_refresh": False},
        )

    mock_page.route("**/api/storage/location/bootstrap", handle_bootstrap)
    mock_page.route("**/api/memory/recent_files", handle_recent_files)
    mock_page.route("**/api/characters/current_catgirl", handle_current_catgirl)
    mock_page.route("**/api/memory/recent_file?**", handle_recent_file)
    mock_page.route("**/api/memory/review_config", handle_review_config)
    mock_page.route("**/api/memory/recent_file/save", handle_save)

    mock_page.goto(f"{running_server}/memory_browser?tab=recent")
    mock_page.wait_for_selector("#memory-file-list button.cat-btn", state="attached", timeout=10000)
    _open_role_list(mock_page)
    mock_page.locator("#memory-file-list button.cat-btn", has_text="测试猫娘").first.click()
    expect(mock_page.locator(f"{RECENT_NOTE} .recent-note-text.is-older")).to_have_count(1, timeout=5000)

    # Rewrite the trailing section
    _edit_memo(mock_page, older=True).fill("几天前的旧事件——已归档。")
    # Open the other part: the first one is put away with its text kept
    _edit_memo(mock_page)

    with mock_page.expect_response(
        lambda r: "/api/memory/recent_file/save" in r.url
        and r.request.method == "POST"
        and r.status == 200
    ):
        mock_page.locator("#save-memory-btn").click()

    assert len(saved_payloads) == 1
    chat = saved_payloads[0]["chat"]
    system_msgs = [m for m in chat if m.get("role") == "system"]
    assert len(system_msgs) == 1
    saved_text = system_msgs[0]["text"]

    # 1) Still starts with the localized prefix
    assert saved_text.startswith("先前对话的备忘录: ")
    # 2) Main section is preserved
    assert "正在和小猫娘一起挖铁矿" in saved_text
    # 3) Trailing section was rewritten
    assert "几天前的旧事件——已归档。" in saved_text
    # 4) Separator is canonical `\n\n---\n\n`
    assert "\n\n---\n\n" in saved_text
    # 5) `---` appears only once in the full text
    assert saved_text.count("\n---\n") == 1


@pytest.mark.frontend
def test_memory_browser_preserves_leading_indent_in_older_section(
    mock_page: Page,
    running_server: str,
    seed_memory_file_with_older_divider,
):
    """Regression for Codex review on PR #1358: composeMemo must not strip meaningful indentation at the start of the older section
    as noise — it may strip only whole blank lines. For example, if the user types a nested list in the older textarea
    (leading 2 spaces / tab), saving must preserve it byte for byte."""
    mock_page.on("console", lambda msg: print(f"Browser Console: {msg.text}"))

    saved_payloads: list[dict] = []
    app_root = seed_memory_file_with_older_divider.parents[2]

    def handle_bootstrap(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "current_root": str(app_root),
                "recommended_root": str(app_root),
                "legacy_sources": [],
                "selection_required": False,
                "migration_pending": False,
                "recovery_required": False,
                "blocking_reason": "",
            },
        )

    def handle_recent_files(route):
        route.fulfill(status=200, content_type="application/json", json={"files": ["recent_测试猫娘.json"]})

    def handle_current_catgirl(route):
        route.fulfill(status=200, content_type="application/json", json={"current_catgirl": "测试猫娘"})

    def handle_recent_file(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "content": seed_memory_file_with_older_divider.read_text(encoding="utf-8"),
                "fingerprint": "fp",
                "identity_token": "token",
            },
        )

    def handle_review_config(route):
        route.fulfill(status=200, content_type="application/json", json={"enabled": True})

    def handle_save(route):
        saved_payloads.append(_request_json(route))
        route.fulfill(status=200, content_type="application/json", json={"success": True, "need_refresh": False})

    mock_page.route("**/api/storage/location/bootstrap", handle_bootstrap)
    mock_page.route("**/api/memory/recent_files", handle_recent_files)
    mock_page.route("**/api/characters/current_catgirl", handle_current_catgirl)
    mock_page.route("**/api/memory/recent_file?**", handle_recent_file)
    mock_page.route("**/api/memory/review_config", handle_review_config)
    mock_page.route("**/api/memory/recent_file/save", handle_save)

    mock_page.goto(f"{running_server}/memory_browser?tab=recent")
    mock_page.wait_for_selector("#memory-file-list button.cat-btn", state="attached", timeout=10000)
    _open_role_list(mock_page)
    mock_page.locator("#memory-file-list button.cat-btn", has_text="测试猫娘").first.click()
    expect(mock_page.locator(f"{RECENT_NOTE} .recent-note-text.is-older")).to_have_count(1, timeout=5000)

    # Write content whose first character has 2 spaces of indentation and following lines have 4 spaces (simulates a nested list)
    indented_older = "  顶层条目一\n    子条目 a\n    子条目 b"
    _edit_memo(mock_page, older=True).fill(indented_older)
    _edit_memo(mock_page)

    with mock_page.expect_response(
        lambda r: "/api/memory/recent_file/save" in r.url
        and r.request.method == "POST"
        and r.status == 200
    ):
        mock_page.locator("#save-memory-btn").click()

    assert len(saved_payloads) == 1
    saved_text = next(
        m["text"] for m in saved_payloads[0]["chat"] if m.get("role") == "system"
    )

    # Key assertion: immediately after the separator is `  Top-level item one`; the leading 2 spaces were not stripped
    assert "\n\n---\n\n  顶层条目一\n    子条目 a\n    子条目 b" in saved_text, (
        f"older 段前导缩进被吞掉了，实际保存：{saved_text!r}"
    )


@pytest.mark.frontend
@pytest.mark.parametrize("endpoint,checkbox_id,text_id", MEMORY_TOGGLE_CONFIGS, ids=["review", "powerful"])
@pytest.mark.parametrize("initial_enabled", [False, True], ids=["off", "on"])
def test_memory_browser_toggle_waits_for_initial_read(
    mock_page: Page, running_server: str, seed_memory_file, endpoint, checkbox_id, text_id, initial_enabled
):
    """Unknown settings cannot be changed before the captured read is delivered."""
    state = _install_delayed_memory_toggle_routes(
        mock_page, seed_memory_file, endpoint, initial_enabled=initial_enabled
    )
    mock_page.goto(f"{running_server}/memory_browser")
    mock_page.wait_for_function("window.__memoryConfigReadCaptured === true")
    _open_auxiliary_panel(mock_page, "settings")
    checkbox = mock_page.locator(f"#{checkbox_id}")
    text = mock_page.locator(f"#{text_id}")
    label = mock_page.locator(f"label.auto-review-toggle-btn[for='{checkbox_id}']")
    expect(checkbox).to_be_disabled()
    expect(text).to_have_attribute("data-i18n", "common.loading")
    # the state is said where the note about the switch stands otherwise
    status = mock_page.locator(f"#{checkbox_id.removesuffix('-checkbox')}-status")
    hint = mock_page.locator(f"#{checkbox_id.removesuffix('-checkbox')}-hint")
    expect(status).to_be_visible()
    expect(hint).to_be_hidden()
    _settle_animations(mock_page.locator("#memory-settings-panel"))
    status_place = status.bounding_box()
    label.click(force=True)
    assert mock_page.evaluate("window.__memoryConfigPostCount") == 0
    expect(checkbox).not_to_be_checked()
    assert state["post_route"] is None

    _release_memory_config_read(mock_page)
    expect(checkbox).to_be_enabled()
    expect(status).to_be_hidden()
    expect(hint).to_be_visible()
    assert [hint.bounding_box()[side] for side in "xy"] == pytest.approx([status_place[side] for side in "xy"], abs=2)
    expect(checkbox).to_be_checked(checked=initial_enabled)
    expect(text).to_have_attribute("data-i18n", "memory.enabled" if initial_enabled else "memory.disabled")
    with mock_page.expect_request(lambda request: endpoint in request.url and request.method == "POST"):
        label.click()
    assert _request_json(state["post_route"]) == {"enabled": not initial_enabled}
    state["enabled"] = not initial_enabled
    state["post_route"].fulfill(status=200, json={"success": True, "enabled": state["enabled"]})
    expect(checkbox).to_be_enabled()
    expect(checkbox).to_be_checked(checked=state["enabled"])
    expect(text).to_have_attribute("data-i18n", "memory.enabled" if state["enabled"] else "memory.disabled")


@pytest.mark.frontend
@pytest.mark.parametrize("endpoint,checkbox_id,text_id", MEMORY_TOGGLE_CONFIGS, ids=["review", "powerful"])
def test_memory_browser_toggle_serializes_saves(
    mock_page: Page, running_server: str, seed_memory_file, endpoint, checkbox_id, text_id
):
    """Another click cannot send a second save until this toggle is ready."""
    state = _install_delayed_memory_toggle_routes(mock_page, seed_memory_file, endpoint)
    mock_page.goto(f"{running_server}/memory_browser")
    mock_page.wait_for_function("window.__memoryConfigReadCaptured === true")
    _release_memory_config_read(mock_page)
    _open_auxiliary_panel(mock_page, "settings")
    checkbox = mock_page.locator(f"#{checkbox_id}")
    label = mock_page.locator(f"label.auto-review-toggle-btn[for='{checkbox_id}']")
    expect(checkbox).to_be_enabled()
    with mock_page.expect_request(lambda request: endpoint in request.url and request.method == "POST"):
        label.click()
    first = state["post_route"]
    assert _request_json(first) == {"enabled": True}
    expect(checkbox).to_be_disabled()
    expect(checkbox).to_be_checked()
    expect(mock_page.locator(f"#{text_id}")).to_have_attribute("data-i18n", "common.loading")
    other_id = next(item[1] for item in MEMORY_TOGGLE_CONFIGS if item[1] != checkbox_id)
    expect(mock_page.locator(f"#{other_id}")).to_be_enabled()

    label.click(force=True)
    # Also verify the handler guard against an extra change event while busy.
    checkbox.dispatch_event("change")
    assert mock_page.evaluate("window.__memoryConfigPostCount") == 1
    expect(checkbox).to_be_checked()
    assert len(state["posts"]) == 1
    state["enabled"] = True
    first.fulfill(status=200, json={"success": True, "enabled": True})
    expect(checkbox).to_be_enabled()
    expect(checkbox).to_be_checked()

    with mock_page.expect_request(lambda request: endpoint in request.url and request.method == "POST"):
        label.click()
    assert mock_page.evaluate("window.__memoryConfigPostCount") == 2
    assert len(state["posts"]) == 2
    assert _request_json(state["post_route"]) == {"enabled": False}
    state["enabled"] = False
    state["post_route"].fulfill(status=200, json={"success": True, "enabled": False})
    expect(checkbox).to_be_enabled()
    expect(checkbox).not_to_be_checked()
    expect(mock_page.locator(f"#{text_id}")).to_have_attribute("data-i18n", "memory.disabled")


@pytest.mark.frontend
@pytest.mark.parametrize("endpoint,checkbox_id,text_id", MEMORY_TOGGLE_CONFIGS, ids=["review", "powerful"])
@pytest.mark.parametrize("failure", ["rejected", "network_after_write", "invalid_json", "http"])
def test_memory_browser_failed_save_reloads_actual_setting(
    mock_page: Page, running_server: str, seed_memory_file, endpoint, checkbox_id, text_id, failure
):
    """A failed acknowledgement can mean either no write or a completed write."""
    state = _install_delayed_memory_toggle_routes(mock_page, seed_memory_file, endpoint, initial_enabled=True)
    mock_page.goto(f"{running_server}/memory_browser")
    mock_page.wait_for_function("window.__memoryConfigReadCaptured === true")
    _release_memory_config_read(mock_page)
    _open_auxiliary_panel(mock_page, "settings")
    checkbox = mock_page.locator(f"#{checkbox_id}")
    expect(checkbox).to_be_enabled()
    with mock_page.expect_request(lambda request: endpoint in request.url and request.method == "POST"):
        mock_page.locator(f"label.auto-review-toggle-btn[for='{checkbox_id}']").click()
    assert _request_json(state["post_route"]) == {"enabled": False}
    if failure == "network_after_write":
        state["enabled"] = False
        state["post_route"].abort("failed")
    elif failure == "rejected":
        state["post_route"].fulfill(status=200, json={"success": False})
    elif failure == "invalid_json":
        state["post_route"].fulfill(status=200, body="invalid JSON")
    else:
        state["post_route"].fulfill(status=500, json={"success": True, "enabled": False})
    status = mock_page.locator(f"#{checkbox_id.removesuffix('-checkbox')}-status")
    if failure == "network_after_write":
        expect(status).to_be_hidden()
    else:
        expect(status).to_have_attribute("data-i18n", "memory.saveFailedGeneral")
        expect(status).to_be_visible()
    expect(checkbox).to_be_enabled()
    expect(checkbox).to_be_checked(checked=state["enabled"])
    expect(mock_page.locator(f"#{text_id}")).to_have_attribute(
        "data-i18n", "memory.enabled" if state["enabled"] else "memory.disabled"
    )
    assert state["reads"] == 2


@pytest.mark.frontend
@pytest.mark.parametrize("endpoint,checkbox_id,text_id", MEMORY_TOGGLE_CONFIGS, ids=["review", "powerful"])
@pytest.mark.parametrize("failure", ["http", "invalid_json", "invalid_value", "network"])
def test_memory_browser_failed_initial_read_can_retry(
    mock_page: Page, running_server: str, seed_memory_file, endpoint, checkbox_id, text_id, failure
):
    """A failed or malformed read never enables editing a guessed value."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    requests = []

    def handle_config(route):
        requests.append(route.request.method)
        if len(requests) > 1:
            route.fulfill(status=200, json={"enabled": True})
        elif failure == "network":
            route.abort("failed")
        elif failure == "invalid_json":
            route.fulfill(status=200, body="invalid JSON")
        elif failure == "invalid_value":
            route.fulfill(status=200, json={"enabled": "false"})
        else:
            route.fulfill(status=503, json={"error": "read failed"})

    mock_page.route(f"**{endpoint}", handle_config)
    mock_page.goto(f"{running_server}/memory_browser")
    _open_auxiliary_panel(mock_page, "settings")
    checkbox = mock_page.locator(f"#{checkbox_id}")
    retry = mock_page.locator(f"#{checkbox_id.removesuffix('-checkbox')}-retry")
    expect(mock_page.locator(f"#{text_id}")).to_have_attribute("data-i18n", "common.loadFailed")
    expect(checkbox).to_be_disabled()
    expect(retry).to_be_visible()
    expect(mock_page.locator(f"#{checkbox_id.removesuffix('-checkbox')}-repair")).to_be_hidden()
    mock_page.locator(f"label.auto-review-toggle-btn[for='{checkbox_id}']").click(force=True)
    retry.click()
    expect(checkbox).to_be_enabled()
    expect(checkbox).to_be_checked()
    expect(mock_page.locator(f"#{text_id}")).to_have_attribute("data-i18n", "memory.enabled")
    expect(retry).to_be_hidden()
    assert requests == ["GET", "GET"]


@pytest.mark.frontend
@pytest.mark.parametrize("endpoint,checkbox_id,text_id", MEMORY_TOGGLE_CONFIGS, ids=["review", "powerful"])
def test_memory_browser_failed_save_and_read_requires_retry(
    mock_page: Page, running_server: str, seed_memory_file, endpoint, checkbox_id, text_id
):
    """A failed recovery read keeps editing blocked until a successful retry."""
    state = _install_delayed_memory_toggle_routes(mock_page, seed_memory_file, endpoint, initial_enabled=True)
    mock_page.goto(f"{running_server}/memory_browser")
    mock_page.wait_for_function("window.__memoryConfigReadCaptured === true")
    _release_memory_config_read(mock_page)
    _open_auxiliary_panel(mock_page, "settings")
    checkbox = mock_page.locator(f"#{checkbox_id}")
    expect(checkbox).to_be_enabled()
    checkbox.focus()
    with mock_page.expect_request(lambda request: endpoint in request.url and request.method == "POST"):
        mock_page.keyboard.press("Space")
    mock_page.wait_for_function("window.__memoryConfigPostRoutesCaptured === 1")
    state["enabled"] = False
    state["fail_read"] = True
    state["post_route"].abort("failed")
    retry = mock_page.locator(f"#{checkbox_id.removesuffix('-checkbox')}-retry")
    expect(retry).to_be_visible()
    expect(retry).to_be_focused()
    expect(checkbox).to_be_disabled()
    expect(checkbox).to_be_checked()
    expect(mock_page.locator(f"#{text_id}")).to_have_attribute("data-i18n", "common.loadFailed")
    state["fail_read"] = False
    retry.click()
    expect(checkbox).to_be_enabled()
    expect(checkbox).to_be_focused()
    expect(checkbox).not_to_be_checked()
    expect(retry).to_be_hidden()
    assert state["reads"] == 3


@pytest.mark.frontend
def test_memory_browser_auto_review_toggle(mock_page: Page, running_server: str, seed_memory_file):
    """Test that the auto-review toggle works and persists."""
    mock_page.on("console", lambda msg: print(f"Browser Console: {msg.text}"))
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    
    mock_page.goto(f"{running_server}/memory_browser")
    _open_auxiliary_panel(mock_page, "settings")
    
    # Wait for the page to fully initialize
    mock_page.wait_for_selector("#memory-file-list button.cat-btn", state="attached", timeout=10000)
    
    # The auto-review checkbox should be present
    checkbox = mock_page.locator("#review-toggle-checkbox")
    expect(checkbox).to_be_attached()
    expect(checkbox).to_be_enabled()
    
    # Default is enabled (checked), toggle it off
    initial_state = checkbox.is_checked()
    
    # Toggle the checkbox via its label (since checkbox is styled via label)
    label = mock_page.locator("label.auto-review-toggle-btn[for='review-toggle-checkbox']")
    
    # Intercept the POST to /api/memory/review_config
    with mock_page.expect_response(
        lambda r: "/api/memory/review_config" in r.url and r.request.method == "POST" and r.status == 200
    ):
        label.click()
    
    # Verify the checkbox state toggled
    new_state = checkbox.is_checked()
    assert new_state != initial_state, "Checkbox state should have toggled"
    
    # Reload and verify the state persisted
    mock_page.reload()
    mock_page.wait_for_selector("#review-toggle-checkbox", state="attached", timeout=10000)
    expect(mock_page.locator("#review-toggle-checkbox")).to_be_checked(checked=new_state, timeout=5000)


@pytest.mark.frontend
def test_memory_browser_storage_bootstrap_blocks_memory_apis(mock_page: Page, running_server: str):
    """Storage bootstrap must run before ordinary memory APIs in limited mode."""
    requested_paths = []

    def handle_bootstrap(route):
        requested_paths.append("/api/storage/location/bootstrap")
        route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "current_root": "/tmp/current/N.E.K.O",
                "recommended_root": "/tmp/recommended/N.E.K.O",
                "legacy_sources": [],
                "selection_required": True,
                "migration_pending": False,
                "recovery_required": False,
                "blocking_reason": "selection_required",
            },
        )

    def handle_memory_api(route):
        requested_paths.append(route.request.url)
        route.fulfill(status=500, content_type="application/json", json={"error": "memory api should not be called"})

    mock_page.route("**/api/storage/location/bootstrap", handle_bootstrap)
    mock_page.route("**/api/memory/recent_files", handle_memory_api)
    mock_page.route("**/api/memory/review_config", handle_memory_api)
    mock_page.route("**/api/memory/powerful_memory_config", handle_memory_api)

    mock_page.goto(f"{running_server}/memory_browser")

    expect(mock_page.locator("#storage-location-status")).to_contain_text("存储位置", timeout=5000)
    expect(mock_page.locator("#memory-chat-edit .memory-limited-state")).to_be_visible()
    # the line that stands where the roles would be takes its colour from the library
    expect(mock_page.locator("#memory-file-list > .memory-role-note")).to_have_css("color", _library_color(mock_page, "--nk-primary-ink"))
    expect(mock_page.locator("#review-toggle-checkbox")).to_be_disabled()
    expect(mock_page.locator("#strong-memory-toggle-checkbox")).to_be_disabled()
    settings_trigger = mock_page.locator("#memory-settings-trigger")
    expect(settings_trigger).to_be_enabled()
    settings_trigger.click()
    expect(mock_page.locator("#memory-settings-panel")).to_be_visible()
    # Recoverable storage states keep the management entry visible and enabled so
    # the user can resolve selection/recovery while ordinary initialization stays blocked.
    expect(mock_page.locator("#storage-location-manage-btn")).to_be_visible()
    expect(mock_page.locator("#storage-location-manage-btn")).to_be_enabled()

    assert "/api/storage/location/bootstrap" in requested_paths
    assert not any("/api/memory/recent_files" in path for path in requested_paths)
    assert not any("/api/memory/review_config" in path for path in requested_paths)
    assert not any("/api/memory/powerful_memory_config" in path for path in requested_paths)


@pytest.mark.frontend
def test_memory_browser_storage_combined_restart_reports_preflight_blocking(mock_page: Page, running_server: str, seed_memory_file):
    """The combined restart button should stop after preflight when the target is blocked."""
    requested_paths = []
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)

    def handle_preflight(route):
        requested_paths.append("/api/storage/location/preflight")
        route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "ok": True,
                "result": "restart_required",
                "restart_mode": "migrate_after_shutdown",
                "selected_root": "/tmp/stage2-target/N.E.K.O",
                "target_root": "/tmp/stage2-target/N.E.K.O",
                "estimated_required_bytes": 1024,
                "target_free_bytes": 4096,
                "permission_ok": False,
                "warning_codes": [],
                "target_has_existing_content": False,
                "requires_existing_target_confirmation": False,
                "existing_target_confirmation_message": "",
                "blocking_error_code": "target_not_writable",
                "blocking_error_message": "目标路径当前不可写。",
            },
        )

    def handle_forbidden_storage_mutation(route):
        requested_paths.append(route.request.url)
        route.fulfill(status=500, content_type="application/json", json={"error": "mutation should not be called"})

    mock_page.route("**/api/storage/location/preflight", handle_preflight)
    mock_page.route("**/api/storage/location/select", handle_forbidden_storage_mutation)
    mock_page.route("**/api/storage/location/restart", handle_forbidden_storage_mutation)

    mock_page.goto(f"{running_server}/memory_browser")
    _open_auxiliary_panel(mock_page, "settings")
    mock_page.wait_for_selector("#memory-file-list button.cat-btn", state="attached", timeout=10000)

    mock_page.locator("#storage-location-manage-btn").click()
    expect(mock_page.locator("#storage-location-modal")).to_be_visible()
    storage_pick = mock_page.locator("#storage-location-pick-btn")
    # Its words are the theme's ink for words in the accent colour, not the accent itself: that one is for
    # surfaces and is too pale to read on paper by day.
    day_ink = _library_color(mock_page, "--nk-primary-ink-base")
    assert day_ink != _library_color(mock_page, "--nk-primary")
    expect(storage_pick).to_have_css("color", day_ink)
    mock_page.evaluate("document.documentElement.setAttribute('data-theme', 'dark')")
    night_ink = _library_color(mock_page, "--nk-primary-ink-base")
    assert night_ink != day_ink
    expect(storage_pick).to_have_css("color", night_ink)
    mock_page.evaluate("document.documentElement.removeAttribute('data-theme')")
    mock_page.locator("#storage-target-root-input").fill("/tmp/stage2-target")
    expect(mock_page.locator("#storage-location-preflight-btn")).to_have_count(0)

    with mock_page.expect_response(lambda r: "/api/storage/location/preflight" in r.url and r.status == 200):
        mock_page.locator("#storage-location-restart-btn").click()

    expect(mock_page.locator("#storage-location-preflight-result")).to_contain_text("目标路径当前不可写", timeout=5000)
    expect(mock_page.locator("#storage-location-restart-btn")).to_be_enabled()
    assert requested_paths == ["/api/storage/location/preflight"]


@pytest.mark.frontend
def test_memory_browser_storage_picker_preflights_selected_directory(mock_page: Page, running_server: str, seed_memory_file):
    """Directory picker selection should flow into preflight without generic failure."""
    requests = []
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)

    mock_page.add_init_script(
        """
        window.nekoHost = {
            pickDirectory: async (options) => {
                window.__storagePickOptions = options;
                return { cancelled: false, selected_root: '/tmp/picked-storage' };
            }
        };
        """
    )

    def handle_preflight(route):
        requests.append(_request_json(route))
        route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "ok": True,
                "result": "restart_required",
                "restart_mode": "migrate_after_shutdown",
                "selected_root": "/tmp/picked-storage/N.E.K.O",
                "target_root": "/tmp/picked-storage/N.E.K.O",
                "estimated_required_bytes": 1024,
                "target_free_bytes": 4096,
                "permission_ok": False,
                "warning_codes": [],
                "target_has_existing_content": False,
                "requires_existing_target_confirmation": False,
                "existing_target_confirmation_message": "",
                "blocking_error_code": "target_not_writable",
                "blocking_error_message": "/tmp/picked-storage/N.E.K.O",
                "selection_source": "custom",
            },
        )

    mock_page.route("**/api/storage/location/preflight", handle_preflight)

    mock_page.goto(f"{running_server}/memory_browser")
    _open_auxiliary_panel(mock_page, "settings")
    mock_page.wait_for_selector("#memory-file-list button.cat-btn", state="attached", timeout=10000)
    mock_page.locator("#storage-location-manage-btn").click()
    mock_page.locator("#storage-location-pick-btn").click()

    expect(mock_page.locator("#storage-target-root-input")).to_have_value("/tmp/picked-storage/N.E.K.O", timeout=5000)
    pick_options = mock_page.evaluate("window.__storagePickOptions")
    start_path = pick_options["startPath"]
    app_root = str(seed_memory_file.parents[2])
    assert start_path, "startPath should not be empty"
    assert not start_path.endswith("N.E.K.O"), (
        f"picker should be opened at the parent of the current root, got {start_path!r}"
    )
    assert app_root.startswith(start_path), (
        f"startPath should be a parent of app_root; got start_path={start_path!r} app_root={app_root!r}"
    )

    with mock_page.expect_response(lambda r: "/api/storage/location/preflight" in r.url and r.status == 200):
        mock_page.locator("#storage-location-restart-btn").click()

    # a refusal is told in the page's own words for its code, not in the raw words of the answer
    expect(mock_page.locator("#storage-location-preflight-result")).to_contain_text("目标路径当前不可写", timeout=5000)
    expect(mock_page.locator("#storage-location-restart-btn")).to_be_enabled()
    assert requests == [{"selected_root": "/tmp/picked-storage/N.E.K.O", "selection_source": "custom"}]


@pytest.mark.frontend
def test_memory_browser_storage_picker_preserves_root_parent_directory(mock_page: Page, running_server: str, seed_memory_file):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)

    mock_page.add_init_script(
        """
        window.nekoHost = {
            pickDirectory: async () => {
                return { cancelled: false, selected_root: '/' };
            }
        };
        """
    )

    mock_page.goto(f"{running_server}/memory_browser")
    _open_auxiliary_panel(mock_page, "settings")
    mock_page.wait_for_selector("#memory-file-list button.cat-btn", state="attached", timeout=10000)
    mock_page.locator("#storage-location-manage-btn").click()
    mock_page.locator("#storage-location-pick-btn").click()

    expect(mock_page.locator("#storage-target-root-input")).to_have_value("/N.E.K.O", timeout=5000)


@pytest.mark.frontend
def test_memory_browser_open_current_root_uses_host_bridge(mock_page: Page, running_server: str, seed_memory_file):
    """Opening current storage root should call the desktop host bridge when present."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.add_init_script(
        """
        window.nekoHost = {
            openPath: async (payload) => {
                window.__openedStoragePath = payload.path;
                return { ok: true };
            }
        };
        """
    )

    mock_page.goto(f"{running_server}/memory_browser")
    _open_auxiliary_panel(mock_page, "settings")
    mock_page.wait_for_selector("#memory-file-list button.cat-btn", state="attached", timeout=10000)
    mock_page.locator("#storage-location-open-btn").click()

    opened_path = mock_page.wait_for_function("window.__openedStoragePath", timeout=5000).json_value()
    assert opened_path == str(seed_memory_file.parents[2])


@pytest.mark.frontend
def test_memory_browser_open_current_root_uses_backend_without_host_bridge(mock_page: Page, running_server: str, seed_memory_file):
    """Plain web usage should ask the backend to open the current storage root."""
    requested_paths = []
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)

    def handle_open_current(route):
        requested_paths.append("/api/storage/location/open-current")
        route.fulfill(
            status=200,
            content_type="application/json",
            json={"ok": True, "current_root": str(seed_memory_file.parents[2])},
        )

    mock_page.route("**/api/storage/location/open-current", handle_open_current)

    mock_page.goto(f"{running_server}/memory_browser")
    _open_auxiliary_panel(mock_page, "settings")
    mock_page.wait_for_selector("#memory-file-list button.cat-btn", state="attached", timeout=10000)

    with mock_page.expect_response(lambda r: "/api/storage/location/open-current" in r.url and r.status == 200):
        mock_page.locator("#storage-location-open-btn").click()

    assert requested_paths == ["/api/storage/location/open-current"]


@pytest.mark.frontend
def test_memory_browser_open_current_root_falls_back_when_host_bridge_fails(mock_page: Page, running_server: str, seed_memory_file):
    """Host bridge failures should not block the backend open-current fallback."""
    requested_paths = []
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.add_init_script(
        """
        window.nekoHost = {
            openPath: async () => ({ ok: false, error: 'native open failed' })
        };
        """
    )

    def handle_open_current(route):
        requested_paths.append("/api/storage/location/open-current")
        route.fulfill(
            status=200,
            content_type="application/json",
            json={"ok": True, "current_root": str(seed_memory_file.parents[2])},
        )

    mock_page.route("**/api/storage/location/open-current", handle_open_current)

    mock_page.goto(f"{running_server}/memory_browser")
    _open_auxiliary_panel(mock_page, "settings")
    mock_page.wait_for_selector("#memory-file-list button.cat-btn", state="attached", timeout=10000)

    with mock_page.expect_response(lambda r: "/api/storage/location/open-current" in r.url and r.status == 200):
        mock_page.locator("#storage-location-open-btn").click()

    assert requested_paths == ["/api/storage/location/open-current"]


@pytest.mark.frontend
def test_memory_browser_storage_restart_requires_preflight_and_confirms_existing_target(mock_page: Page, running_server: str, seed_memory_file):
    """Stage 3 calls restart after preflight and carries existing-target confirmation."""
    requests = []
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.add_init_script(
        """
        window.__storageRestartMessages = [];
        window.__storageRestartClosed = false;
        Object.defineProperty(window, 'opener', {
            configurable: true,
            value: {
                closed: false,
                postMessage(message, origin) {
                    window.__storageRestartMessages.push({ message, origin });
                }
            }
        });
        window.close = function () {
            window.__storageRestartClosed = true;
        };
        """
    )

    def handle_preflight(route):
        requests.append(("preflight", _request_json(route)))
        route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "ok": True,
                "result": "restart_required",
                "restart_mode": "migrate_after_shutdown",
                "selected_root": "/tmp/stage3-target/N.E.K.O",
                "target_root": "/tmp/stage3-target/N.E.K.O",
                "estimated_required_bytes": 1024,
                "target_free_bytes": 4096,
                "permission_ok": True,
                "warning_codes": [],
                "target_has_existing_content": True,
                "requires_existing_target_confirmation": True,
                "existing_target_confirmation_message": "目标路径已经包含现有数据。",
                "blocking_error_code": "",
                "blocking_error_message": "",
                "selection_source": "custom",
            },
        )

    def handle_restart(route):
        requests.append(("restart", _request_json(route)))
        route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "ok": True,
                "result": "restart_initiated",
                "restart_mode": "migrate_after_shutdown",
                "selected_root": "/tmp/stage3-target/N.E.K.O",
                "target_root": "/tmp/stage3-target/N.E.K.O",
            },
        )

    mock_page.route("**/api/storage/location/preflight", handle_preflight)
    mock_page.route("**/api/storage/location/restart", handle_restart)
    mock_page.goto(f"{running_server}/memory_browser")
    _open_auxiliary_panel(mock_page, "settings")
    mock_page.wait_for_selector("#memory-file-list button.cat-btn", state="attached", timeout=10000)
    mock_page.locator("#storage-location-manage-btn").click()
    mock_page.locator("#storage-target-root-input").fill("/tmp/stage3-target")

    restart = mock_page.locator("#storage-location-restart-btn")
    question = mock_page.locator(".modal-overlay .modal-dialog")
    restart.click()
    # There is data there already: the shared dialog asks, above the first one, and the keys are its own.
    expect(question.locator(".modal-body")).to_have_text("目标路径已经包含现有数据。")
    expect(question.locator(".modal-btn-primary")).to_have_text("确认并重启")
    expect(question.locator(".modal-btn-primary")).to_be_focused()
    mock_page.keyboard.press("Tab")
    assert question.evaluate("node => node.contains(document.activeElement)")
    mock_page.keyboard.press("Escape")
    expect(question).to_have_count(0)
    # "No" leaves everything where it was, and the focus on the button that asked
    expect(mock_page.locator("#storage-location-modal")).to_be_visible()
    expect(restart).to_be_enabled()
    expect(restart).to_be_focused()
    assert [name for name, _body in requests] == ["preflight"]
    requests.clear()

    restart.click()
    with mock_page.expect_response(lambda r: "/api/storage/location/restart" in r.url and r.status == 200):
        question.locator(".modal-btn-primary").click()

    expect(mock_page.locator("#storage-location-preflight-result")).to_contain_text("重启", timeout=5000)
    expect(mock_page.locator("#storage-location-pick-btn")).to_be_disabled()
    expect(mock_page.locator("#storage-target-root-input")).to_be_disabled()
    # nothing is left to press: the whole row of buttons is put away
    expect(mock_page.locator("#storage-location-restart-btn")).to_be_hidden()
    expect(mock_page.locator("#storage-location-cancel-btn")).to_be_hidden()
    mock_page.wait_for_function("window.__storageRestartMessages.length === 1", timeout=5000)
    assert mock_page.evaluate("window.location.pathname") == "/memory_browser"
    restart_message = mock_page.evaluate("window.__storageRestartMessages[0]")
    assert restart_message["origin"] == running_server
    assert restart_message["message"]["type"] == "storage_location_restart_initiated"
    assert restart_message["message"]["sender_id"]
    assert restart_message["message"]["payload"] == {
        "ok": True,
        "result": "restart_initiated",
        "restart_mode": "migrate_after_shutdown",
        "selected_root": "/tmp/stage3-target/N.E.K.O",
        "target_root": "/tmp/stage3-target/N.E.K.O",
    }
    assert requests[0][0] == "preflight"
    assert requests[0][1] == {
        "selected_root": "/tmp/stage3-target/N.E.K.O",
        "selection_source": "custom",
    }
    assert requests[1] == (
        "restart",
        {
            "selected_root": "/tmp/stage3-target/N.E.K.O",
            "selection_source": "custom",
            "confirm_existing_target_content": True,
        },
    )
    mock_page.wait_for_function("window.__storageRestartClosed === true", timeout=5000)


@pytest.mark.frontend
def test_memory_browser_desktop_storage_restart_uses_host_close_window(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    """Desktop host windows should close via the host bridge after restart is accepted."""
    storage_status_requests = {"count": 0}
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.add_init_script(
        """
        window.__hostCloseWindowCalls = 0;
        window.nekoHost = {
            closeWindow: async () => {
                window.__hostCloseWindowCalls += 1;
                return { ok: true };
            }
        };
        """
    )

    mock_page.route(
        "**/api/storage/location/preflight",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "ok": True,
                "result": "restart_required",
                "restart_mode": "migrate_after_shutdown",
                "selected_root": "/tmp/desktop-target/N.E.K.O",
                "target_root": "/tmp/desktop-target/N.E.K.O",
                "estimated_required_bytes": 1024,
                "target_free_bytes": 4096,
                "permission_ok": True,
                "warning_codes": [],
                "target_has_existing_content": False,
                "requires_existing_target_confirmation": False,
                "existing_target_confirmation_message": "",
                "blocking_error_code": "",
                "blocking_error_message": "",
                "selection_source": "custom",
            },
        ),
    )
    mock_page.route(
        "**/api/storage/location/restart",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "ok": True,
                "result": "restart_initiated",
                "restart_mode": "migrate_after_shutdown",
                "selected_root": "/tmp/desktop-target/N.E.K.O",
                "target_root": "/tmp/desktop-target/N.E.K.O",
            },
        ),
    )

    def handle_storage_status(route):
        storage_status_requests["count"] += 1
        route.fulfill(status=500, content_type="application/json", json={"ok": False})

    mock_page.route("**/api/storage/location/status", handle_storage_status)

    mock_page.goto(f"{running_server}/memory_browser")
    _open_auxiliary_panel(mock_page, "settings")
    mock_page.wait_for_selector("#memory-file-list button.cat-btn", state="attached", timeout=10000)
    mock_page.locator("#storage-location-manage-btn").click()
    mock_page.locator("#storage-target-root-input").fill("/tmp/desktop-target")

    with mock_page.expect_response(lambda r: "/api/storage/location/preflight" in r.url and r.status == 200):
        with mock_page.expect_response(lambda r: "/api/storage/location/restart" in r.url and r.status == 200):
            mock_page.locator("#storage-location-restart-btn").click()

    mock_page.wait_for_function("window.__hostCloseWindowCalls === 1", timeout=5000)
    expect(mock_page.locator("#storage-location-overlay")).to_have_count(0)
    assert storage_status_requests["count"] == 0


@pytest.mark.frontend
def test_memory_browser_storage_restart_standalone_reuses_storage_maintenance_overlay(mock_page: Page, running_server: str, seed_memory_file):
    """Standalone memory page should show the shared storage maintenance overlay after restart."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)

    def handle_preflight(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "ok": True,
                "result": "restart_required",
                "restart_mode": "migrate_after_shutdown",
                "selected_root": "/tmp/standalone-target/N.E.K.O",
                "target_root": "/tmp/standalone-target/N.E.K.O",
                "estimated_required_bytes": 1024,
                "target_free_bytes": 4096,
                "permission_ok": True,
                "warning_codes": [],
                "target_has_existing_content": False,
                "requires_existing_target_confirmation": False,
                "existing_target_confirmation_message": "",
                "blocking_error_code": "",
                "blocking_error_message": "",
                "selection_source": "custom",
            },
        )

    def handle_restart(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "ok": True,
                "result": "restart_initiated",
                "restart_mode": "migrate_after_shutdown",
                "selected_root": "/tmp/standalone-target/N.E.K.O",
                "target_root": "/tmp/standalone-target/N.E.K.O",
                "migration": {
                    "status": "pending",
                    "target_root": "/tmp/standalone-target/N.E.K.O",
                },
            },
        )

    def handle_storage_status(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "ok": True,
                "ready": False,
                "status": "maintenance",
                "lifecycle_state": "maintenance",
                "migration_stage": "pending",
                "maintenance_message": "正在关闭，数据会在关闭后迁移并自动重启。",
                "poll_interval_ms": 500,
                "effective_root": str(seed_memory_file.parents[2]),
                "blocking_reason": "migration_pending",
                "migration": {
                    "status": "pending",
                    "target_root": "/tmp/standalone-target/N.E.K.O",
                },
            },
        )

    mock_page.route("**/api/storage/location/preflight", handle_preflight)
    mock_page.route("**/api/storage/location/restart", handle_restart)
    mock_page.route("**/api/storage/location/status", handle_storage_status)

    mock_page.goto(f"{running_server}/memory_browser")
    _open_auxiliary_panel(mock_page, "settings")
    mock_page.wait_for_selector("#memory-file-list button.cat-btn", state="attached", timeout=10000)
    mock_page.locator("#storage-location-manage-btn").click()
    mock_page.locator("#storage-target-root-input").fill("/tmp/standalone-target")

    with mock_page.expect_response(lambda r: "/api/storage/location/preflight" in r.url and r.status == 200):
        with mock_page.expect_response(lambda r: "/api/storage/location/restart" in r.url and r.status == 200):
            mock_page.locator("#storage-location-restart-btn").click()

    expect(mock_page.get_by_role("heading", name="正在优化存储布局...")).to_be_visible(timeout=10_000)
    overlay = mock_page.locator("#storage-location-overlay")
    expect(overlay).to_be_visible(timeout=10_000)
    expect(mock_page.locator("#storage-location-modal")).to_be_hidden()
    maintenance_close = overlay.locator(".storage-location-close")
    expect(maintenance_close).to_be_focused()
    mock_page.keyboard.press("Tab")
    expect(maintenance_close).to_be_focused()
    mock_page.keyboard.press("Shift+Tab")
    expect(maintenance_close).to_be_focused()
    expect(mock_page.locator('[role="progressbar"]')).to_be_visible(timeout=10_000)
    assert mock_page.evaluate("typeof window.__nekoStorageLocationStartupBarrier") == "undefined"
    assert mock_page.evaluate("window.location.pathname") == "/memory_browser"


@pytest.mark.frontend
def test_memory_browser_web_popup_restart_drives_opener_maintenance_overlay(mock_page: Page, running_server: str, seed_memory_file):
    """A real web popup opened from the home page must hand off restart maintenance to its opener."""
    context = mock_page.context
    _install_ready_memory_browser_routes(context, seed_memory_file)

    target_root = "/tmp/web-popup-target/N.E.K.O"

    context.route(
        "**/api/system/status",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "ok": True,
                "status": "ready",
                "ready": True,
                "storage": {
                    "selection_required": False,
                    "migration_pending": False,
                    "recovery_required": False,
                    "blocking_reason": "",
                    "last_error_summary": "",
                    "stage": "web_popup_restart",
                },
            },
        ),
    )
    context.route(
        "**/api/storage/location/status",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "ok": True,
                "ready": False,
                "status": "maintenance",
                "lifecycle_state": "maintenance",
                "migration_stage": "pending",
                "maintenance_message": "正在关闭，数据会在关闭后迁移并自动重启。",
                "poll_interval_ms": 500,
                "effective_root": str(seed_memory_file.parents[2]),
                "blocking_reason": "migration_pending",
                "storage": {
                    "selection_required": False,
                    "migration_pending": True,
                    "recovery_required": False,
                    "blocking_reason": "migration_pending",
                    "stage": "web_popup_restart",
                },
                "migration": {
                    "status": "pending",
                    "target_root": target_root,
                },
            },
        ),
    )
    context.route(
        "**/api/storage/location/preflight",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "ok": True,
                "result": "restart_required",
                "restart_mode": "migrate_after_shutdown",
                "selected_root": target_root,
                "target_root": target_root,
                "estimated_required_bytes": 1024,
                "target_free_bytes": 4096,
                "permission_ok": True,
                "warning_codes": [],
                "target_has_existing_content": False,
                "requires_existing_target_confirmation": False,
                "existing_target_confirmation_message": "",
                "blocking_error_code": "",
                "blocking_error_message": "",
                "selection_source": "custom",
            },
        ),
    )
    context.route(
        "**/api/storage/location/restart",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "ok": True,
                "result": "restart_initiated",
                "restart_mode": "migrate_after_shutdown",
                "selected_root": target_root,
                "target_root": target_root,
                "migration": {
                    "status": "pending",
                    "target_root": target_root,
                },
            },
        ),
    )

    home_page = mock_page
    home_page.goto(f"{running_server}/", wait_until="domcontentloaded")
    expect(home_page.locator("#storage-location-overlay")).to_be_hidden(timeout=10_000)

    with home_page.expect_popup() as popup_info:
        home_page.evaluate("() => window.open('/memory_browser', 'neko_memory')")
    memory_page = popup_info.value
    memory_page.on("console", lambda msg: print(f"Memory Popup Console: {msg.text}"))
    memory_page.wait_for_selector("#memory-file-list button.cat-btn", state="attached", timeout=10000)
    assert memory_page.evaluate("window.opener !== null")

    _open_auxiliary_panel(memory_page, "settings")
    memory_page.locator("#storage-location-manage-btn").click()
    memory_page.locator("#storage-target-root-input").fill("/tmp/web-popup-target")
    with memory_page.expect_response(lambda r: "/api/storage/location/preflight" in r.url and r.status == 200):
        with memory_page.expect_response(lambda r: "/api/storage/location/restart" in r.url and r.status == 200):
            memory_page.locator("#storage-location-restart-btn").click()

    expect(home_page.get_by_role("heading", name="正在优化存储布局...")).to_be_visible(timeout=10_000)
    expect(home_page.locator("#storage-location-overlay")).to_be_visible(timeout=10_000)
    expect(home_page.locator('[role="progressbar"]')).to_be_visible(timeout=10_000)
    assert home_page.locator("body").evaluate(
        "node => node.classList.contains('storage-location-modal-open')"
    )


def test_insight_identities_are_requested_only_after_storage_settles(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    """The identity list must answer for the SETTLED root, not the boot root.

    ``initRepetitionInsights`` runs before ``await initStorageLocationPanel()``,
    and the identity request latches on SUCCESS -- it clears only on failure.
    So a request issued against the pre-settle root would stick for the life of
    the page, hiding every character in the settled root that has no
    ``recent.json`` to fall back on.
    """
    timeline: list[str] = []

    def handle_bootstrap(route):
        timeline.append("bootstrap:start")
        route.fulfill(
            status=200,
            content_type="application/json",
            json={"limited": False, "selected_root": "primary"},
        )
        timeline.append("bootstrap:done")

    def handle_identities(route):
        timeline.append("identities")
        route.fulfill(
            status=200,
            content_type="application/json",
            json={"characters": ["测试猫娘"]},
        )

    mock_page.route("**/api/storage/location/bootstrap", handle_bootstrap)
    mock_page.route("**/api/memory/insight_characters", handle_identities)
    mock_page.goto(f"{running_server}/memory_browser")
    mock_page.wait_for_function(
        "() => document.getElementById('memory-insights-analyze') !== null"
    )
    # The panel is collapsed by default, so wait on the recorded traffic
    # rather than on a visible node.
    deadline = time.monotonic() + 10.0
    while "identities" not in timeline and time.monotonic() < deadline:
        mock_page.wait_for_timeout(100)

    assert "identities" in timeline, (
        f"the identity list was never requested at all: {timeline}"
    )
    assert timeline.index("bootstrap:done") < timeline.index("identities"), (
        f"the identity request preceded the settled root: {timeline}"
    )


def test_the_insight_identity_list_does_not_latch_for_the_life_of_the_page(
    mock_page: Page, running_server: str
):
    """A successful load used to latch, permanently.

    Nothing cleared the flag, so a character created, renamed, restored or
    deleted while this window stayed open never reached the selector until
    the whole page was reloaded -- and in the Electron multi-window flow the
    window that edits characters is not the window showing this panel.

    A bounded TTL, not a poll: the refetch happens when something syncs the
    panel, which is the same action that would reveal a stale list. So the
    test opens the panel again after time has passed, rather than waiting
    for a timer that does not exist.
    """
    requests = []

    def handle_identities(route):
        requests.append(len(requests) + 1)
        route.fulfill(
            status=200,
            content_type="application/json",
            json={"characters": ["测试猫娘"] if len(requests) < 2 else ["新角色"]},
        )

    mock_page.clock.install()
    mock_page.route("**/api/memory/insight_characters", handle_identities)
    mock_page.goto(f"{running_server}/memory_browser")
    mock_page.wait_for_function(
        "() => document.getElementById('memory-insights-trigger') !== null"
    )

    deadline = time.monotonic() + 10.0
    while not requests and time.monotonic() < deadline:
        mock_page.wait_for_timeout(100)
    assert requests, "the identity list was never requested at all"

    # Opening the panel again straight away must NOT re-ask: the in-flight
    # collapse and the TTL are still doing their job.
    # force=True throughout: the panel is modal, so once it is open the
    # trigger sits under its own overlay and an ordinary click waits for
    # visibility that will never come. The handler is on the button.
    mock_page.click("#memory-insights-trigger", force=True)
    mock_page.wait_for_timeout(200)
    assert len(requests) == 1, (
        f"the panel re-asked inside the TTL: {len(requests)} requests"
    )

    # Past the TTL it must ask again, or an identity created in another
    # window never appears here.
    mock_page.clock.fast_forward("00:01:00")
    mock_page.click("#memory-insights-trigger", force=True)
    mock_page.click("#memory-insights-trigger", force=True)
    deadline = time.monotonic() + 10.0
    while len(requests) < 2 and time.monotonic() < deadline:
        mock_page.wait_for_timeout(100)

    assert len(requests) >= 2, (
        "the identity list was latched for the life of the page: "
        f"{len(requests)} request(s) after the TTL elapsed"
    )


@pytest.mark.frontend
def test_memory_browser_keeps_theater_capsule_read_only_on_save(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    """Theater capsules render read-only, survive clear, and post their source index."""
    seed = json.loads(seed_memory_file.read_text(encoding="utf-8"))
    seed.insert(2, {
        "type": "system",
        "data": {
            "content": "共同守住了雨夜里的住处。",
            "metadata": {
                "source": "theater_numeric_v2",
                "memory_tier": "episode_summary",
                "story_id": "story_rain",
                "session_id": "session_rain_1",
                "story_title": "雨夜借宿",
            },
        },
    })
    atomic_write_json(seed_memory_file, seed, ensure_ascii=False, indent=2)
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    save_requests: list[dict] = []
    mock_page.on(
        "request",
        lambda request: save_requests.append(json.loads(request.post_data or "{}"))
        if "/api/memory/recent_file/save" in request.url
        else None,
    )
    mock_page.goto(f"{running_server}/memory_browser?tab=recent")

    theater_row = mock_page.locator('#memory-chat-edit .chat-item[data-role="theater"]')
    expect(theater_row).to_have_count(1, timeout=10000)
    expect(theater_row).to_contain_text("共同守住了雨夜里的住处。")
    expect(theater_row).to_contain_text("《雨夜借宿》")
    expect(theater_row).to_contain_text("只能看")
    theater_row.locator(".chat-bubble").dblclick()
    expect(theater_row.locator("textarea")).to_have_count(0)
    expect(theater_row.locator("button")).to_have_count(0)

    mock_page.locator("#clear-memory-btn").click()
    expect(mock_page.locator("#memory-chat-edit .chat-item")).to_have_count(1, timeout=3000)
    expect(theater_row).to_have_count(1)
    # no line left to clear: the button goes out, and the focus it had goes to the chat
    expect(mock_page.locator("#clear-memory-btn")).to_be_disabled()
    expect(mock_page.locator("#memory-chat-edit")).to_be_focused()
    mock_page.locator("#save-memory-btn").click()

    deadline = time.monotonic() + 10.0
    while not save_requests and time.monotonic() < deadline:
        mock_page.wait_for_timeout(100)
    assert save_requests
    chat = save_requests[0]["chat"]
    assert save_requests[0]["clear_dialogue"] is True
    assert [(item["role"], item["source_index"], item["theater"]) for item in chat] == [
        ("system", 0, False),
        ("system", 2, True),
    ]
    assert chat[1]["text"] == "共同守住了雨夜里的住处。"
    assert all(set(item) == {"role", "text", "source_index", "theater"} for item in chat)
    # only the play is left: nothing to clear, but the file can still be read again
    expect(mock_page.locator("#clear-memory-btn")).to_be_hidden()
    with mock_page.expect_response("**/api/memory/recent_file?**"):
        mock_page.locator("#memory-recent-refresh").click()


@pytest.mark.frontend
@pytest.mark.parametrize("operation", ["single", "clear", "discard"])
def test_memory_browser_edits_local_memory_without_chat_sync(
    mock_page, running_server, seed_memory_file, operation,
):
    """Ignore sync history and keep delete, clear and discard on local memory."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file,
        recent_files=["recent_测试猫娘.json", "recent_备用猫娘.json"])
    uid, first, second, local = (char * 32 for char in "abcd")
    posts = []
    loads = []
    sync_requests = []
    mock_page.on("request", lambda request: sync_requests.append(request.url)
        if "/api/chat-sync/" in request.url else None)

    def load(route):
        loads.append(route.request.url)
        route.fulfill(json={"content": seed_memory_file.read_text(encoding="utf-8"),
            "fingerprint": "fp", "identity_token": "token", "chat_sync": {
                "characterSyncId": uid, "binding": None,
                "originals": [{"messageId": mid, "role": "user", "text": "same exact text"}
                              for mid in (first, second)],
                "localReplies": [{"messageId": local, "role": "assistant", "text": "local tool reply"}]}})

    def save(route):
        posts.append(_request_json(route))
        route.fulfill(json={"success": True, "need_refresh": False,
                           "fingerprint": "next", "identity_token": "token"})

    mock_page.route("**/api/memory/recent_file?**", load)
    mock_page.route("**/api/memory/recent_file/save", save)
    confirms = []
    mock_page.on("dialog", lambda dialog: (confirms.append(dialog.message), dialog.accept()))
    mock_page.goto(f"{running_server}/memory_browser?tab=recent")
    rows = mock_page.locator('#memory-chat-edit .chat-item')
    expect(rows).to_have_count(2)
    expect(mock_page.locator('[data-chat-sync-kind]')).to_have_count(0)
    expect(mock_page.locator('.memory-chat-section-label')).to_have_count(0)
    expect(mock_page.locator('#memory-chat-edit')).not_to_contain_text('same exact text')
    expect(mock_page.locator('#memory-chat-edit')).not_to_contain_text('local tool reply')
    if operation == "clear":
        mock_page.locator('#clear-memory-btn').click()
        expect(rows).to_have_count(0)
    else:
        _line_action(mock_page, mock_page.locator('.chat-item[data-role="human"]'), 'delete-btn').click()
        expect(rows).to_have_count(1)
    assert posts == []
    expect(mock_page.locator('#memory-unsaved-status')).to_be_visible()
    if operation == "discard":
        _open_role_list(mock_page)
        mock_page.locator('.cat-btn', has_text='备用猫娘').click()
        mock_page.locator('#memory-unsaved-switch-discard').click()
        expect(rows).to_have_count(2)
        expect(mock_page.locator('#memory-unsaved-status')).to_be_hidden()
        assert posts == []
    else:
        mock_page.locator('#save-memory-btn').click()
        expect(mock_page.locator('#memory-unsaved-status')).to_be_hidden()
        assert 'chat_sync' not in posts[0]
        assert 'chat_history_only' not in posts[0]
        if operation == "clear":
            assert posts[0]["clear_dialogue"] is True
        else:
            assert "clear_dialogue" not in posts[0]
        assert len(posts[0]['chat']) == (1 if operation == "clear" else 2)
        assert posts[0]['chat'][0]['role'] == 'system'
        assert all('chat_sync_kind' not in item and 'messageId' not in item for item in posts[0]['chat'])
    assert confirms == []
    assert loads and all('include_chat_sync' not in url for url in loads)
    assert sync_requests == []


@pytest.mark.frontend
@pytest.mark.parametrize("blocked_endpoint", ["/api/memory/recent_files", "/api/characters/current_catgirl"])
def test_memory_browser_toggle_reads_do_not_wait_for_memory_list(
    mock_page: Page, running_server: str, seed_memory_file, blocked_endpoint
):
    """Healthy settings load even if an unrelated initialization request hangs."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.add_init_script("""(() => {
        const target = TARGET;
        const nativeFetch = window.fetch.bind(window);
        let release;
        const gate = new Promise(resolve => { release = resolve; });
        window.__releaseUnrelatedMemoryRead = release;
        window.fetch = async (input, options) => {
            if (new URL(input, location.href).pathname === target) {
                window.__unrelatedMemoryReadHeld = true;
                await gate;
            }
            return nativeFetch(input, options);
        };
    })();""".replace("TARGET", json.dumps(blocked_endpoint)))
    mock_page.goto(f"{running_server}/memory_browser")
    mock_page.wait_for_function("window.__unrelatedMemoryReadHeld === true")
    _open_auxiliary_panel(mock_page, "settings")
    for _, checkbox_id, _ in MEMORY_TOGGLE_CONFIGS:
        expect(mock_page.locator(f"#{checkbox_id}")).to_be_enabled()
    mock_page.evaluate("window.__releaseUnrelatedMemoryRead()")


@pytest.mark.frontend
@pytest.mark.parametrize("endpoint,checkbox_id,text_id", MEMORY_TOGGLE_CONFIGS, ids=["review", "powerful"])
@pytest.mark.parametrize("focus_destination", ["stay", "other", "closed"])
def test_memory_browser_toggle_save_restores_only_owned_focus(
    mock_page: Page, running_server: str, seed_memory_file, endpoint, checkbox_id, text_id, focus_destination
):
    """A save restores keyboard position without stealing a user's new focus."""
    state = _install_delayed_memory_toggle_routes(mock_page, seed_memory_file, endpoint)
    mock_page.goto(f"{running_server}/memory_browser")
    mock_page.wait_for_function("window.__memoryConfigReadCaptured === true")
    _release_memory_config_read(mock_page)
    _open_auxiliary_panel(mock_page, "settings")
    checkbox = mock_page.locator(f"#{checkbox_id}")
    checkbox.focus()
    with mock_page.expect_request(lambda request: endpoint in request.url and request.method == "POST"):
        mock_page.keyboard.press("Space")
    expect(checkbox).to_be_disabled()
    if focus_destination == "other":
        destination = mock_page.locator("#storage-location-open-btn")
        destination.focus()
    elif focus_destination == "closed":
        mock_page.locator("#memory-settings-panel [data-memory-panel-close]").click()
        destination = mock_page.locator("#memory-settings-trigger")
    else:
        destination = checkbox
    state["post_route"].fulfill(status=200, json={"success": True, "enabled": True})
    expect(checkbox).to_be_enabled()
    expect(destination).to_be_focused()


@pytest.mark.frontend
@pytest.mark.parametrize("endpoint,checkbox_id,text_id", MEMORY_TOGGLE_CONFIGS, ids=["review", "powerful"])
def test_memory_browser_toggle_retry_restores_keyboard_focus(
    mock_page: Page, running_server: str, seed_memory_file, endpoint, checkbox_id, text_id
):
    """A failed retry keeps focus on retry; a successful retry returns to the checkbox."""
    state = _install_delayed_memory_toggle_routes(mock_page, seed_memory_file, endpoint)
    state["fail_read"] = True
    mock_page.goto(f"{running_server}/memory_browser")
    _open_auxiliary_panel(mock_page, "settings")
    retry = mock_page.locator(f"#{checkbox_id.removesuffix('-checkbox')}-retry")
    expect(retry).to_be_visible()
    retry.focus()
    with mock_page.expect_response(lambda response: endpoint in response.url and response.status == 503):
        mock_page.keyboard.press("Enter")
    expect(retry).to_be_visible()
    expect(retry).to_be_focused()
    state["fail_read"] = False
    mock_page.keyboard.press("Enter")
    mock_page.wait_for_function("window.__memoryConfigReadCaptured === true")
    _release_memory_config_read(mock_page)
    checkbox = mock_page.locator(f"#{checkbox_id}")
    expect(checkbox).to_be_enabled()
    expect(checkbox).to_be_focused()


def _hold_memory_toggle_request(page: Page, endpoint: str, method: str, stage: str):
    """Hold headers or JSON until the real request signal is aborted, using the browser clock."""
    page.clock.install()
    page.add_init_script("""(() => {
        const target = TARGET;
        const method = METHOD;
        const stage = STAGE;
        const nativeFetch = window.fetch.bind(window);
        window.__holdMemoryToggleRequest = true;
        window.__memoryTogglePostCount = 0;
        window.fetch = async (input, options = {}) => {
            const matches = new URL(input, location.href).pathname === target;
            const requestMethod = options.method || 'GET';
            if (matches && requestMethod === 'POST') window.__memoryTogglePostCount++;
            const response = await nativeFetch(input, options);
            const holdRecovery = requestMethod === 'GET' && window.__holdMemoryToggleRecoveryRead;
            if (!matches || (!holdRecovery && (requestMethod !== method || !window.__holdMemoryToggleRequest))) return response;
            const stalled = new Promise((resolve, reject) => {
                const abort = () => reject(new DOMException('Request timed out', 'AbortError'));
                if (options.signal.aborted) abort();
                else options.signal.addEventListener('abort', abort, { once: true });
            });
            window.__memoryToggleRequestHeld = true;
            window.__memoryToggleRequestHeldCount = (window.__memoryToggleRequestHeldCount || 0) + 1;
            if (stage === 'headers') return stalled;
            response.json = () => stalled;
            return response;
        };
    })();""".replace("TARGET", json.dumps(endpoint)).replace("METHOD", json.dumps(method)).replace("STAGE", json.dumps(stage)))


@pytest.mark.frontend
@pytest.mark.parametrize("endpoint,checkbox_id,text_id", MEMORY_TOGGLE_CONFIGS, ids=["review", "powerful"])
@pytest.mark.parametrize("stage", ["headers", "body"])
@pytest.mark.parametrize("status", [200, 503])
def test_memory_browser_toggle_read_timeout_can_retry(
    mock_page: Page, running_server: str, seed_memory_file, endpoint, checkbox_id, text_id, stage, status
):
    """Successful and failed response bodies must both obey the request deadline."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    reads = []

    def handle_config(route):
        reads.append(True)
        if status == 503 and len(reads) == 1:
            route.fulfill(status=503, json={"error": "read failed"})
        else:
            route.fulfill(status=200, json={"enabled": True})

    mock_page.route(f"**{endpoint}", handle_config)
    _hold_memory_toggle_request(mock_page, endpoint, "GET", stage)
    mock_page.goto(f"{running_server}/memory_browser")
    mock_page.wait_for_function("window.__memoryToggleRequestHeld === true")
    _open_auxiliary_panel(mock_page, "settings")
    checkbox = mock_page.locator(f"#{checkbox_id}")
    expect(checkbox).to_be_disabled()
    other_id = next(item[1] for item in MEMORY_TOGGLE_CONFIGS if item[1] != checkbox_id)
    expect(mock_page.locator(f"#{other_id}")).to_be_enabled()
    mock_page.clock.fast_forward(30001)
    retry = mock_page.locator(f"#{checkbox_id.removesuffix('-checkbox')}-retry")
    expect(retry).to_be_visible()
    expect(mock_page.locator(f"#{text_id}")).to_have_attribute("data-i18n", "common.loadFailed")
    mock_page.evaluate("window.__holdMemoryToggleRequest = false")
    retry.click()
    expect(checkbox).to_be_enabled()


@pytest.mark.frontend
@pytest.mark.parametrize("endpoint,checkbox_id,text_id", MEMORY_TOGGLE_CONFIGS, ids=["review", "powerful"])
@pytest.mark.parametrize("stage", ["headers", "body"])
@pytest.mark.parametrize("written", [False, True], ids=["not-written", "written"])
def test_memory_browser_toggle_save_timeout_reads_back_without_reposting(
    mock_page: Page, running_server: str, seed_memory_file, endpoint, checkbox_id, text_id, stage, written
):
    """An ambiguous POST timeout reads the actual value without sending another write."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    _hold_memory_toggle_request(mock_page, endpoint, "POST", stage)
    state = {"enabled": False, "reads": 0}

    def config(route):
        if route.request.method == "POST":
            state["enabled"] = written
            route.fulfill(json={"success": True, "enabled": True})
        else:
            state["reads"] += 1
            route.fulfill(json={"enabled": state["enabled"]})

    mock_page.route(f"**{endpoint}", config)
    mock_page.goto(f"{running_server}/memory_browser")
    _open_auxiliary_panel(mock_page, "settings")
    checkbox = mock_page.locator(f"#{checkbox_id}")
    expect(checkbox).to_be_enabled()
    checkbox.focus()
    mock_page.keyboard.press("Space")
    mock_page.wait_for_function("window.__memoryToggleRequestHeld === true")
    expect(checkbox).to_be_disabled()
    mock_page.clock.fast_forward(30001)
    expect(checkbox).to_be_enabled()
    expect(checkbox).to_be_checked(checked=written)
    expect(checkbox).to_be_focused()
    assert state["reads"] == 2
    assert mock_page.evaluate("window.__memoryTogglePostCount") == 1
    status = mock_page.locator(f"#{checkbox_id.removesuffix('-checkbox')}-status")
    if written:
        expect(status).to_be_hidden()
    else:
        expect(status).to_have_attribute("data-i18n", "memory.saveFailedGeneral")


@pytest.mark.frontend
@pytest.mark.parametrize("endpoint,checkbox_id,text_id", MEMORY_TOGGLE_CONFIGS, ids=["review", "powerful"])
def test_memory_browser_toggle_save_and_recovery_timeout_can_retry(
    mock_page: Page, running_server: str, seed_memory_file, endpoint, checkbox_id, text_id
):
    """An unavailable recovery read also times out and gives keyboard users a retry."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    _hold_memory_toggle_request(mock_page, endpoint, "POST", "body")
    mock_page.goto(f"{running_server}/memory_browser")
    _open_auxiliary_panel(mock_page, "settings")
    checkbox = mock_page.locator(f"#{checkbox_id}")
    expect(checkbox).to_be_enabled()
    checkbox.focus()
    mock_page.keyboard.press("Space")
    mock_page.wait_for_function("window.__memoryToggleRequestHeldCount === 1")
    mock_page.evaluate("window.__holdMemoryToggleRecoveryRead = true")
    mock_page.clock.fast_forward(30001)
    mock_page.wait_for_function("window.__memoryToggleRequestHeldCount === 2")
    mock_page.clock.fast_forward(30001)
    retry = mock_page.locator(f"#{checkbox_id.removesuffix('-checkbox')}-retry")
    expect(retry).to_be_visible()
    expect(retry).to_be_focused()
    expect(checkbox).to_be_disabled()
    mock_page.evaluate("window.__holdMemoryToggleRequest = false; window.__holdMemoryToggleRecoveryRead = false")
    mock_page.keyboard.press("Enter")
    expect(checkbox).to_be_enabled()
    expect(checkbox).to_be_focused()
    assert mock_page.evaluate("window.__memoryTogglePostCount") == 1


@pytest.mark.frontend
@pytest.mark.parametrize("endpoint,checkbox_id,text_id", MEMORY_TOGGLE_CONFIGS, ids=["review", "powerful"])
@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("save_succeeds", [False, True])
def test_memory_browser_toggle_legacy_value_explicit_repair(
    mock_page: Page, running_server: str, seed_memory_file, endpoint, checkbox_id, text_id, enabled, save_succeeds
):
    """Repair requires a deliberate value and recovers focus or remains safely retryable."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    state = {"enabled": None, "posts": []}

    def handle_config(route):
        if route.request.method == "POST":
            state["posts"].append(_request_json(route))
            if save_succeeds:
                state["enabled"] = state["posts"][-1]["enabled"]
                route.fulfill(status=200, json={"success": True, "enabled": state["enabled"]})
            else:
                route.fulfill(status=200, json={"success": False, "error": "migration failed"})
        elif state["enabled"] is None:
            route.fulfill(status=503, json={"error": "Invalid value", "code": "invalid_memory_setting"})
        else:
            route.fulfill(status=200, json={"enabled": state["enabled"]})

    mock_page.route(f"**{endpoint}", handle_config)
    mock_page.goto(f"{running_server}/memory_browser")
    _open_auxiliary_panel(mock_page, "settings")
    checkbox = mock_page.locator(f"#{checkbox_id}")
    repair = mock_page.locator(f"#{checkbox_id.removesuffix('-checkbox')}-repair")
    expect(checkbox).to_be_disabled()
    expect(repair).to_be_visible()
    expect(mock_page.locator(f"#{checkbox_id.removesuffix('-checkbox')}-status")).to_have_attribute(
        "data-i18n", "memory.invalidToggleValue"
    )
    assert state["posts"] == []
    button = repair.locator(f"button[data-enabled='{str(enabled).lower()}']")
    button.focus()
    button.press("Enter")

    if save_succeeds:
        expect(checkbox).to_be_enabled()
        expect(checkbox).to_be_checked(checked=enabled)
        expect(checkbox).to_be_focused()
        expect(repair).to_be_hidden()
        expect(mock_page.locator(f"#{text_id}")).to_have_attribute(
            "data-i18n", "memory.enabled" if enabled else "memory.disabled"
        )
    else:
        expect(repair).to_be_visible()
        expect(checkbox).to_be_disabled()
        expect(mock_page.locator(f"#{checkbox_id.removesuffix('-checkbox')}-retry")).to_be_focused()
    assert state["posts"] == [{"enabled": enabled}]


@pytest.mark.frontend
@pytest.mark.parametrize("endpoint,checkbox_id,text_id", MEMORY_TOGGLE_CONFIGS, ids=["review", "powerful"])
def test_memory_browser_toggle_legacy_repair_is_not_resent_after_timeout(
    mock_page: Page, running_server: str, seed_memory_file, endpoint, checkbox_id, text_id
):
    """Repair saves share the existing timeout, readback and duplicate-submit guards."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    state = {"enabled": None, "posts": []}

    def handle_config(route):
        if route.request.method == "POST":
            state["posts"].append(_request_json(route))
            state["enabled"] = state["posts"][-1]["enabled"]
            route.fulfill(status=200, json={"success": True, "enabled": state["enabled"]})
        elif state["enabled"] is None:
            route.fulfill(status=503, json={"error": "Invalid value", "code": "invalid_memory_setting"})
        else:
            route.fulfill(status=200, json={"enabled": state["enabled"]})

    mock_page.route(f"**{endpoint}", handle_config)
    _hold_memory_toggle_request(mock_page, endpoint, "POST", "headers")
    mock_page.goto(f"{running_server}/memory_browser")
    _open_auxiliary_panel(mock_page, "settings")
    repair_id = f"{checkbox_id.removesuffix('-checkbox')}-repair"
    repair = mock_page.locator(f"#{repair_id}")
    expect(repair).to_be_visible()
    repair.locator("button[data-enabled='false']").click()
    mock_page.wait_for_function("window.__memoryToggleRequestHeld === true")
    mock_page.evaluate("id => document.querySelector('#' + id + ' button[data-enabled=\"true\"]').click()", repair_id)
    assert state["posts"] == [{"enabled": False}]
    expect(repair).to_be_hidden()
    expect(mock_page.locator(f"#{checkbox_id}")).to_be_disabled()
    mock_page.clock.fast_forward(30001)
    expect(mock_page.locator(f"#{checkbox_id}")).to_be_enabled()
    expect(mock_page.locator(f"#{checkbox_id}")).not_to_be_checked()
    assert state["posts"] == [{"enabled": False}]


# The memory behind the selected star is read on the right page of the map: the row that is open there.
SELECTED_MEMORY = "#memory-cluster-page .cluster-page-item.is-current .cluster-page-text"
# The star map used to draw a card of its own for the selected star (the memory, its buttons, what it links to).
# It no longer does, however it is mounted: nothing with these class names may turn up anywhere.
STAR_MAP_OWN_DETAIL = '[class*="starmap-detail"], [class*="starmap-rel"]'


# The small switch in the top left corner of the imprint panel: two words, one for each of its two pages.
# It belongs to the panel, not to either page.
IMPRINT_SWITCH = "#memory-panel-imprint > .imprint-switch"


def _imprint_switch_word(page: Page, name: str):
    """The word on the switch that stands for one of the two pages: "map" (star map) or "letter" (journal)."""
    return page.locator(f"{IMPRINT_SWITCH} > [data-imprint-go='{name}']")


def _turn_imprint_page(page: Page, name: str) -> None:
    """Flip the imprint panel to its other page the way a person does, and wait until it is the one showing."""
    panel = page.locator("#memory-panel-imprint")
    _imprint_switch_word(page, name).click()
    expect(panel).to_have_attribute("data-imprint-page", name)
    expect(panel.locator(f".imprint-page-{name}")).to_be_visible()


@pytest.mark.frontend
def test_memory_browser_defaults_to_imprint_tab_with_the_map_and_her_letter_one_page_over(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    """Opening /memory_browser lands on Our Imprint's map page; her letter, dimensions and trail are the page after."""
    _use_classic_layout(mock_page)
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    note_requests: list[dict] = []

    def handle_imprint_note(route):
        note_requests.append(_request_json(route) or {})
        route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "success": True,
                "note": {
                    "summary": "重新整理后的关系总结：四十二天的点滴都很珍贵。",
                    "commentary": "你总是把生活里的小仪式打理得很温柔。",
                    "blessing": "愿接下来的每一天都温暖相伴。",
                    "generated_at": "2026-11-21T09:15:00",
                    "language": "zh",
                    "source": "llm_cached",
                },
            },
        )

    mock_page.route("**/api/memory/imprint_note/**", handle_imprint_note)
    # the letter below is dated 2026-11-21, and a day of the current year is written without the year: keep the
    # browser in 2026 whenever this runs
    mock_page.clock.set_fixed_time("2026-12-01T12:00:00")
    mock_page.goto(f"{running_server}/memory_browser")

    expect(mock_page.locator("#memory-tab-imprint")).to_have_attribute("aria-selected", "true")
    panel = mock_page.locator("#memory-panel-imprint")
    expect(panel).to_be_visible()
    expect(mock_page.locator("#memory-panel-recent")).to_be_hidden()

    # Wait for overview hydration. The star map is ready, so the panel opens on the map page:
    # the map on the left, what she noted in the selected cluster on the right
    expect(panel.locator(".imprint-spread")).to_be_visible(timeout=10_000)
    expect(panel).to_have_attribute("data-imprint-page", "map")
    expect(panel.locator(".imprint-page-letter")).to_be_hidden()
    expect(mock_page.locator(SELECTED_MEMORY)).to_have_text("最近改喝燕麦拿铁")
    expect(mock_page.locator("#memory-profile-tab-badge")).to_have_text("3")
    # one lit button on the screen, and it is the reminder's
    assert panel.locator(".nk-btn--primary:visible").all_text_contents() == ["去看看"]

    # the switch in the corner says which page this is, and its other word turns the page. The map page no
    # longer ends in a row that quotes her letter: the spread is all there is on it, down to the panel's bottom edge
    expect(_imprint_switch_word(mock_page, "map")).to_have_attribute("aria-current", "page")
    map_page = panel.locator(".imprint-page-map")
    expect(map_page).not_to_contain_text("四十二天里")
    assert map_page.evaluate("page => Array.from(page.children, node => node.className)") == ["imprint-spread"]
    assert map_page.evaluate(
        """page => Math.abs(page.querySelector('.imprint-spread').getBoundingClientRect().bottom
            - page.closest('#memory-panel-imprint').getBoundingClientRect().bottom)"""
    ) <= 1
    _turn_imprint_page(mock_page, "letter")
    expect(map_page).to_be_hidden()
    # the focus stays on the word that was pressed, and the mark moved to it
    expect(_imprint_switch_word(mock_page, "letter")).to_be_focused()
    expect(_imprint_switch_word(mock_page, "letter")).to_have_attribute("aria-current", "page")
    expect(_imprint_switch_word(mock_page, "map")).not_to_have_attribute("aria-current", "page")
    # the letter page has no way back of its own (the switch is the way): no button on it is called 星图, and
    # the first thing in its scrolling column is the letter
    letter_page = panel.locator(".imprint-page-letter")
    expect(letter_page.get_by_role("button", name="星图")).to_have_count(0)
    assert letter_page.locator(".imprint-letter-scroll").evaluate(
        "column => column.firstElementChild.dataset.imprintSec"
    ) == "letter"

    # the letter is hers, signed with her name and the day it was written; one quiet line of numbers under it
    letter = panel.locator(".imprint-letter")
    expect(letter.locator(".imprint-summary-text")).to_contain_text("四十二天里")
    expect(letter.locator(".imprint-letter-sign")).to_contain_text("测试猫娘")
    expect(letter.locator(".imprint-letter-sign")).to_contain_text("11月21日")
    expect(letter.locator(".imprint-letter-sign")).not_to_contain_text("2026")
    for number in ("42", "368", "27"):
        expect(letter.locator(".imprint-letter-stats")).to_contain_text(number)
    expect(panel.locator(".imprint-her-name")).to_have_text("测试猫娘")
    expect(panel.locator(".imprint-her-stage")).to_have_text("深厚羁绊")
    # the reminder stands above her letter as well, and its button is the only lit one: the two actions under the
    # signature are text-only
    reminder = panel.locator(".imprint-attention-banner:visible")
    expect(reminder).to_have_count(1)
    expect(reminder).to_contain_text("3")
    assert panel.locator(".nk-btn--primary:visible").all_text_contents() == ["去看看"]

    # three sections down the page, and the same three in the navigation under her card
    assert panel.locator("[data-imprint-sec]").evaluate_all(
        "nodes => nodes.map(node => node.dataset.imprintSec)"
    ) == ["letter", "dims", "trail"]
    assert panel.locator(".imprint-her-nav button").all_text_contents() == ["寄语", "维度", "足迹"]
    expect(panel.locator(".imprint-her-nav button").first).to_have_attribute("aria-current", "true")

    # dimensions: the radar, and the six of them ranked by how much she knows
    expect(panel.locator(".imprint-radar-svg")).to_be_attached()
    assert panel.locator(".imprint-dims-count").all_text_contents() == ["7", "6", "5", "4", "4", "3"]
    expect(panel.locator(".imprint-dims-total")).to_contain_text("9")
    expect(panel.locator(".imprint-timeline-item")).to_have_count(2)

    # Manual trigger for refreshing warm relationship note (no automatic LLM call on open)
    assert len(note_requests) == 0
    mock_page.locator("#memory-generate-note-btn").click()
    expect(panel.locator(".imprint-summary-text")).to_contain_text("重新整理后的关系总结", timeout=5_000)
    assert len(note_requests) == 1
    # the whole panel was repainted, and it is still on the page the reader was on; so it is after leaving the tab
    expect(panel).to_have_attribute("data-imprint-page", "letter")
    mock_page.locator("#memory-tab-recent").click()
    mock_page.locator("#memory-tab-imprint").click()
    expect(panel.locator(".imprint-page-letter")).to_be_visible()

    _turn_imprint_page(mock_page, "map")
    panel.locator(".imprint-attention-banner:visible").get_by_role("button", name="去看看").click()
    expect(mock_page.locator("#memory-tab-profile")).to_have_attribute("aria-selected", "true")
    expect(mock_page.locator("#memory-attention-title")).to_be_focused()


@pytest.mark.frontend
@pytest.mark.parametrize(
    ("today", "signed", "noted", "trail"),
    [
        # what was written this year is dated without the year
        ("2026-12-01T12:00:00", "11月21日", "10月16日记下", ["11月18日", "11月15日"]),
        # read in a later year, the same days carry their year
        ("2027-01-05T12:00:00", "2026年11月21日", "2026年10月16日记下", ["2026年11月18日", "2026年11月15日"]),
    ],
)
def test_memory_browser_imprint_days_carry_their_year_only_when_it_is_not_this_year(
    mock_page: Page, running_server: str, seed_memory_file, today, signed, noted, trail,
):
    """The letter's signature, the open row of the list and the trail date their days by the browser's own year."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.clock.set_fixed_time(today)
    mock_page.goto(f"{running_server}/memory_browser")
    panel = mock_page.locator("#memory-panel-imprint")
    expect(panel.locator(".imprint-spread")).to_be_visible(timeout=10_000)
    expect(panel.locator(".cluster-page-item.is-current .cluster-page-date")).to_have_text(noted)
    _turn_imprint_page(mock_page, "letter")
    expect(panel.locator(".imprint-letter-sign")).to_have_text(f"测试猫娘 · {signed}")
    assert panel.locator(".imprint-timeline-date").all_text_contents() == trail


@pytest.mark.frontend
@pytest.mark.parametrize("pending", [3, 0])
def test_memory_browser_imprint_without_a_letter_offers_to_write_one(
    mock_page: Page, running_server: str, seed_memory_file, pending,
):
    """With no letter yet the letter page says so and offers to write one, lit unless something waits for the user's answer."""
    overview = _build_default_memory_overview()
    overview["imprint"]["warm_summary"]["cached_note"] = None
    _set_waiting(overview, pending)
    _install_ready_memory_browser_routes(mock_page, seed_memory_file, overview_data=overview)
    mock_page.goto(f"{running_server}/memory_browser")

    panel = mock_page.locator("#memory-panel-imprint")
    expect(panel.locator(".imprint-spread")).to_be_visible(timeout=10_000)
    expect(mock_page.locator(SELECTED_MEMORY)).to_have_count(1)
    # the map page used to end in a row inviting her to write; that row is gone, the letter page does the asking
    expect(panel.locator(".imprint-page-map")).not_to_contain_text("写几句话")
    assert panel.locator(".imprint-page-map").evaluate("page => page.childElementCount") == 1
    # on the map page the only lit button is the reminder's, when there is one
    assert panel.locator(".nk-btn--primary:visible").all_text_contents() == (["去看看"] if pending else [])
    # one reminder a page, or none at all
    expect(panel.locator(".imprint-attention-banner")).to_have_count(2 if pending else 0)

    _turn_imprint_page(mock_page, "letter")
    letter = panel.locator(".imprint-letter")
    expect(letter.locator(".imprint-letter-empty")).to_contain_text("测试猫娘")
    expect(letter.locator(".imprint-letter-text")).to_have_count(0)
    expect(letter.locator(".imprint-letter-sign")).to_have_count(0)
    expect(letter.locator("#memory-export-keepsake-btn")).to_be_visible()
    # what waits for the user's answer is lit; a letter can be written at any time, so it is lit only when nothing waits
    expect(letter.locator("#memory-generate-note-btn")).to_have_text("生成专属寄语")
    assert panel.locator(".nk-btn--primary:visible").all_text_contents() == (["去看看"] if pending else ["生成专属寄语"])
    _assert_looks_like_library(
        mock_page, "#memory-generate-note-btn", f"nk-btn nk-btn--{'secondary' if pending else 'primary'} nk-btn--sm"
    )


@pytest.mark.frontend
@pytest.mark.parametrize("pending", [3, 0])
def test_memory_browser_imprint_cold_start_shows_the_reminder_above_the_letter(
    mock_page: Page, running_server: str, seed_memory_file, pending,
):
    """Too few memories for a star map, the panel opens on the letter page: what waits for confirmation is said there too."""
    overview = _build_default_memory_overview()
    _set_waiting(overview, pending)
    _install_ready_memory_browser_routes(mock_page, seed_memory_file, overview_data=overview)
    cold = {"success": True, "ready": False, "embedded_count": 6, "min_required": 15, "points": [], "clusters": []}
    mock_page.route("**/api/memory/star_map/**", lambda route: route.fulfill(json=cold))
    mock_page.emulate_media(reduced_motion="reduce")
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    panel = mock_page.locator("#memory-panel-imprint")
    expect(panel).to_have_attribute("data-imprint-page", "letter", timeout=10_000)
    if not pending:
        expect(panel.locator(".imprint-attention-banner")).to_have_count(0)
        _turn_imprint_page(mock_page, "map")
        expect(panel.locator(".imprint-attention-banner")).to_have_count(0)
        return
    reminder = panel.locator(".imprint-page-letter .imprint-attention-banner")
    expect(reminder).to_be_visible()
    expect(reminder).to_be_in_viewport(ratio=1)
    expect(reminder).to_contain_text("3")

    # the copy on the page that is turned away cannot be reached with the keyboard
    mock_page.locator(IMPRINT_SWITCH).locator("button").last.focus()
    reached = set()
    for _ in range(40):
        mock_page.keyboard.press("Tab")
        reached.add(mock_page.evaluate(
            """() => {
                const row = document.activeElement.closest('.imprint-attention-banner');
                return row ? row.closest('.imprint-page').dataset.imprintPageName : '';
            }"""
        ))
    assert "letter" in reached and "map" not in reached

    go = panel.get_by_role("button", name="去看看")
    expect(go).to_have_count(1)
    go.click()
    expect(mock_page.locator("#memory-tab-profile")).to_have_attribute("aria-selected", "true")
    expect(mock_page.locator("#memory-attention-title")).to_be_focused()


@pytest.mark.frontend
@pytest.mark.parametrize(("width", "height"), [(1440, 900), (1240, 940), (720, 560)])
def test_memory_browser_imprint_reminder_on_the_letter_page_keeps_clear_of_the_rest(
    mock_page: Page, running_server: str, seed_memory_file, width, height,
):
    """The reminder tops the letter's column, level with her card, and touches neither the switch, the page nav nor a toast."""
    _use_classic_layout(mock_page)
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.emulate_media(reduced_motion="reduce")
    mock_page.set_viewport_size({"width": width, "height": height})
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    panel = mock_page.locator("#memory-panel-imprint")
    expect(panel.locator(".starmap-canvas")).to_be_visible(timeout=10_000)
    _turn_imprint_page(mock_page, "letter")
    # asking for a new letter ends with a toast in the panel's corner
    mock_page.route(
        "**/api/memory/imprint_note/**", lambda route: route.fulfill(status=500, json={"success": False, "error": "no model"}),
    )
    mock_page.locator("#memory-generate-note-btn").click()
    expect(panel.locator("#memory-imprint-toast-slot > *")).to_be_visible()
    panel.locator(".imprint-letter-scroll").evaluate("page => { page.scrollTop = 0; }")
    boxes = {
        name: panel.locator(selector).bounding_box()
        for name, selector in (
            ("reminder", ".imprint-page-letter .imprint-attention-banner"),
            ("switch", ".imprint-switch"),
            ("nav", ".imprint-her-nav"),
            ("card", ".imprint-her-card"),
            ("letter", ".imprint-letter-text"),
            ("toast", "#memory-imprint-toast-slot > *"),
        )
    }

    def apart(one: dict, other: dict) -> bool:
        return (
            one["x"] + one["width"] <= other["x"] or other["x"] + other["width"] <= one["x"]
            or one["y"] + one["height"] <= other["y"] or other["y"] + other["height"] <= one["y"]
        )

    for name in ("switch", "nav", "card", "letter", "toast"):
        assert apart(boxes["reminder"], boxes[name]), (name, boxes["reminder"], boxes[name])
    if width >= 900:
        assert boxes["reminder"]["y"] == pytest.approx(boxes["card"]["y"], abs=1)
    # the row is inside the letter's section, so every section still starts where the page nav goes to: picking the
    # letter again brings the reminder back with it
    nav = panel.locator(".imprint-her-nav button")
    assert nav.evaluate_all("buttons => buttons.map(button => button.getAttribute('aria-current'))") == ["true", "false", "false"]
    nav.nth(1).click()
    expect(nav.nth(1)).to_have_attribute("aria-current", "true")
    nav.nth(0).click()
    expect(nav.nth(0)).to_have_attribute("aria-current", "true")
    expect(panel.locator(".imprint-page-letter .imprint-attention-banner")).to_be_in_viewport(ratio=1)


@pytest.mark.frontend
@pytest.mark.parametrize("letter", ["short", "long", "none"])
@pytest.mark.parametrize("pending", [0, 3])
def test_memory_browser_imprint_letter_is_centred_on_her_card_when_it_is_the_shorter(
    mock_page: Page, running_server: str, seed_memory_file, letter, pending,
):
    """What stands beside her card is centred on it when it is the shorter one, and starts level with its top when taller.

    With something waiting for confirmation the reminder takes the top of that column and the letter the rest of it.
    """
    _use_classic_layout(mock_page)
    overview = _build_default_memory_overview()
    _set_waiting(overview, pending)
    if letter == "long":
        note = overview["imprint"]["warm_summary"]["cached_note"]
        note["summary"] = note["summary"] * 12
    elif letter == "none":
        overview["imprint"]["warm_summary"]["cached_note"] = None
    _install_ready_memory_browser_routes(mock_page, seed_memory_file, overview_data=overview)
    mock_page.set_viewport_size({"width": 1440, "height": 900})
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    _turn_imprint_page(mock_page, "letter")

    panel = mock_page.locator("#memory-panel-imprint")
    card = panel.locator(".imprint-her-card").bounding_box()
    # the letter with its signature, the line of numbers and the two quiet buttons; or the invitation to write one
    top, bottom = panel.locator(".imprint-letter-body").evaluate(
        "body => [body.firstElementChild.getBoundingClientRect().top, body.lastElementChild.getBoundingClientRect().bottom]"
    )
    start = card["y"]
    if pending:
        reminder = panel.locator(".imprint-page-letter .imprint-attention-banner")
        assert reminder.bounding_box()["y"] == pytest.approx(card["y"], abs=1)
        start += reminder.evaluate("row => row.offsetHeight + parseFloat(getComputedStyle(row).marginBottom)")
    room = card["y"] + card["height"] - start
    if letter == "long":
        assert bottom - top > room
        assert top == pytest.approx(start, abs=1)
    else:
        assert bottom - top < room
        assert (top + bottom) / 2 == pytest.approx(start + room / 2, abs=1.5)
    if letter == "none":
        # the line saying there is no letter yet is set like a title
        assert panel.locator(".imprint-letter-empty").evaluate(
            """node => [getComputedStyle(node).fontSize,
                getComputedStyle(node).fontFamily === getComputedStyle(document.querySelector('.imprint-sec-title')).fontFamily]"""
        ) == ["22px", True]


@pytest.mark.frontend
@pytest.mark.parametrize("reduced_motion", ["no-preference", "reduce"])
def test_memory_browser_imprint_switch_stays_put_and_marks_the_page_showing(
    mock_page: Page, running_server: str, seed_memory_file, reduced_motion,
):
    """Two words in the panel's corner, in one place on both pages; the marked one is the page showing, and pressing the other turns the page."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.emulate_media(reduced_motion=reduced_motion)
    mock_page.set_viewport_size({"width": 1240, "height": 640})
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    panel = mock_page.locator("#memory-panel-imprint")
    switch = mock_page.locator(IMPRINT_SWITCH)
    words = {name: _imprint_switch_word(mock_page, name) for name in ("map", "letter")}
    expect(panel.locator(".imprint-spread")).to_be_visible(timeout=10_000)

    # a named group of two plain buttons, both reachable with Tab; it must not read as a second row of tabs
    expect(mock_page.get_by_role("navigation", name="这一页签的两页")).to_have_count(1)
    assert switch.locator("button").all_text_contents() == ["星图", "手账"]
    assert switch.evaluate(
        "node => [node.tagName, node.getAttribute('role'), node.querySelectorAll('[role]').length,"
        " Array.from(node.children, word => word.tabIndex)]"
    ) == ["NAV", None, 0, [0, 0]]

    def boxes() -> list:
        return [switch.bounding_box()] + [word.bounding_box() for word in words.values()]

    def look(name: str) -> dict:
        # how the word is set and how its star is inked, once the colours have stopped moving
        mock_page.wait_for_function(
            "() => document.querySelector('#memory-panel-imprint > .imprint-switch').getAnimations({ subtree: true }).length === 0"
        )
        return words[name].evaluate(
            """word => {
                const own = getComputedStyle(word);
                const star = getComputedStyle(word.querySelector('.nk-star'));
                return { weight: own.fontWeight, ink: own.color, star: star.backgroundColor, starOpacity: Number(star.opacity),
                    plain: [own.textDecorationLine, own.backgroundColor, own.boxShadow, own.borderBottomWidth].join(' | ') };
            }"""
        )

    def ink(token: str) -> str:
        # what a style-library colour resolves to where the switch is (a glass can restate a token for what is on it)
        return panel.evaluate(
            """(panel, token) => {
                const probe = document.createElement('span');
                probe.style.cssText = `position: absolute; color: var(${token})`;
                panel.appendChild(probe);
                const colour = getComputedStyle(probe).color;
                probe.remove();
                return colour;
            }""",
            token,
        )

    def assert_marked(current: str, other: str) -> None:
        expect(words[current]).to_have_attribute("aria-current", "page")
        expect(words[other]).not_to_have_attribute("aria-current", "page")
        here, there = look(current), look(other)
        # the page showing: its word a step heavier in the main ink, its star in the primary ink;
        # the other page: a faint star and the secondary ink
        assert (here["weight"], there["weight"]) == ("500", "400")
        assert here["ink"] == ink("--nk-ink") and there["ink"] == ink("--nk-ink-2")
        assert here["star"] == ink("--nk-primary-ink") and here["starOpacity"] == 1
        assert there["star"] != here["star"] and there["starOpacity"] < 0.5
        # neither word carries an underline, a fill or an edge: those are what the real tabs above are made of
        assert here["plain"] == there["plain"] == "none | rgba(0, 0, 0, 0) | none | 0px"

    assert_marked("map", "letter")
    home = boxes()
    # the switch sits in the panel's top left corner, over the canvas of the map
    panel_box, canvas_box = panel.bounding_box(), mock_page.locator(".starmap-canvas").bounding_box()
    assert home[0]["x"] - panel_box["x"] == pytest.approx(32, abs=1) and home[0]["y"] - panel_box["y"] == pytest.approx(12, abs=1)
    assert canvas_box["x"] <= home[0]["x"] and canvas_box["y"] <= home[0]["y"]
    assert home[0]["y"] + home[0]["height"] <= canvas_box["y"] + canvas_box["height"]

    # pressing the other word: the mark and the focus are on it at once; the page itself fades out first and the
    # other one fades in after it (with reduced motion it is simply swapped), and the switch never moves or fades
    pressed = words["letter"].evaluate(
        """word => {
            word.click();
            const panel = document.querySelector('#memory-panel-imprint');
            return { turning: panel.classList.contains('is-turning'), page: panel.dataset.imprintPage,
                marked: word.getAttribute('aria-current'), focused: document.activeElement === word,
                switchOpacity: getComputedStyle(word.parentElement).opacity };
        }"""
    )
    assert pressed["marked"] == "page" and pressed["focused"] and pressed["switchOpacity"] == "1"
    if reduced_motion == "reduce":
        assert (pressed["turning"], pressed["page"]) == (False, "letter")
    else:
        assert (pressed["turning"], pressed["page"]) == (True, "map")
    expect(panel).to_have_attribute("data-imprint-page", "letter")
    expect(panel).not_to_have_class(re.compile(r"\bis-turning\b"))
    expect(panel.locator(".imprint-page-letter")).to_be_visible()
    expect(words["letter"]).to_be_focused()
    assert_marked("letter", "map")
    # the same place on the second page, to the pixel: the nav and each of its two words
    assert boxes() == home
    # the letter page starts below it: her card and the letter both stand clear of the switch
    switch_bottom = home[0]["y"] + home[0]["height"]
    assert panel.locator(".imprint-her-card").bounding_box()["y"] >= switch_bottom + 8
    assert panel.locator(".imprint-letter-main").bounding_box()["y"] >= switch_bottom + 8

    # a click on the word of the page already showing changes nothing
    words["letter"].click()
    expect(panel).to_have_attribute("data-imprint-page", "letter")
    expect(words["letter"]).to_be_focused()
    # the pointer leaves the switch: a word under it takes the hover ink, which is not what is looked at below
    mock_page.mouse.move(1, 1)

    # the keyboard: the arrows move between the two words without turning the page, Enter and Space turn it
    mock_page.keyboard.press("ArrowLeft")
    expect(words["map"]).to_be_focused()
    expect(panel).to_have_attribute("data-imprint-page", "letter")
    mock_page.keyboard.press("Enter")
    expect(panel).to_have_attribute("data-imprint-page", "map")
    expect(panel.locator(".imprint-page-map")).to_be_visible()
    expect(words["map"]).to_be_focused()
    assert_marked("map", "letter")
    assert boxes() == home
    mock_page.keyboard.press("ArrowRight")
    expect(words["letter"]).to_be_focused()
    mock_page.keyboard.press("Space")
    expect(panel).to_have_attribute("data-imprint-page", "letter")
    expect(words["letter"]).to_be_focused()
    mock_page.keyboard.press("ArrowRight")
    expect(words["map"]).to_be_focused()
    # Tab goes on from one word to the other like any two buttons
    mock_page.keyboard.press("Tab")
    expect(words["letter"]).to_be_focused()

    # a repaint of the whole panel (a change of language does one) draws the switch anew: the mark and the
    # keyboard focus are where they were
    words["letter"].evaluate("word => { word.dataset.before = 'repaint'; }")
    mock_page.evaluate("() => window.dispatchEvent(new Event('localechange'))")
    expect(words["letter"]).not_to_have_attribute("data-before", "repaint")
    expect(words["letter"]).to_be_focused()
    expect(panel).to_have_attribute("data-imprint-page", "letter")
    assert_marked("letter", "map")
    assert boxes() == home


@pytest.mark.frontend
def test_memory_browser_imprint_narrow_window_keeps_switch_and_page_nav_on_one_row(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """In the smallest window the tabs, the switch and the letter page's own navigation must not pile up as three rows."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.emulate_media(reduced_motion="reduce")
    mock_page.set_viewport_size({"width": 720, "height": 560})
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    panel = mock_page.locator("#memory-panel-imprint")
    switch = mock_page.locator(IMPRINT_SWITCH)
    expect(panel.locator(".starmap-canvas")).to_be_visible(timeout=10_000)

    # the map page: the switch lies over the top left corner of the canvas, lined up with the tabs above it
    on_map = switch.bounding_box()
    canvas = panel.locator(".starmap-canvas").bounding_box()
    assert canvas["x"] <= on_map["x"] and canvas["y"] <= on_map["y"]
    assert on_map["y"] + on_map["height"] <= canvas["y"] + canvas["height"]
    tab_text_left = mock_page.locator("#memory-tab-imprint").evaluate(
        "tab => { const range = document.createRange(); range.selectNodeContents(tab); return range.getBoundingClientRect().left; }"
    )
    assert on_map["x"] == pytest.approx(tab_text_left, abs=1)

    # this page scrolls as a whole here and the switch stays where it is: what has been scrolled up fades out
    # before it reaches the two words, by as much as was scrolled and no further than the switch's lower edge
    map_page = panel.locator(".imprint-page-map")

    def veil() -> list:
        return map_page.evaluate(
            """page => [page.scrollTop, page.style.getPropertyValue('--imprint-map-veil'),
                getComputedStyle(page).maskImage || getComputedStyle(page).webkitMaskImage]"""
        )

    assert map_page.evaluate("page => page.scrollHeight > page.clientHeight")
    assert "rgba(0, 0, 0, 0) 0px, rgb(0, 0, 0) 0px" in veil()[2]
    reach = on_map["y"] + on_map["height"] - panel.bounding_box()["y"]
    for scroll_to in (20, 200):
        map_page.evaluate("(page, top) => { page.scrollTop = top; }", scroll_to)
        mock_page.wait_for_function(
            "want => document.querySelector('.imprint-page-map').style.getPropertyValue('--imprint-map-veil') === want",
            arg=f"{min(scroll_to, reach):g}px",
        )
        scrolled, hidden, mask = veil()
        assert scrolled == scroll_to and f"rgba(0, 0, 0, 0) {hidden}," in mask
        assert switch.bounding_box() == on_map
    map_page.evaluate("page => { page.scrollTop = 0; }")

    _turn_imprint_page(mock_page, "letter")
    on_letter = switch.bounding_box()
    assert on_letter == on_map
    nav = panel.locator(".imprint-her-nav")
    nav_words = [word.bounding_box() for word in nav.locator("button").all()]
    assert len(nav_words) == 3
    # one row: the three words of the page's navigation share the switch's row, to its right, up to the page's edge
    for word in nav_words:
        assert word["y"] + word["height"] / 2 == pytest.approx(on_letter["y"] + on_letter["height"] / 2, abs=1.5)
        assert word["x"] >= on_letter["x"] + on_letter["width"] + 16
    assert [word["x"] for word in nav_words] == sorted(word["x"] for word in nav_words)
    last_text_right = nav.locator("button").last.evaluate(
        "word => { const range = document.createRange(); range.selectNodeContents(word); return range.getBoundingClientRect().right; }"
    )
    assert last_text_right == pytest.approx(720 - on_letter["x"], abs=2)
    # her card, her name and the letter come under that row; nothing in the row is underlined like a tab
    card = panel.locator(".imprint-her-card").bounding_box()
    assert card["y"] >= on_letter["y"] + on_letter["height"]
    assert panel.locator(".imprint-letter-scroll").bounding_box()["y"] >= card["y"] + card["height"]
    assert nav.evaluate(
        "nav => [getComputedStyle(nav).boxShadow].concat(Array.from(nav.children, word => getComputedStyle(word).boxShadow))"
    ) == ["none"] * 4
    expect(nav.locator("button").first).to_have_attribute("aria-current", "true")
    assert nav.locator("button").first.evaluate("word => getComputedStyle(word).fontWeight") == "500"
    # and nothing is pushed out sideways
    assert mock_page.evaluate("() => document.scrollingElement.scrollWidth <= window.innerWidth")
    assert panel.evaluate("node => node.scrollWidth <= node.clientWidth")


@pytest.mark.frontend
def test_memory_browser_imprint_right_page_lists_the_cluster_and_follows_the_map(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """The right page lists what she noted in the selected star's cluster; picking there and on the map stay in step."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    payload = _star_map_payload()
    for index, point in enumerate(payload["points"]):
        point["created_at"] = f"2026-11-{index + 1:02d}T10:00:00"
    mock_page.route("**/api/memory/star_map/**", lambda route: route.fulfill(json=payload))
    mock_page.emulate_media(reduced_motion="reduce")
    # a short window: the four rows do not all fit, so the list has to scroll inside itself
    mock_page.set_viewport_size({"width": 1280, "height": 560})
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    page = mock_page.locator("#memory-cluster-page")
    rows = page.locator(".cluster-page-row")
    legend = mock_page.locator(".starmap-legend-pill")

    # the map opens on the cluster of its first star, with the latest memory there selected: the list is at its
    # top, the latest memory first, and that first row is the open one
    expect(page.locator(".cluster-page-title")).to_have_text("星团 0", timeout=10_000)
    assert rows.locator(".cluster-page-text").all_text_contents() == [f"第 0 团第 {k} 颗" for k in (3, 2, 1, 0)]
    expect(mock_page.locator(SELECTED_MEMORY)).to_have_text("第 0 团第 3 颗")
    expect(page.locator(".cluster-page-item").first).to_have_class(re.compile(r"\bis-current\b"))
    expect(page.locator(".cluster-page-count")).to_contain_text("4")
    # the star map draws no card of its own for the selected star
    expect(mock_page.locator(STAR_MAP_OWN_DETAIL)).to_have_count(0)
    cluster_list = page.locator(".cluster-page-list")
    assert cluster_list.evaluate("list => list.scrollHeight > list.clientHeight && list.scrollTop === 0")
    # nothing sits on the canvas until the view was moved, and the camera still shows the whole map:
    # no line runs from the selected star to its row yet
    expect(mock_page.get_by_role("button", name="重置视角")).to_be_hidden()
    assert (mock_page.locator(".imprint-link path").get_attribute("d") or "") == ""

    def top_fade() -> list:
        # how much of the list's top edge fades out, as the script set it and as the mask uses it
        return cluster_list.evaluate(
            """list => [list.scrollTop, list.style.getPropertyValue('--cluster-list-fade-top'),
                getComputedStyle(list).maskImage || getComputedStyle(list).webkitMaskImage]"""
        )

    # not scrolled, the first row is whole: the top edge does not fade
    scroll_top, fade, mask = top_fade()
    assert (scroll_top, fade) == (0, "0px") and "rgb(0, 0, 0) 0px," in mask

    # the legend picks the cluster's first star, which is the last row here: it is brought into sight, clear of the
    # edges that fade, and a thin line ties the star to it now that the camera is on its cluster
    legend.nth(0).click()
    expect(mock_page.locator(SELECTED_MEMORY)).to_have_text("第 0 团第 0 颗")
    assert page.locator(".cluster-page-item.is-current .cluster-page-row").evaluate(
        """row => {
            const list = row.closest('.cluster-page-list').getBoundingClientRect();
            const box = row.getBoundingClientRect();
            return box.top >= list.top - 1 && box.bottom <= list.bottom + 1;
        }"""
    )
    assert (mock_page.locator(".imprint-link path").get_attribute("d") or "").startswith("M")
    expect(mock_page.get_by_role("button", name="重置视角")).to_be_visible()
    # scrolled, the top edge fades like the bottom one: by as much as was scrolled, 32px at most
    mock_page.wait_for_function(
        "() => document.querySelector('.cluster-page-list').style.getPropertyValue('--cluster-list-fade-top') !== '0px'"
    )
    scroll_top, fade, mask = top_fade()
    assert scroll_top > 0 and fade == f"{min(scroll_top, 32):g}px" and f"rgb(0, 0, 0) {fade}," in mask

    # a row picks its star on the map; the keyboard focus follows to the row that opened
    rows.nth(1).click()
    expect(mock_page.locator(SELECTED_MEMORY)).to_have_text("第 0 团第 2 颗")
    expect(page.locator(".cluster-page-item.is-current .cluster-page-row")).to_be_focused()
    expect(legend.nth(0)).to_have_attribute("aria-pressed", "true")
    # the open row offers the memories linked to it (two at most), and they jump
    linked = page.locator(".cluster-page-rel")
    expect(linked).to_have_count(2)
    linked.first.click()
    expect(mock_page.locator(SELECTED_MEMORY)).to_have_text("第 0 团第 0 颗")

    # the footer turns to the next and the previous cluster, by name
    expect(page.locator(".cluster-page-next")).to_have_text("星团 1")
    page.locator(".cluster-page-next").click()
    expect(page.locator(".cluster-page-title")).to_have_text("星团 1")
    expect(mock_page.locator(SELECTED_MEMORY)).to_have_text("第 1 团第 0 颗")
    expect(legend.nth(1)).to_have_attribute("aria-pressed", "true")
    page.locator(".cluster-page-prev").click()
    page.locator(".cluster-page-prev").click()
    expect(page.locator(".cluster-page-title")).to_have_text("星团 4")

    # and the map leads the page: a legend entry, then a star on the canvas
    legend.nth(2).click()
    expect(page.locator(".cluster-page-title")).to_have_text("星团 2")
    expect(mock_page.locator(SELECTED_MEMORY)).to_have_text("第 2 团第 0 颗")
    expect(rows).to_have_count(4)


@pytest.mark.frontend
@pytest.mark.parametrize("width", [1440, 720])
def test_memory_browser_imprint_long_trail_reads_down_the_page(
    mock_page: Page, running_server: str, seed_memory_file, width,
):
    """On the letter page dimensions and trail are two sections, one under the other; a long trail only lengthens it."""
    overview = _build_default_memory_overview()
    long_text = "夏夜的风很轻，我们聊了好多没来得及说的事。" * 55
    evolution = overview["imprint"]["evolution"][0]
    evolution["previous_text"] = long_text
    evolution["current_text"] = "后来我们约好每周都留一点时间给彼此。" * 25
    _install_ready_memory_browser_routes(mock_page, seed_memory_file, overview_data=overview)
    mock_page.set_viewport_size({"width": width, "height": 1400})
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    _turn_imprint_page(mock_page, "letter")

    panel = mock_page.locator("#memory-panel-imprint")
    scroller = panel.locator(".imprint-letter-scroll")
    dims = panel.locator('[data-imprint-sec="dims"]')
    trail = panel.locator('[data-imprint-sec="trail"]')
    timeline = trail.locator(".imprint-timeline-list")
    expect(timeline.locator(".imprint-evolution-old")).to_have_text(long_text)

    # the radar is drawn at its own size whatever sits below it
    chart_box = dims.locator(".imprint-radar-svg").bounding_box()
    assert chart_box["width"] == pytest.approx(280, abs=1) and chart_box["height"] == pytest.approx(240, abs=1)
    dims_box, trail_box = dims.bounding_box(), trail.bounding_box()
    assert trail_box["y"] >= dims_box["y"] + dims_box["height"] - 1
    # the trail is not a scroll box of its own: the page scrolls, and the long text wraps instead of pushing it sideways
    assert timeline.evaluate("list => list.scrollHeight === list.clientHeight")
    assert scroller.evaluate("node => node.scrollHeight > node.clientHeight && node.scrollWidth <= node.clientWidth + 1")
    # the navigation under her card takes the reading there: the mark moves on the click, the page scrolls after it
    # until the trail is at the top (or the page is at its end)
    panel.locator(".imprint-her-nav button").nth(2).click()
    expect(panel.locator(".imprint-her-nav button").nth(2)).to_have_attribute("aria-current", "true")
    mock_page.wait_for_function(
        """() => {
            const page = document.querySelector('.imprint-letter-scroll');
            const trail = page.querySelector('[data-imprint-sec="trail"]');
            const goal = Math.min(trail.offsetTop, page.scrollHeight - page.clientHeight);
            return goal > 0 && Math.abs(page.scrollTop - goal) <= 1;
        }"""
    )
    expect(panel.locator(".imprint-her-nav button").nth(2)).to_have_attribute("aria-current", "true")


@pytest.mark.frontend
@pytest.mark.parametrize("reduced_motion", ["no-preference", "reduce"])
def test_memory_browser_imprint_page_nav_marks_the_section_that_was_picked(
    mock_page: Page, running_server: str, seed_memory_file, reduced_motion,
):
    """A section picked in the letter page's navigation is the one marked, even when the page ends before it reaches the top."""
    _use_classic_layout(mock_page)
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.emulate_media(reduced_motion=reduced_motion)
    mock_page.set_viewport_size({"width": 1440, "height": 900})
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    _turn_imprint_page(mock_page, "letter")
    panel = mock_page.locator("#memory-panel-imprint")
    scroller = panel.locator(".imprint-letter-scroll")
    nav = panel.locator(".imprint-her-nav button")

    def marked() -> list:
        return nav.evaluate_all("buttons => buttons.map(button => button.getAttribute('aria-current') === 'true')")

    def scrolled_to(top: float) -> None:
        mock_page.wait_for_function(
            "top => Math.abs(document.querySelector('.imprint-letter-scroll').scrollTop - top) <= 1", arg=top,
        )

    reach, dimensions_top = scroller.evaluate(
        """node => [node.scrollHeight - node.clientHeight, node.querySelector('[data-imprint-sec="dims"]').offsetTop]"""
    )
    # the page is longer than the window, but not by enough to bring "dimensions" to the top: scrolling to it
    # ends at the very bottom, where the position alone would say "trail"
    assert 0 < reach < dimensions_top
    assert marked() == [True, False, False]

    nav.nth(1).click()
    assert marked() == [False, True, False]
    scrolled_to(reach)
    mock_page.wait_for_timeout(200)
    assert marked() == [False, True, False]
    # already at the bottom, a click scrolls nothing: the mark follows the click all the same
    nav.nth(2).click()
    assert marked() == [False, False, True]
    nav.nth(1).click()
    assert marked() == [False, True, False]

    # a repaint (the language changed, a refresh came in) builds the page anew: still at the bottom, still "dimensions"
    panel.evaluate("panel => { panel.querySelector('.imprint-page-letter').dataset.stale = '1'; }")
    mock_page.evaluate("() => window.dispatchEvent(new Event('localechange'))")
    expect(panel.locator("[data-stale]")).to_have_count(0)
    mock_page.wait_for_timeout(200)
    scrolled_to(reach)
    assert marked() == [False, True, False]

    # with a letter longer than the window, a taller window leaves less to scroll and the browser pulls the page up:
    # nobody scrolled, the mark stays
    letter = panel.locator('[data-imprint-sec="letter"]')
    letter.evaluate("section => { section.style.minHeight = '700px'; }")
    nav.nth(1).click()
    room = "node => node.scrollHeight - node.clientHeight"
    long_reach = scroller.evaluate(room)
    scrolled_to(long_reach)
    mock_page.set_viewport_size({"width": 1440, "height": 1000})
    scrolled_to(long_reach - 100)
    assert scroller.evaluate(room) == long_reach - 100
    mock_page.wait_for_timeout(200)
    assert marked() == [False, True, False]
    letter.evaluate("section => { section.style.minHeight = ''; }")
    mock_page.set_viewport_size({"width": 1440, "height": 900})
    nav.nth(1).click()
    scrolled_to(reach)

    # the reader scrolling the page takes the mark back to where the page is: up at the letter, down at the trail
    box = scroller.bounding_box()
    mock_page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    mock_page.mouse.wheel(0, -reach - 400)
    scrolled_to(0)
    expect(nav.nth(0)).to_have_attribute("aria-current", "true")
    assert marked() == [True, False, False]
    mock_page.mouse.wheel(0, reach + 400)
    scrolled_to(reach)
    expect(nav.nth(2)).to_have_attribute("aria-current", "true")
    assert marked() == [False, False, True]


@pytest.mark.frontend
@pytest.mark.parametrize("out_of_sight", ["behind another tab", "behind the panel's other page"])
def test_memory_browser_imprint_repaint_out_of_sight_keeps_the_reading_places(
    mock_page: Page, running_server: str, seed_memory_file, out_of_sight,
):
    """A repaint of the imprint panel while one of its scrolling columns is hidden leaves that column where it was read to."""
    overview = _build_default_memory_overview()
    overview["imprint"]["evolution"][0]["previous_text"] = "夏夜的风很轻，我们聊了好多没来得及说的事。" * 55
    _install_ready_memory_browser_routes(mock_page, seed_memory_file, overview_data=overview)
    payload = _star_map_payload()
    for index, point in enumerate(payload["points"]):
        point["created_at"] = f"2026-11-{index + 1:02d}T10:00:00"
    mock_page.route("**/api/memory/star_map/**", lambda route: route.fulfill(json=payload))
    mock_page.emulate_media(reduced_motion="reduce")
    # a short window: neither the list of the cluster nor the letter page fits, so both scroll inside themselves
    mock_page.set_viewport_size({"width": 1280, "height": 560})
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    panel = mock_page.locator("#memory-panel-imprint")
    cluster_list = panel.locator(".cluster-page-list")
    letter = panel.locator(".imprint-letter-scroll")
    expect(cluster_list).to_be_visible(timeout=10_000)

    def repaint() -> None:
        # the language changed: the whole panel is painted again, whichever part of it is showing
        panel.evaluate("panel => panel.querySelectorAll('.imprint-page').forEach(page => { page.dataset.stale = '1'; })")
        mock_page.evaluate("() => window.dispatchEvent(new Event('localechange'))")
        expect(panel.locator(".imprint-page")).to_have_count(2)
        expect(panel.locator(".imprint-page[data-stale]")).to_have_count(0)

    def two_frames() -> None:
        mock_page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")

    def hide_repaint_show(page_name: str) -> None:
        other_page = "letter" if page_name == "map" else "map"
        if out_of_sight == "behind another tab":
            mock_page.locator("#memory-tab-history").click()
            expect(panel).to_be_hidden()
            repaint()
            mock_page.locator("#memory-tab-imprint").click()
        else:
            _turn_imprint_page(mock_page, other_page)
            repaint()
            _turn_imprint_page(mock_page, page_name)
        expect(panel.locator(f".imprint-page-{page_name}")).to_be_visible()
        two_frames()

    # the list of the cluster, read half of the way down
    cluster_list.evaluate("list => { list.scrollTop = Math.round((list.scrollHeight - list.clientHeight) / 2); }")
    two_frames()
    read_to = cluster_list.evaluate("list => list.scrollTop")
    assert read_to > 0
    hide_repaint_show("map")
    assert cluster_list.evaluate(
        "list => [list.scrollTop, list.style.getPropertyValue('--cluster-list-fade-top')]"
    ) == [read_to, f"{min(read_to, 32):g}px"]
    # nothing was picked meanwhile: the camera did not move and the row that was open still is
    expect(mock_page.locator(SELECTED_MEMORY)).to_have_text("第 0 团第 3 颗")

    # the letter page, read down into the trail
    _turn_imprint_page(mock_page, "letter")
    letter.evaluate("page => { page.scrollTop = 420; }")
    two_frames()
    assert letter.evaluate("page => page.scrollTop") == 420
    hide_repaint_show("letter")
    assert letter.evaluate("page => page.scrollTop") == 420


@pytest.mark.frontend
def test_memory_browser_picking_the_same_role_again_refreshes_without_losing_the_place(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """The role list doubles as a refresh: the data is fetched again, the reader stays on the page and at the line they were on."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.route("**/api/memory/star_map/**", lambda route: route.fulfill(json=_star_map_payload()))
    mock_page.emulate_media(reduced_motion="reduce")
    mock_page.set_viewport_size({"width": 1240, "height": 700})
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    panel = mock_page.locator("#memory-panel-imprint")
    expect(panel.locator(".starmap-canvas")).to_be_visible(timeout=10_000)
    panel.locator(".starmap-legend-pill").nth(2).click()
    picked = mock_page.locator(SELECTED_MEMORY).inner_text()
    _turn_imprint_page(mock_page, "letter")
    scroller = panel.locator(".imprint-letter-scroll")
    scroller.evaluate("node => { node.scrollTop = 150; }")
    mock_page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
    panel.locator(".imprint-page-letter").evaluate("page => { page.dataset.stale = '1'; }")

    _open_role_list(mock_page)
    with mock_page.expect_response("**/api/memory/overview/**"):
        mock_page.locator("#memory-file-list .cat-btn", has_text="测试猫娘").click()
    expect(panel.locator(".imprint-page-letter:not([data-stale])")).to_be_visible(timeout=10_000)
    mock_page.wait_for_load_state("networkidle")
    expect(panel).to_have_attribute("data-imprint-page", "letter")
    assert scroller.evaluate("node => node.scrollTop") == 150
    _turn_imprint_page(mock_page, "map")
    expect(mock_page.locator(SELECTED_MEMORY)).to_have_text(picked)


@pytest.mark.frontend
def test_memory_browser_imprint_page_on_its_way_out_is_closed_to_the_keyboard(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """While the old page fades, Tab must not walk into it: it is hidden a moment later and would take the focus with it."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.emulate_media(reduced_motion="no-preference")
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    _turn_imprint_page(mock_page, "letter")
    panel = mock_page.locator("#memory-panel-imprint")

    # asked in the page, in the same breath as the turn: the fade has only begun
    closed = """() => Object.fromEntries(Array.from(document.querySelectorAll('#memory-panel-imprint > .imprint-page'))
        .map(page => [page.dataset.imprintPageName, page.inert]))"""
    # ... and turned back in that same breath too, so that the first turn cannot have finished in between
    turning, wait, back = panel.evaluate(
        f"""panel => {{
            const closed = {closed};
            const go = name => panel.querySelector(`[data-imprint-go="${{name}}"]`).click();
            go('map');
            const turning = [panel.classList.contains('is-turning'), closed()];
            const leaving = panel.querySelector('.imprint-page-letter');
            const wait = parseFloat(getComputedStyle(leaving).transitionDuration) * 1000;
            go('letter');
            return [turning, wait, closed()];
        }}"""
    )
    assert turning == [True, {"map": False, "letter": True}]
    assert back == {"map": True, "letter": False}
    # the first turn's time comes and goes: it was called off, nothing turns to the map any more
    assert wait > 0
    mock_page.wait_for_timeout(wait * 2 + 100)
    expect(panel).to_have_attribute("data-imprint-page", "letter")
    assert mock_page.evaluate(closed) == {"map": True, "letter": False}
    expect(panel.locator("#memory-keepsake-export-btn, .imprint-letter-scroll button").first).to_be_visible()


@pytest.mark.frontend
def test_memory_browser_imprint_repaint_gives_the_focus_back(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """A background refresh builds the panel anew: whatever had the focus in it gets it back, or its nearest stand-in does."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.route("**/api/memory/star_map/**", lambda route: route.fulfill(json=_star_map_payload()))
    mock_page.emulate_media(reduced_motion="reduce")
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    panel = mock_page.locator("#memory-panel-imprint")
    expect(panel.locator(".starmap-canvas")).to_be_visible(timeout=10_000)

    def repaint() -> None:
        panel.evaluate("panel => { panel.querySelector('.imprint-page').dataset.stale = '1'; }")
        mock_page.evaluate("() => window.dispatchEvent(new Event('localechange'))")
        expect(panel.locator("[data-stale]")).to_have_count(0)

    # a button of the open row in the list: the row itself, still open, takes it
    action = panel.locator(".cluster-page-item.is-current button:not(.cluster-page-row)").first
    action.focus()
    expect(action).to_be_focused()
    repaint()
    expect(panel.locator(".cluster-page-item.is-current .cluster-page-row")).to_be_focused()
    # something with no name of its own (a legend entry): the word of this page in the switch
    panel.locator(".starmap-legend-pill").nth(1).focus()
    repaint()
    expect(panel.locator('[data-imprint-go="map"]')).to_be_focused()
    # a button with an id: the same button
    _turn_imprint_page(mock_page, "letter")
    note = panel.locator("#memory-generate-note-btn")
    note.focus()
    repaint()
    expect(note).to_be_focused()
    # the focus is somewhere else on the page: a repaint leaves it there
    mock_page.locator("#memory-tab-history").focus()
    repaint()
    expect(mock_page.locator("#memory-tab-history")).to_be_focused()


@pytest.mark.frontend
def test_memory_browser_narrow_bar_keeps_two_rows_and_reads_in_the_order_it_shows(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """However long her name is, it is cut in its own cell; Tab follows what is on screen in both layouts of the bar."""
    _use_classic_layout(mock_page)
    long_name = "这是一个长到一行怎么也放不下只好截断的角色名字" * 2
    _install_ready_memory_browser_routes(
        mock_page, seed_memory_file, recent_files=[f"recent_{long_name}.json"], current_catgirl=long_name,
    )
    mock_page.set_viewport_size({"width": 720, "height": 560})
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    who = mock_page.locator("#memory-role-panel-trigger")
    manage = mock_page.locator("#memory-manage-trigger")
    tabs = mock_page.locator("#memory-view-tabs")
    expect(mock_page.locator("#memory-compact-current-role-name")).to_have_text(long_name, timeout=10_000)

    def middle(locator) -> float:
        box = locator.bounding_box()
        return box["y"] + box["height"] / 2

    def walk(steps: int) -> list:
        who.focus()
        seen = []
        for _ in range(steps):
            mock_page.keyboard.press("Tab")
            seen.append(mock_page.evaluate("() => document.activeElement.id"))
        return seen

    assert abs(middle(who) - middle(manage)) <= 1
    assert tabs.bounding_box()["y"] >= who.bounding_box()["y"] + who.bounding_box()["height"]
    assert who.bounding_box()["x"] + who.bounding_box()["width"] <= manage.bounding_box()["x"]
    assert walk(2) == ["memory-manage-trigger", "memory-tab-imprint"]

    mock_page.set_viewport_size({"width": 1240, "height": 700})
    assert abs(middle(who) - middle(tabs)) <= 4 and abs(middle(who) - middle(manage)) <= 4
    seen = walk(6)
    assert seen[0] == "memory-tab-imprint"
    assert all(step.startswith("memory-tab-") for step in seen[:seen.index("memory-manage-trigger")])


@pytest.mark.frontend
def test_memory_browser_export_icon_stands_still_with_reduced_motion(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """The waiting icon turns for ever: with reduced motion it has to stop, not to turn a thousand times a second."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.goto(f"{running_server}/memory_browser")
    trigger = mock_page.locator("#memory-export-logs-trigger")
    for motion, turning in (("no-preference", True), ("reduce", False)):
        mock_page.emulate_media(reduced_motion=motion)
        name = trigger.evaluate(
            """button => {
                button.dataset.exportState = 'pending';
                return getComputedStyle(button.querySelector('[data-export-icon="pending"]')).animationName;
            }"""
        )
        assert (name != "none") is turning, (motion, name)


@pytest.mark.frontend
def test_memory_browser_imprint_narrow_map_page_stays_where_it_was_read_to(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """In a narrow window the map page scrolls itself: a repaint leaves it, and the fade at its top, as they were; another role starts at the top."""
    _install_ready_memory_browser_routes(
        mock_page, seed_memory_file,
        recent_files=["recent_测试猫娘.json", "recent_备用猫娘.json"], current_catgirl="测试猫娘",
    )
    payload = _star_map_payload()
    mock_page.route("**/api/memory/star_map/**", lambda route: route.fulfill(json=payload))
    mock_page.emulate_media(reduced_motion="reduce")
    mock_page.set_viewport_size({"width": 720, "height": 560})
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    panel = mock_page.locator("#memory-panel-imprint")
    map_page = panel.locator(".imprint-page-map")
    expect(panel.locator(".starmap-canvas")).to_be_visible(timeout=10_000)

    def reading() -> list:
        mock_page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
        return map_page.evaluate("page => [page.scrollTop, page.style.getPropertyValue('--imprint-map-veil')]")

    def repaint() -> None:
        map_page.evaluate("page => { page.dataset.stale = '1'; }")
        mock_page.evaluate("() => window.dispatchEvent(new Event('localechange'))")
        expect(panel.locator(".imprint-page[data-stale]")).to_have_count(0)

    map_page.evaluate("page => { page.scrollTop = 180; }")
    read_to = reading()
    # the fade reaches the lower edge of the switch in the corner: 8 from the top, 36 high
    assert read_to == [180, "44px"]
    repaint()
    assert reading() == read_to

    # repainted while another tab is showing, it is put back when the panel shows again
    mock_page.locator("#memory-tab-history").click()
    expect(panel).to_be_hidden()
    repaint()
    mock_page.locator("#memory-tab-imprint").click()
    expect(map_page).to_be_visible()
    assert reading() == read_to
    # and so it is after a look at the other page
    _turn_imprint_page(mock_page, "letter")
    repaint()
    _turn_imprint_page(mock_page, "map")
    assert reading() == read_to

    # another role does not inherit the place
    _open_role_list(mock_page)
    mock_page.locator("#memory-file-list .cat-btn", has_text="备用猫娘").click()
    expect(mock_page.locator("#memory-compact-current-role-name")).to_have_text("备用猫娘")
    expect(panel.locator(".starmap-canvas")).to_be_visible(timeout=10_000)
    scrolled, fade = reading()
    assert scrolled == 0 and fade in ("", "0px")


@pytest.mark.frontend
def test_memory_browser_star_map_legend_keeps_the_current_cluster_in_sight_through_a_repaint(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """The legend is a new row after every repaint: the current cluster's entry is brought into sight again, the list below stays put."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    payload = _star_map_payload()
    for cluster in payload["clusters"]:
        cluster["label"] = f"名字相当长的一个星团 {cluster['id']} 号"
    mock_page.route("**/api/memory/star_map/**", lambda route: route.fulfill(json=payload))
    mock_page.emulate_media(reduced_motion="reduce")
    mock_page.set_viewport_size({"width": 1280, "height": 460})
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    legend = mock_page.locator("#memory-starmap-host .starmap-legend")
    cluster_list = mock_page.locator("#memory-cluster-page .cluster-page-list")
    expect(legend).to_be_visible(timeout=10_000)
    # go to the last cluster, whose entry is at the far end of the legend
    for _ in range(len(payload["clusters"])):
        if legend.locator("button").last.get_attribute("aria-pressed") == "true":
            break
        mock_page.locator("#memory-cluster-page .cluster-page-next").click()
    current = legend.locator('[aria-pressed="true"]')
    expect(current).to_contain_text("4 号")

    def in_sight() -> bool:
        return legend.evaluate(
            """legend => {
                const style = getComputedStyle(legend);
                const box = legend.getBoundingClientRect();
                const entry = legend.querySelector('[aria-pressed="true"]').getBoundingClientRect();
                return entry.left >= box.left + parseFloat(style.paddingLeft) - 1
                    && entry.right <= box.right - parseFloat(style.paddingRight) + 1;
            }"""
        )

    assert in_sight()
    assert legend.evaluate("legend => legend.scrollLeft") > 0
    cluster_list.evaluate("list => { list.scrollTop = list.scrollHeight; }")
    mock_page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
    read_to = cluster_list.evaluate("list => list.scrollTop")
    assert read_to > 0

    legend.evaluate("legend => { legend.dataset.stale = '1'; }")
    mock_page.evaluate("() => window.dispatchEvent(new Event('localechange'))")
    expect(mock_page.locator("#memory-starmap-host [data-stale]")).to_have_count(0)
    expect(current).to_contain_text("4 号")
    assert in_sight()
    assert cluster_list.evaluate("list => list.scrollTop") == read_to


# Counts what the page's resize observers are watching: window.watchedNodes() lists every node some observer
# still watches (a disconnected observer watches nothing).
RESIZE_OBSERVER_LEDGER = """(() => {
    const Native = window.ResizeObserver;
    const watched = new Map();
    window.ResizeObserver = class extends Native {
        observe(node, ...rest) {
            if (!watched.has(this)) watched.set(this, new Set());
            watched.get(this).add(node);
            return super.observe(node, ...rest);
        }
        unobserve(node) {
            if (watched.has(this)) watched.get(this).delete(node);
            return super.unobserve(node);
        }
        disconnect() {
            watched.delete(this);
            return super.disconnect();
        }
    };
    window.watchedNodes = () => Array.from(watched.values()).flatMap(nodes => Array.from(nodes));
})()"""


@pytest.mark.frontend
def test_memory_browser_imprint_repaints_leave_no_observer_on_a_tree_that_was_taken_down(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """However often the imprint panel is repainted, its resize observers watch the current tree only."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.add_init_script(RESIZE_OBSERVER_LEDGER)
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    panel = mock_page.locator("#memory-panel-imprint")
    expect(panel.locator(".imprint-spread .starmap-canvas")).to_be_visible(timeout=10_000)

    def ledger() -> dict:
        return mock_page.evaluate(
            """
            () => {
                const nodes = window.watchedNodes();
                return {
                    watched: nodes.length,
                    takenDown: nodes.filter(node => !node.isConnected).length,
                    inThePanel: nodes
                        .filter(node => node.isConnected && node.closest('#memory-panel-imprint'))
                        .map(node => node.classList[0])
                        .sort(),
                };
            }
            """
        )

    before = ledger()
    # in the panel: her card (how tall it is), the switch (how wide it is) and the star map's canvas
    assert before["inThePanel"] == ["imprint-her-card", "imprint-switch", "starmap-stage"]
    assert before["takenDown"] == 0
    for _ in range(6):
        panel.evaluate("panel => { panel.firstElementChild.dataset.stale = '1'; }")
        mock_page.evaluate("() => window.dispatchEvent(new Event('localechange'))")
        expect(panel.locator(".starmap-canvas")).to_be_visible()
        expect(panel.locator("[data-stale]")).to_have_count(0)
    assert ledger() == before


# ── The profile tab: a narrow table of contents with the health card under it, and a stage next to it ──

PROFILE = "#memory-panel-profile"
PROFILE_WRITE_ENDPOINTS = (
    "correction/resolve",
    "reflection/review",
    "duplicate/merge",
    "persona/edit",
    "persona/flags",
    "persona/archive",
    "persona/restore_version",
    "fact/edit",
    "fact/archive",
    "directive/add",
    "directive/remove",
)
LONG_OLD_IMPRESSION = "周末一般宅在宿舍，除了取外卖基本不出门，说一周的社交额度在工作日已经用完了"
LONG_NEW_DISCOVERY = "周末偶尔会去图书馆自习，喜欢靠窗的位置，下午阳光好的时候还会顺路去操场走两圈"


def _profile_overview(corrections: int = 1, reflections: int = 1, duplicates: int = 1) -> dict:
    """Build an overview with that many things waiting for confirmation, each told apart by its text.

    Odd-numbered contradictions are long, so two in a row differ in height.
    """
    overview = _build_default_memory_overview()
    memories = overview["memories"]
    correction = memories["pending_corrections"][0]
    memories["pending_corrections"] = [
        dict(
            correction,
            index=i,
            correction_id=f"corr_{i}",
            old_text=LONG_OLD_IMPRESSION if i % 2 else f"平时完全不吃辣 {i}",
            new_text=LONG_NEW_DISCOVERY if i % 2 else f"最近开始尝试微辣川菜 {i}",
        )
        for i in range(corrections)
    ]
    reflection = memories["pending_reflections"][0]
    memories["pending_reflections"] = [
        dict(reflection, id=f"ref_pending_{i}", text=f"猜想 {i}：雨天的时候更喜欢听安静的纯音乐")
        for i in range(reflections)
    ]
    duplicate = memories["near_duplicates"][0]
    memories["near_duplicates"] = [
        dict(duplicate, a_id=f"dup_a_{i}", b_id=f"dup_b_{i}") for i in range(duplicates)
    ]
    overview["imprint"]["stats"]["pending_attention_count"] = corrections + reflections + duplicates
    return overview


def _install_profile_writes(page: Page, overview: dict, calls: list, hold: dict | None = None) -> None:
    """Answer the profile tab's writes the way the backend does.

    Every call is recorded, and the answered thing leaves ``overview`` (the same object the overview route
    serves), so the reload after a write shows the page one step further. While ``hold["on"]`` is true a write
    is parked in ``hold["parked"]`` as a callable instead of being answered.
    """
    memories = overview["memories"]
    groups = memories["groups"]

    def apply(endpoint: str, body: dict) -> None:
        if endpoint == "correction/resolve":
            memories["pending_corrections"] = [
                c for c in memories["pending_corrections"] if c["index"] != body.get("correction_index")
            ]
        elif endpoint == "reflection/review":
            target = body.get("reflection_id")
            if body.get("decision") in ("confirm", "forget"):
                memories["pending_reflections"] = [r for r in memories["pending_reflections"] if r["id"] != target]
            if body.get("decision") == "forget":
                for key in ("about_you", "relationship", "growth"):
                    groups[key] = [m for m in groups[key] if m["id"] != target]
        elif endpoint == "duplicate/merge":
            memories["near_duplicates"] = [
                d for d in memories["near_duplicates"]
                if (d["a_id"], d["b_id"]) != (body.get("keep_id"), body.get("drop_id"))
            ]
        elif endpoint == "persona/archive":
            for key in ("about_you", "relationship", "growth"):
                groups[key] = [m for m in groups[key] if m["id"] != body.get("entry_id")]
            memories["suppressed"] = [m for m in memories["suppressed"] if m["id"] != body.get("entry_id")]
        elif endpoint == "persona/restore_version":
            for key in ("about_you", "relationship", "growth"):
                for entry in groups[key]:
                    if entry["id"] == body.get("entry_id"):
                        entry["text"] = body.get("expected_text")
        elif endpoint == "directive/add":
            memories["directives"].append({"term": body.get("term")})
        elif endpoint == "persona/flags":
            for key in ("about_you", "relationship", "growth"):
                for entry in groups[key]:
                    if entry["id"] == body.get("entry_id"):
                        entry.update({k: body[k] for k in ("user_pinned", "suppress") if k in body})
        elif endpoint == "persona/edit":
            for key in ("about_you", "relationship", "growth"):
                for entry in groups[key]:
                    if entry["id"] == body.get("entry_id"):
                        entry["text"] = body.get("text")
        overview["imprint"]["stats"]["pending_attention_count"] = (
            len(memories["pending_corrections"]) + len(memories["pending_reflections"]) + len(memories["near_duplicates"])
        )

    def handler(endpoint: str):
        def handle(route):
            body = _request_json(route) or {}
            calls.append((endpoint, body))

            def answer():
                apply(endpoint, body)
                route.fulfill(status=200, content_type="application/json", json={"success": True})

            if hold is not None and hold.get("on"):
                hold.setdefault("parked", []).append(answer)
            else:
                answer()

        return handle

    for endpoint in PROFILE_WRITE_ENDPOINTS:
        page.route(f"**/api/memory/{endpoint}", handler(endpoint))


def _wait_until_parked(page: Page, hold: dict, count: int = 1) -> None:
    """Wait until that many writes are being held back by the stub."""
    for _ in range(100):
        if len(hold.get("parked", [])) >= count:
            return
        page.wait_for_timeout(20)
    pytest.fail(f"{count} held writes expected, got {len(hold.get('parked', []))}")


def _freeze_profile_today(page: Page) -> None:
    """Pin the browser's date (timers keep running): dates of the pinned year are shown without the year."""
    page.clock.set_fixed_time("2026-12-11T12:00:00")


def _profile_toc(page: Page, key: str):
    return page.locator(f"{PROFILE} .profile-toc-item[data-profile-toc='{key}']")


def _open_profile_list(page: Page, key: str = "about_you"):
    """Open one category of the list from the table of contents and return its results container."""
    item = _profile_toc(page, key)
    item.click()
    expect(item).to_have_attribute("aria-current", "true")
    return page.locator("#memory-browse-results")


def _expand_profile_row(page: Page, text: str):
    """Expand the list row holding ``text`` and return its list item.

    The item is returned by its key, so it stays the same one while its text is replaced by an edit field.
    """
    found = page.locator("#memory-browse-results .profile-item", has_text=text).first
    key = found.get_attribute("data-entry-key")
    item = page.locator(f'#memory-browse-results .profile-item[data-entry-key="{key}"]')
    if "is-current" not in (item.get_attribute("class") or ""):
        item.locator(".profile-row").click()
    expect(item).to_have_class(re.compile(r"\bis-current\b"))
    return item


def _ask_actions(page: Page):
    return page.locator(f"{PROFILE} .profile-ask-acts")


def _ask_progress(page: Page):
    return page.locator(f"{PROFILE} .profile-progress-text")


def _profile_stage(page: Page):
    return page.locator(f"{PROFILE} .profile-stage")


def _lit_buttons(page: Page) -> list[str]:
    """Texts of the primary buttons that are on screen inside the profile tab."""
    return page.locator(f"{PROFILE} .nk-btn--primary:visible").all_text_contents()


@pytest.mark.frontend
def test_memory_browser_profile_tab_diagnostics_and_search(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    """The tab opens on the first item of its contents; the health card sits under them, the full report and the search on the stage."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    search_queries: list[str] = []

    def handle_search(route):
        payload = _request_json(route) or {}
        search_queries.append(str(payload.get("query") or ""))
        route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "success": True,
                "results": [
                    {
                        "kind": "persona",
                        "id": "prom_1",
                        "entity": "master",
                        "text": "最近改喝燕麦拿铁",
                        "protected": False,
                        "user_pinned": True,
                        "suppress": False,
                        "strength": 3,
                    }
                ],
            },
        )

    mock_page.route("**/api/memory/search/**", handle_search)
    mock_page.set_viewport_size({"width": 1440, "height": 900})
    mock_page.goto(f"{running_server}/memory_browser")
    expect(mock_page.locator("#memory-panel-imprint .imprint-spread")).to_be_visible(timeout=10_000)

    mock_page.locator("#memory-tab-profile").click()
    expect(mock_page.locator("#memory-panel-profile")).to_be_visible()

    # It lands on the first item of the contents; the four categories of the list follow, each with its count.
    stage = _profile_stage(mock_page)
    expect(stage).to_have_attribute("data-stage", "ask")
    expect(_profile_toc(mock_page, "ask")).to_have_attribute("aria-current", "true")
    toc = mock_page.locator(f"{PROFILE} .profile-toc-item")
    expect(toc.locator(".profile-toc-name")).to_have_text(
        ["帮 TA 确认一下", "关于你", "我们的关系与回忆", "因你而成长的 TA", "禁提边界"]
    )
    expect(toc.locator(".profile-toc-count")).to_have_text(["3", "1", "1", "1", "1"])
    expect(mock_page.locator("#memory-browse-section")).to_have_count(0)

    # The health card is open the first time: score, status, one row per dimension, the last 30 days.
    card = mock_page.locator("#memory-health-card")
    expect(card).to_be_visible()
    expect(card).to_have_class(re.compile(r"\bis-open\b"))
    expect(card.locator(".profile-ring-num")).to_have_text("88")
    expect(card.locator(".profile-health-status")).to_have_text("整体很棒，稍作梳理更贴合你")
    expect(card.locator(".profile-health-cheer")).to_contain_text("非常稳健")
    expect(card.locator(".profile-dim")).to_have_count(6)
    expect(card.locator(".profile-dim-find")).to_have_text(["1 处记忆冲突等你确认"])
    # A dot where a dimension has something to look at, a paw where it is steady, nothing in between.
    marks = card.locator(".profile-dim-mark").evaluate_all(
        "nodes => nodes.map(node => node.classList.contains('is-find') ? 'dot' : (node.classList.contains('is-steady') ? 'paw' : ''))"
    )
    assert marks == ["dot", "paw", "paw", "paw", "paw", "paw"]
    expect(card.locator(".profile-flow-cells dd")).to_have_text(["27", "8", "6", "5", "1"])
    expect(card.locator(".profile-flow-cells dt")).to_have_text(["新记下", "形成猜想", "确认", "转为长期记忆", "排除"])
    # Day theme: the ring is the plain primary colour, nothing glows and nothing is red.
    ring = card.locator(".profile-ring-arc").evaluate(
        "node => { const cs = getComputedStyle(node); return [cs.stroke, cs.filter]; }"
    )
    assert ring == ["rgb(64, 197, 241)", "none"]

    # The full report is a page of the stage with a way back; the card is not shown next to it.
    mock_page.locator(".profile-health-slot").get_by_role("button", name="完整诊断").click()
    expect(stage).to_have_attribute("data-stage", "health")
    report = mock_page.locator(f"{PROFILE} .profile-health")
    expect(report.locator(".profile-score-num")).to_have_text("88/100")
    expect(report.locator(".profile-health-title")).to_have_text("整体很棒，稍作梳理更贴合你")
    expect(report.locator(".profile-health-dim")).to_have_count(6)
    expect(report.locator(".profile-health-dim-metric").first).to_have_text("待确认的冲突 1 · 可信度偏低 0 · 持续低分 0")
    expect(report.locator(".profile-find").first).to_have_text("1 处记忆冲突等你确认")
    expect(report.locator(".profile-funnel")).to_contain_text("近 30 天")
    expect(report.get_by_role("button", name="导出诊断报告 (JSON)")).to_be_visible()
    expect(mock_page.locator("#memory-dev-tools-box")).to_have_count(0)
    expect(card).to_have_count(0)
    expect(mock_page.locator(f"{PROFILE} .profile-toc-item[aria-current='true']")).to_have_count(0)
    back = report.get_by_role("button", name="帮 TA 确认一下")
    expect(back).to_be_focused()
    back.click()
    expect(stage).to_have_attribute("data-stage", "ask")
    expect(mock_page.locator(".profile-health-slot").get_by_role("button", name="完整诊断")).to_be_focused()

    # Keyword search sits on top of the list; it replaces the rows of the chosen category, and clearing brings them back
    results = _open_profile_list(mock_page, "relationship")
    section = mock_page.locator("#memory-browse-section")
    chip = _profile_toc(mock_page, "relationship")
    expect(mock_page.locator("#memory-health-card")).to_be_visible()
    expect(section.locator(".profile-head-title")).to_have_text("我们的关系与回忆")
    expect(section.locator(".profile-head-note")).to_have_text("测试猫娘 记下了 1 条")
    expect(results).to_contain_text("约定每周五晚上一起看电影")
    search_input = section.get_by_role("searchbox")
    search_input.fill("燕麦拿铁")
    search_input.press("Enter")
    expect(results).to_contain_text("最近改喝燕麦拿铁", timeout=5_000)
    expect(section.locator(".profile-head-title")).to_have_text("搜索结果 (1)")
    expect(results).not_to_contain_text("约定每周五晚上一起看电影")
    expect(chip).not_to_have_attribute("aria-current", "true")
    assert search_queries == ["燕麦拿铁"]
    # The magnifier inside the field submits as well
    section.get_by_role("button", name="搜索", exact=True).click()
    expect(results).to_contain_text("最近改喝燕麦拿铁", timeout=5_000)
    assert search_queries == ["燕麦拿铁"] * 2
    section.get_by_role("button", name="清空", exact=True).click()
    expect(search_input).to_be_focused()
    expect(search_input).to_have_value("")
    expect(chip).to_have_attribute("aria-current", "true")
    expect(results).to_contain_text("约定每周五晚上一起看电影")

    # A row shows nothing to press until it is opened; then every action is there, none tucked into a menu
    row = results.locator(".profile-item").first
    expect(row.get_by_role("button")).to_have_count(1)
    row = _expand_profile_row(mock_page, "约定每周五晚上一起看电影")
    for name in ("修改", "牢记", "最近别提", "为什么这么记？", "遗忘"):
        expect(row.get_by_role("button", name=name, exact=True)).to_be_visible()
    expect(row.get_by_role("button", name="更多操作")).to_have_count(0)
    assert _lit_buttons(mock_page) == []

    # Coming in again from the nudge on the imprint tab it is back on the first item, with focus on what is asked.
    mock_page.locator("#memory-tab-imprint").click()
    mock_page.locator(".imprint-attention-banner").get_by_role("button", name="去看看").click()
    expect(stage).to_have_attribute("data-stage", "ask")
    expect(_profile_toc(mock_page, "ask")).to_have_attribute("aria-current", "true")
    expect(mock_page.locator("#memory-attention-title")).to_be_focused()


@pytest.mark.frontend
@pytest.mark.parametrize("width,height", [(1280, 720), (1440, 900)])
def test_memory_browser_orbit_question_and_actions_share_the_scroll(
    mock_page: Page, running_server: str, seed_memory_file: Path, width: int, height: int,
):
    overview = _profile_overview(corrections=2, reflections=1, duplicates=0)
    _install_ready_memory_browser_routes(mock_page, seed_memory_file, overview_data=overview)
    mock_page.set_viewport_size({"width": width, "height": height})
    mock_page.goto(f"{running_server}/memory_browser?tab=profile")
    expect(mock_page.locator(".memory-wave")).to_be_visible()
    expect(mock_page.locator(".profile-ask-text").first).to_be_in_viewport()
    question = mock_page.locator(".profile-ask-item")
    assert question.evaluate("n => n.clientHeight > 0 && n.scrollHeight <= n.clientHeight + 1")
    _ask_actions(mock_page).get_by_role("button").first.click(trial=True)
    assert mock_page.locator(".container-content").evaluate("n => n.scrollHeight <= n.clientHeight")

    stage = _profile_stage(mock_page)
    offset = stage.evaluate("n => { n.scrollTop = n.scrollHeight; return n.scrollTop; }")
    assert offset > 0
    previous = question.element_handle()
    mock_page.evaluate("() => window.nekoMemoryImprint.refresh()")
    previous.wait_for_element_state("hidden", timeout=5000)
    assert stage.evaluate("n => n.scrollTop") == pytest.approx(offset, abs=1)
    mock_page.locator(".profile-next-row").first.click()
    expect(mock_page.locator(".profile-ask-text").first).to_be_in_viewport()
    assert stage.evaluate("n => n.scrollTop") == 0


def _assert_centers_reachable(controls):
    """Check the initial hit targets before Playwright can scroll them into view."""
    expect(controls.first).to_be_visible()
    assert controls.evaluate_all("""nodes => nodes.every(node => {
        const box = node.getBoundingClientRect();
        return node.contains(document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2));
    })""")


@pytest.mark.frontend
@pytest.mark.parametrize("width,height", [(1080, 650), (1280, 720), (1440, 900), (1920, 1080)])
def test_memory_browser_orbit_guess_edit_reveals_actions(
    mock_page: Page, running_server: str, seed_memory_file: Path, width: int, height: int,
):
    overview = _profile_overview(corrections=0, reflections=1, duplicates=0)
    _install_ready_memory_browser_routes(mock_page, seed_memory_file, overview_data=overview)
    mock_page.set_viewport_size({"width": width, "height": height})
    mock_page.goto(f"{running_server}/memory_browser?tab=profile")
    acts = _ask_actions(mock_page)
    acts.get_by_role("button", name="不太对，改一下").click()
    editor = _profile_stage(mock_page).locator(".profile-merge textarea")
    expect(editor).to_be_focused()
    expect(editor).to_be_in_viewport(ratio=0.99)
    expect(acts.get_by_role("button")).to_have_text(["保存并确认", "取消", "遗忘"])
    _assert_centers_reachable(acts.get_by_role("button"))
    # A clickable button can still be partly hidden by the scroll mask.
    clearance = acts.evaluate("""actions => {
        const stage = actions.closest('.profile-stage');
        const edge = parseFloat(getComputedStyle(stage).getPropertyValue('--orbit-edge')) || 0;
        return stage.getBoundingClientRect().bottom - actions.getBoundingClientRect().bottom - edge;
    }""")
    assert clearance >= -1


@pytest.mark.frontend
@pytest.mark.parametrize("width,height", [(1280, 720), (1440, 900)])
def test_memory_browser_orbit_keeps_its_place_during_overview_errors(
    mock_page: Page, running_server: str, seed_memory_file: Path, width: int, height: int,
):
    mock_page.set_viewport_size({"width": width, "height": height})
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    waiting = []
    mock_page.route("**/api/memory/overview/**", lambda route: waiting.append(route))
    mock_page.goto(f"{running_server}/memory_browser")
    _wait_until(mock_page, lambda: waiting)
    wave = mock_page.locator(".memory-wave")
    expect(wave).to_be_visible()
    box = wave.bounding_box()
    waiting.pop().fulfill(status=503, json={"success": False})
    note = mock_page.locator("#memory-panel-imprint > .memory-stage-note")
    _assert_centers_reachable(note.get_by_role("button", name="重试"))
    rect = note.bounding_box()
    assert rect["x"] + rect["width"] / 2 == pytest.approx(box["x"] + box["width"] / 2, abs=1)
    assert rect["y"] + rect["height"] / 2 == pytest.approx(box["y"] + box["height"] / 2, abs=1)
    assert wave.bounding_box() == box
    mock_page.evaluate("document.documentElement.setAttribute('data-theme', 'dark')")
    expect(wave).to_be_hidden()
    mock_page.evaluate("document.documentElement.removeAttribute('data-theme')")
    expect(wave).to_be_visible()


@pytest.mark.frontend
@pytest.mark.parametrize("width,height", [(1280, 720), (1440, 900)])
def test_memory_browser_orbit_tabs_and_toast_width(
    mock_page: Page, running_server: str, seed_memory_file: Path, width: int, height: int,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.set_viewport_size({"width": width, "height": height})
    mock_page.goto(f"{running_server}/memory_browser")
    switch = mock_page.locator(IMPRINT_SWITCH)
    expect(switch).to_be_visible()
    before = switch.bounding_box()
    _turn_imprint_page(mock_page, "letter")
    assert switch.bounding_box() == before
    expect(mock_page.locator(".memory-orbit-companion .imprint-her-card")).to_be_visible()
    mock_page.route("**/api/memory/overview/**", lambda route: route.fulfill(status=503, json={"success": False}))
    mock_page.evaluate("() => window.nekoMemoryImprint.refresh()")
    for tab in ("profile", "recent"):
        mock_page.locator(f"#memory-tab-{tab}").click()
        panel = mock_page.locator(f"#memory-panel-{tab}")
        expect(panel).to_be_visible()
        slot = panel.locator(f"#memory-{tab}-toast-slot")
        assert slot.evaluate("n => getComputedStyle(n).insetInline") == "0px"
        buttons = panel.locator(".orbit-profile-switch button, .recent-orbit-switch button")
        expect(buttons).to_have_count(2)
        _assert_centers_reachable(slot.get_by_role("button", name="重试"))
        _assert_centers_reachable(buttons)
        toast = slot.bounding_box()
        assert toast["y"] + toast["height"] <= buttons.first.bounding_box()["y"]


@pytest.mark.frontend
@pytest.mark.parametrize("width,height", [(1080, 650), (1280, 720), (1440, 900), (1920, 1080)])
def test_orbit_profile_list_retry_clears_health_card(
    mock_page: Page, running_server: str, seed_memory_file: Path, width: int, height: int,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file, overview_data=_profile_overview())
    mock_page.set_viewport_size({"width": width, "height": height})
    mock_page.goto(f"{running_server}/memory_browser?tab=profile")
    _open_profile_list(mock_page)
    health = mock_page.locator(".profile-health-slot")
    expect(health).to_be_visible()
    mock_page.route("**/api/memory/overview/**", lambda route: route.fulfill(status=503, json={"success": False}))
    mock_page.evaluate("() => window.nekoMemoryImprint.refresh()")
    slot = mock_page.locator("#memory-profile-toast-slot")
    _assert_centers_reachable(slot.get_by_role("button", name="重试"))
    _assert_centers_reachable(health.get_by_role("button", name="完整诊断"))
    toast = slot.bounding_box()
    assert toast["y"] + toast["height"] <= health.bounding_box()["y"]


@pytest.mark.frontend
@pytest.mark.parametrize("width,height", [(1080, 650), (1280, 720), (1440, 900), (1920, 1080)])
@pytest.mark.parametrize("older,repeats", [(False, 24), (True, 4), (True, 24)])
def test_orbit_long_memo_keeps_actions_visible(
    mock_page: Page, running_server: str, seed_memory_file: Path, width: int, height: int,
    older: bool, repeats: int,
):
    mock_page.set_viewport_size({"width": width, "height": height})
    memo = "我们约好周末一起去看电影。" * repeats
    content = "今天一起散步。" * 16 + "\n\n---\n\n" + memo if older else memo
    rows = [{"type": "system", "data": {"content": "先前对话的备忘录: " + content}}]
    _open_recent_talk(mock_page, running_server, seed_memory_file, rows)
    box = _edit_memo(mock_page, older=older)
    actions = mock_page.locator(".recent-note-edit .recent-edit-acts")
    _assert_centers_reachable(actions.get_by_role("button"))
    mock_page.keyboard.insert_text("好")
    expect(box).to_have_value(memo + "好")
    _settle_animations(mock_page.locator("#memory-save-bar"))
    expect(actions.get_by_role("button")).to_have_text(["改好了", "取消"])
    _assert_centers_reachable(actions.get_by_role("button"))
    mock_page.keyboard.insert_text("呀")
    expect(box).to_have_value(memo + "好呀")
    expect(box).to_be_in_viewport(ratio=0.99)
    # Chromium reveals the caret, leaving the bottom padding and part of the leading below it.
    assert box.evaluate("""n => {
        const style = getComputedStyle(n);
        const leading = parseFloat(style.lineHeight) - parseFloat(style.fontSize);
        return n.scrollHeight - n.clientHeight - n.scrollTop <= parseFloat(style.paddingBottom) + leading / 2 + 1;
    }""")


@pytest.mark.frontend
def test_recent_memo_keeps_closing_punctuation(mock_page: Page, running_server: str, seed_memory_file: Path):
    lead = "我们约好周末一起去看电影" * 4
    sentences = [lead + end for end in ("。”", "！」", "？）", "？)")]
    sentences.extend([lead + "。", '"' + lead + '。"', "'Let's go！" + lead + "！'", "她笑着说。" + lead + "。"])
    sentences.extend(["James' 的建议。'" + lead + "。'", "尾段提到 'James'。" + lead + "。", "'" + lead + "。'"])
    sentences.extend(["真的吗！？" + "”" * 40000, "尾段"])
    rows = [{"type": "system", "data": {"content": "先前对话的备忘录: " + "".join(sentences)}}]
    _open_recent_talk(mock_page, running_server, seed_memory_file, rows)
    _recent_view(mock_page, memo=True)
    expect(mock_page.locator(".recent-note-paragraph")).to_have_text(sentences)


@pytest.mark.frontend
@pytest.mark.parametrize("before_move", [True, False])
def test_orbit_days_respect_live_motion_preference(
    mock_page: Page, running_server: str, seed_memory_file: Path, before_move: bool,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.emulate_media(reduced_motion="no-preference")
    mock_page.goto(f"{running_server}/memory_browser")
    days = mock_page.locator(".memory-orbit-companion [data-days]")
    expect(days).to_have_text("42")
    if before_move:
        mock_page.emulate_media(reduced_motion="reduce")
    value = days.evaluate("""node => {
        document.dispatchEvent(new PointerEvent('pointermove'));
        return node.textContent;
    }""")
    if before_move:
        assert value == "42"
    else:
        assert value == "0"
        mock_page.emulate_media(reduced_motion="reduce")
        expect(days).to_have_text("42", timeout=800)


@pytest.mark.frontend
def test_orbit_counter_restarts_for_a_different_character(mock_page: Page, running_server: str, seed_memory_file: Path):
    _install_ready_memory_browser_routes(
        mock_page, seed_memory_file, recent_files=["recent_测试猫娘.json", "recent_另一位.json"], current_catgirl="测试猫娘",
    )
    mock_page.emulate_media(reduced_motion="no-preference")
    mock_page.goto(f"{running_server}/memory_browser?tab=profile")
    counter = mock_page.locator('.memory-orbit-companion [data-count-tab="profile"] > span')
    expect(counter).to_have_text("27")
    _open_role_list(mock_page)
    # Record the replacement counter in the page; the test runner may pause for the entire animation.
    counts = counter.evaluate_handle("""previous => {
        const host = previous.closest('.memory-orbit-companion');
        const values = [];
        const observer = new MutationObserver(() => {
            const current = host.querySelector('[data-count-tab="profile"] > span');
            if (!current || current === previous) return;
            values.push(Number(current.textContent));
            if (current.textContent === '27') observer.disconnect();
        });
        observer.observe(host, { childList: true, subtree: true, characterData: true });
        return values;
    }""")
    mock_page.locator("#memory-file-list .cat-btn", has_text="另一位").click()
    expect(mock_page.locator("#memory-compact-current-role-name")).to_have_text("另一位")
    mock_page.wait_for_function("values => values.at(-1) === 27", arg=counts, timeout=5000)
    assert any(0 <= value < 27 for value in counts.json_value())
    expect(counter).to_have_text("27")


@pytest.mark.frontend
def test_memory_browser_orbit_retry_and_counter(mock_page: Page, running_server: str, seed_memory_file: Path):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.set_viewport_size({"width": 1280, "height": 720})
    mock_page.emulate_media(reduced_motion="no-preference")
    mock_page.goto(f"{running_server}/memory_browser")
    days = mock_page.locator(".memory-orbit-companion [data-days]")
    expect(days).to_have_text("42", timeout=10000)
    _turn_imprint_page(mock_page, "letter")
    mock_page.route("**/api/memory/overview/**", lambda route: route.fulfill(status=503, json={"success": False}), times=1)
    mock_page.evaluate("() => window.nekoMemoryImprint.refresh()")
    retry = mock_page.locator("#memory-imprint-toast-slot").get_by_role("button", name="重试")
    with mock_page.expect_response("**/api/memory/overview/**"):
        retry.click(timeout=5000)
    expect(retry).to_have_count(0)
    expect(days).to_have_text("42")


@pytest.mark.frontend
def test_memory_browser_profile_asks_one_thing_at_a_time(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """One thing on the stage at a time: its own lit button, a skip to the back of the queue, and the next one swapped in without a flash."""
    overview = _profile_overview(corrections=2, reflections=3, duplicates=1)
    calls: list[tuple[str, dict]] = []
    hold = {"on": False, "parked": []}
    _install_ready_memory_browser_routes(mock_page, seed_memory_file, overview_data=overview)
    _install_profile_writes(mock_page, overview, calls, hold)
    _freeze_profile_today(mock_page)
    mock_page.set_viewport_size({"width": 1440, "height": 900})
    mock_page.goto(f"{running_server}/memory_browser?tab=profile")

    stage = _profile_stage(mock_page)
    title = mock_page.locator("#memory-attention-title")
    progress = _ask_progress(mock_page)
    marks = mock_page.locator(f"{PROFILE} .profile-ask-head .profile-progress-marks > i")
    next_rows = mock_page.locator(f"{PROFILE} .profile-next-row")
    acts = _ask_actions(mock_page)

    def mark_states() -> list[str]:
        return marks.evaluate_all(
            "nodes => nodes.map(n => n.classList.contains('is-done') ? 'done' : (n.classList.contains('is-now') ? 'now' : 'later'))"
        )

    # It opens on the first thing, and only that one is on the stage.
    expect(stage).to_have_attribute("data-stage", "ask", timeout=10_000)
    expect(_profile_toc(mock_page, "ask")).to_have_attribute("aria-current", "true")
    expect(_profile_toc(mock_page, "ask").locator(".profile-toc-count")).to_have_text("6")
    expect(mock_page.locator(f"{PROFILE} .profile-ask-item")).to_have_count(1)
    expect(title).to_have_text("发现矛盾记忆")
    expect(mock_page.locator(f"{PROFILE} .profile-ask-when")).to_have_text("11月20日发现")
    expect(progress).to_have_text("第 1 件，共 6 件")
    assert mark_states() == ["now", "later", "later", "later", "later", "later"]
    expect(mock_page.locator(f"{PROFILE} .profile-ask-text")).to_have_text(["平时完全不吃辣 0", "最近开始尝试微辣川菜 0"])
    # Her words are in her handwriting and can be selected; short ones are set a size larger.
    voice = mock_page.locator(f"{PROFILE} .profile-ask-text").first.evaluate(
        "node => { const cs = getComputedStyle(node); return [cs.fontFamily.includes('Neko Voice Hand'), cs.fontSize, cs.userSelect]; }"
    )
    assert voice == [True, "30px", "text"]
    merge_box = mock_page.locator(f"{PROFILE} .profile-merge textarea")
    expect(merge_box).to_have_value("最近开始尝试微辣川菜 0")
    expect(mock_page.locator(f"{PROFILE} .profile-merge-head")).to_have_text("TA 以后这样记可以直接改")
    # The contradiction keeps its three answers, and "take the new one" is the one lit button of the screen.
    expect(acts.get_by_role("button")).to_have_text(["按新的更新", "保留原来的", "按编辑框合并"])
    assert _lit_buttons(mock_page) == ["按新的更新"]
    # What comes next: at most three rows, the rest as a number.
    expect(mock_page.locator(f"{PROFILE} .profile-next-cap")).to_have_text("接下来还有 2 件")
    expect(next_rows.locator(".profile-next-kind")).to_have_text(["发现矛盾记忆", "TA 的近期猜想", "TA 的近期猜想"])
    expect(next_rows.locator(".profile-next-text").first).to_have_text(LONG_NEW_DISCOVERY)

    # Skip: this one goes to the back of the queue, nothing is written, the count stays.
    mock_page.locator(f"{PROFILE} .profile-skip").click()
    expect(mock_page.locator(f"{PROFILE} .profile-ask-text").first).to_have_text(LONG_OLD_IMPRESSION)
    expect(mock_page.locator(f"{PROFILE} .profile-ask-text").first).to_have_css("font-size", "22px")
    expect(progress).to_have_text("第 1 件，共 6 件")
    expect(title).to_be_focused()
    assert calls == []
    # Picking a row of "next" brings that one up first; the one that was on the stage follows it.
    next_rows.nth(1).click()
    expect(title).to_have_text("TA 的近期猜想")
    expect(mock_page.locator(f"{PROFILE} .profile-ask-text")).to_have_text(["猜想 1：雨天的时候更喜欢听安静的纯音乐"])
    expect(mock_page.locator(f"{PROFILE} .profile-ask-when")).to_have_text("11月19日的猜想")
    expect(next_rows.locator(".profile-next-text").first).to_have_text(LONG_NEW_DISCOVERY)
    # A guess: "that's right" is lit, "not quite" and "forget" are next to it.
    expect(acts.get_by_role("button")).to_have_text(["确实如此", "不太对，改一下", "遗忘"])
    assert _lit_buttons(mock_page) == ["确实如此"]

    # "Not quite" turns into a field with save and cancel, in place.
    acts.get_by_role("button", name="不太对，改一下").click()
    edit_box = mock_page.locator(f"{PROFILE} .profile-merge textarea")
    expect(edit_box).to_be_focused()
    expect(edit_box).to_have_value("猜想 1：雨天的时候更喜欢听安静的纯音乐")
    expect(acts.get_by_role("button")).to_have_text(["保存并确认", "取消", "遗忘"])
    assert _lit_buttons(mock_page) == ["保存并确认"]
    acts.get_by_role("button", name="取消", exact=True).click()
    expect(mock_page.locator(f"{PROFILE} .profile-merge")).to_have_count(0)
    expect(acts.get_by_role("button", name="不太对，改一下")).to_be_focused()
    acts.get_by_role("button", name="不太对，改一下").click()
    edit_box.fill("下雨天更想听钢琴曲")

    # The moment after a click, with the write still on its way: the pressed button stays as it is, the others are off.
    mock_page.evaluate(
        """() => {
            const mark = selector => document.querySelectorAll('#memory-panel-profile ' + selector)
                .forEach(node => { node.dataset.kept = 'yes'; });
            ['.profile-shell', '.profile-stage', '.profile-toc-item', '.profile-face', '.profile-health-slot'].forEach(mark);
            const stage = document.querySelector('#memory-panel-profile .profile-stage');
            // The class is put on and taken off within one task, so it only shows as the old value of a record.
            window.__stageArrivals = 0;
            new MutationObserver(records => records.forEach(record => {
                if ((record.oldValue || '').includes('is-arriving')) window.__stageArrivals += 1;
            })).observe(stage, { attributes: true, attributeFilter: ['class'], attributeOldValue: true });
        }"""
    )
    measure = """() => ['.profile-ask-head', '.profile-ask-kind', '.profile-toc', '#memory-health-card']
        .map(selector => {
            const node = document.querySelector('#memory-panel-profile ' + selector);
            const stage = node.closest('.profile-stage');
            return Math.round(node.getBoundingClientRect().top + (stage ? stage.scrollTop : 0));
        })"""
    tops_before = mock_page.evaluate(measure)
    hold["on"] = True
    acts.get_by_role("button", name="保存并确认").click()
    expect(acts.get_by_role("button", name="保存并确认")).to_have_attribute("aria-busy", "true")
    expect(acts.get_by_role("button", name="保存并确认")).to_be_enabled()
    expect(acts.get_by_role("button", name="取消", exact=True)).to_be_disabled()
    expect(acts.get_by_role("button", name="遗忘", exact=True)).to_be_disabled()
    expect(mock_page.locator(f"{PROFILE} .profile-skip")).to_have_count(0)
    expect(next_rows.first).to_be_disabled()
    expect(edit_box).to_have_value("下雨天更想听钢琴曲")
    assert _lit_buttons(mock_page) == ["保存并确认"]
    assert mark_states()[0] == "now"
    # A second press while it is on its way does not send it twice.
    acts.get_by_role("button", name="保存并确认").click()
    assert [ep for ep, _ in calls] == ["reflection/review"]
    assert calls[0][1] == {
        "character_name": "测试猫娘",
        "reflection_id": "ref_pending_1",
        "decision": "confirm",
        "edited_text": "下雨天更想听钢琴曲",
    }

    # Answered: a paw in the progress, the usual toast, and the next one swapped in. The skeleton of the tab is
    # the same nodes as before, nothing fades in, and the head of the stage has not moved.
    hold["on"] = False
    hold["parked"].pop()()
    expect(progress).to_have_text("第 2 件，共 6 件")
    assert mark_states() == ["done", "now", "later", "later", "later", "later"]
    expect(title).to_have_text("发现矛盾记忆")
    expect(title).to_be_focused()
    expect(mock_page.locator(f"{PROFILE} .profile-ask-text").first).to_have_text(LONG_OLD_IMPRESSION)
    expect(mock_page.locator("#memory-profile-toast-slot .memory-profile-toast")).to_have_text("已确认这条印象")
    expect(mock_page.locator("#memory-profile-tab-badge")).to_have_text("5")
    expect(_profile_toc(mock_page, "ask").locator(".profile-toc-count")).to_have_text("5")
    kept = mock_page.evaluate(
        """() => ['.profile-shell', '.profile-stage', '.profile-toc-item', '.profile-face', '.profile-health-slot']
            .map(selector => [...document.querySelectorAll('#memory-panel-profile ' + selector)]
                .map(node => node.dataset.kept || 'new'))"""
    )
    assert kept == [["yes"], ["yes"], ["yes"] * 5, ["yes"], ["yes"]]
    assert mock_page.evaluate("window.__stageArrivals") == 0
    # Compare layout positions independently of the previous question's reading offset.
    assert stage.evaluate("n => n.scrollTop") == 0
    assert mock_page.evaluate(measure) == tops_before
    queue = mock_page.locator(f"{PROFILE} .profile-next").bounding_box()
    assert queue["y"] >= acts.bounding_box()["y"] + acts.bounding_box()["height"] - 1
    assert mock_page.evaluate("getComputedStyle(document.querySelector('#memory-panel-profile .profile-stage')).opacity") == "1"
    # Changing the page of the stage from the contents is the one thing that fades in.
    _profile_toc(mock_page, "about_you").click()
    expect(stage).to_have_attribute("data-stage", "list:about_you")
    assert mock_page.evaluate("window.__stageArrivals") == 1
    _profile_toc(mock_page, "ask").click()
    expect(progress).to_have_text("第 2 件，共 6 件")

    # The rest, each with its own lit button. The one skipped at the start comes last.
    acts.get_by_role("button", name="保留原来的").click()
    expect(progress).to_have_text("第 3 件，共 6 件")
    expect(mock_page.locator("#memory-profile-toast-slot .memory-profile-toast")).to_have_text("已保留原印象")
    for index in (4, 5):
        assert _lit_buttons(mock_page) == ["确实如此"]
        acts.get_by_role("button", name="确实如此").click()
        expect(progress).to_have_text(f"第 {index} 件，共 6 件")
    expect(title).to_have_text("高度相似记忆")
    expect(acts.get_by_role("button")).to_have_text(["合并为一条"])
    assert _lit_buttons(mock_page) == ["合并为一条"]
    expect(mock_page.locator(f"{PROFILE} .profile-merge textarea")).to_have_value("现在早上更喜欢燕麦拿铁")
    expect(mock_page.locator(f"{PROFILE} .profile-next-cap")).to_have_text("接下来")
    acts.get_by_role("button", name="合并为一条").click()
    expect(progress).to_have_text("第 6 件，共 6 件")
    expect(mock_page.locator(f"{PROFILE} .profile-ask-text").first).to_have_text("平时完全不吃辣 0")
    expect(mock_page.locator(f"{PROFILE} .profile-next-cap")).to_have_text("这是最后一件")
    expect(next_rows).to_have_count(0)
    # With one thing left there is nowhere to skip to.
    expect(mock_page.locator(f"{PROFILE} .profile-skip")).to_have_count(0)
    merge_box.fill("能吃一点微辣")
    acts.get_by_role("button", name="按编辑框合并").click()

    # All answered: the stage says so, with the three counts and what she remembers best under it.
    expect(stage).to_have_attribute("data-stage", "clear")
    expect(title).to_have_text("6 件都确认好了")
    expect(mock_page.locator(f"{PROFILE} .profile-clear-paws > i")).to_have_count(6)
    expect(mock_page.locator(f"{PROFILE} .profile-clear-say .nk-bubble")).to_have_text("谢谢你，这下我记得更准了")
    expect(_profile_toc(mock_page, "ask").locator(".profile-toc-count")).to_have_class(re.compile(r"\bis-paw\b"))
    expect(mock_page.locator("#memory-profile-tab-badge")).to_be_hidden()
    assert _lit_buttons(mock_page) == []
    assert [(ep, body.get("action") or body.get("decision") or "merge") for ep, body in calls] == [
        ("reflection/review", "confirm"),
        ("correction/resolve", "keep_old"),
        ("reflection/review", "confirm"),
        ("reflection/review", "confirm"),
        ("duplicate/merge", "merge"),
        ("correction/resolve", "merge"),
    ]
    assert calls[-1][1]["merged_text"] == "能吃一点微辣"
    assert calls[-2][1]["keep_id"] == "dup_a_0" and calls[-2][1]["drop_id"] == "dup_b_0"

    # Coming back to the tab later it is the plain "nothing is waiting" screen.
    mock_page.locator("#memory-tab-recent").click()
    mock_page.locator("#memory-tab-profile").click()
    expect(title).to_have_text("没有等你确认的事")
    expect(mock_page.locator(f"{PROFILE} .profile-clear-paws")).to_have_count(0)


@pytest.mark.frontend
def test_memory_browser_profile_with_nothing_to_confirm_shows_what_she_keeps(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """With nothing waiting the tab still opens on its first item: a title, her line, the counts that exist, and her firmest memories."""
    overview = _profile_overview(corrections=0, reflections=0, duplicates=0)
    overview["memories"]["groups"]["relationship"][0]["user_pinned"] = True
    del overview["imprint"]["stats"]["confirmed_reflections_count"]
    _install_ready_memory_browser_routes(mock_page, seed_memory_file, overview_data=overview)
    mock_page.set_viewport_size({"width": 1440, "height": 900})
    mock_page.goto(f"{running_server}/memory_browser?tab=profile")

    stage = _profile_stage(mock_page)
    expect(stage).to_have_attribute("data-stage", "clear", timeout=10_000)
    expect(_profile_toc(mock_page, "ask")).to_have_attribute("aria-current", "true")
    expect(_profile_toc(mock_page, "ask").locator(".profile-toc-count")).to_have_class(re.compile(r"\bis-paw\b"))
    expect(mock_page.locator("#memory-attention-title")).to_have_text("没有等你确认的事")
    expect(mock_page.locator(f"{PROFILE} .profile-clear-say .nk-bubble")).to_have_text("现在没有拿不准的事啦，想起什么再告诉我")
    # A count the data does not carry is left out, not made up.
    expect(mock_page.locator(f"{PROFILE} .profile-figure")).to_have_text(["9刻进心里的了解", "2已牢记"])
    keepsake = mock_page.locator(f"{PROFILE} .profile-keepsake")
    expect(keepsake.locator(".profile-keepsake-cap > h3")).to_have_text("TA 记得最牢的")
    # Pinned ones first, then the ones with three stars; at most four.
    expect(keepsake.locator(".profile-row-text")).to_have_text(
        ["最近改喝燕麦拿铁", "约定每周五晚上一起看电影", "学会了在主人加班后先递热茶安慰"]
    )
    expect(_profile_toc(mock_page, "about_you").locator(".profile-toc-count")).to_have_text("1")
    see_all = keepsake.get_by_role("button", name="看「关于你」全部 1 条")
    expect(see_all).to_be_visible()
    # it says which of the four kinds it opens, on one line at the right end in every language
    for language in ("zh-TW", "en", "ja", "ko", "ru", "es", "pt", "zh-CN"):
        mock_page.evaluate("language => window.i18next.changeLanguage(language)", language)
        more = keepsake.locator(".profile-more")
        expect(more).to_contain_text(mock_page.evaluate("window.i18next.t('memory.groupAboutYou')"))
        assert more.evaluate("""node => {
            const box = node.getBoundingClientRect();
            const row = node.parentElement.getBoundingClientRect();
            return node.scrollWidth <= node.clientWidth + 1 && box.height <= 34 && box.right <= row.right + 1;
        }"""), language
    assert _lit_buttons(mock_page) == []

    # A row there opens that memory in its own category of the list.
    keepsake.locator(".profile-row", has_text="约定每周五晚上一起看电影").click()
    expect(stage).to_have_attribute("data-stage", "list:relationship")
    expect(_profile_toc(mock_page, "relationship")).to_have_attribute("aria-current", "true")
    opened = mock_page.locator("#memory-browse-results .profile-item.is-current")
    expect(opened).to_contain_text("约定每周五晚上一起看电影")
    expect(opened.get_by_role("button", name="取消牢记")).to_be_visible()
    _profile_toc(mock_page, "ask").click()
    see_all.click()
    expect(stage).to_have_attribute("data-stage", "list:about_you")


@pytest.mark.frontend
def test_memory_browser_profile_forget_asks_first(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """Forgetting asks in place before anything is sent: on a list row, on a guess and on a related memory."""
    overview = _profile_overview(corrections=0, reflections=1, duplicates=0)
    calls: list[tuple[str, dict]] = []
    _install_ready_memory_browser_routes(mock_page, seed_memory_file, overview_data=overview)
    _install_profile_writes(mock_page, overview, calls)
    mock_page.route("**/api/memory/related/**", lambda route: route.fulfill(json={
        "success": True,
        "related": [
            {"kind": "fact", "id": "fact_old_coffee", "entity": "master", "text": "之前常喝冰美式提神"},
            {"kind": "persona", "id": "rel_1", "entity": "relationship", "text": "约定每周五晚上一起看电影"},
        ],
    }))
    mock_page.set_viewport_size({"width": 1440, "height": 900})
    mock_page.goto(f"{running_server}/memory_browser?tab=profile")

    # A guess on the stage: the row of answers turns into one sentence, cancel and confirm.
    acts = _ask_actions(mock_page)
    expect(acts.get_by_role("button", name="遗忘", exact=True)).to_be_visible(timeout=10_000)
    acts.get_by_role("button", name="遗忘", exact=True).click()
    expect(acts.locator(".profile-warn")).to_have_text("遗忘后，测试猫娘 不会再记得这件事")
    expect(acts.get_by_role("button")).to_have_text(["取消", "确认遗忘"])
    expect(acts.get_by_role("button", name="取消", exact=True)).to_be_focused()
    assert calls == []
    mock_page.keyboard.press("Escape")
    expect(acts.get_by_role("button")).to_have_text(["确实如此", "不太对，改一下", "遗忘"])
    expect(acts.get_by_role("button", name="遗忘", exact=True)).to_be_focused()
    acts.get_by_role("button", name="遗忘", exact=True).click()
    acts.get_by_role("button", name="确认遗忘").click()
    expect(_profile_stage(mock_page)).to_have_attribute("data-stage", "clear")
    assert calls == [("reflection/review", {"character_name": "测试猫娘", "reflection_id": "ref_pending_0", "decision": "forget"})]
    expect(mock_page.locator("#memory-profile-toast-slot .memory-profile-toast")).to_have_text("已遗忘该条记忆")

    # A row of the list.
    calls.clear()
    _open_profile_list(mock_page, "about_you")
    row = _expand_profile_row(mock_page, "最近改喝燕麦拿铁")
    forget = row.get_by_role("button", name="遗忘", exact=True)
    # A double click: the second click lands where the confirm button has just appeared, and does not count.
    forget.dblclick()
    confirm_row = row.locator(".profile-acts-confirm")
    expect(confirm_row.locator(".profile-warn")).to_have_text("遗忘后，测试猫娘 不会再记得这件事")
    expect(confirm_row.get_by_role("button")).to_have_text(["取消", "确认遗忘"])
    mock_page.wait_for_timeout(200)
    assert calls == []
    expect(row.get_by_role("button", name="修改")).to_have_count(0)
    # Escape and "cancel" both put the actions back, with focus on "forget".
    mock_page.keyboard.press("Escape")
    expect(forget).to_be_focused()
    expect(row.get_by_role("button", name="修改")).to_be_visible()
    forget.click()
    expect(confirm_row.get_by_role("button", name="取消", exact=True)).to_be_focused()
    confirm_row.get_by_role("button", name="取消", exact=True).click()
    expect(forget).to_be_focused()
    assert calls == []
    forget.click()
    confirm_row.get_by_role("button", name="确认遗忘").click()
    expect(mock_page.locator("#memory-browse-results .profile-item", has_text="最近改喝燕麦拿铁")).to_have_count(0)
    assert calls == [("persona/archive", {"character_name": "测试猫娘", "entity": "master", "entry_id": "prom_1"})]

    # The related memories listed where it was: each asks first as well.
    calls.clear()
    banner = mock_page.locator("#memory-related-check-banner")
    expect(banner).to_be_visible()
    expect(banner).to_contain_text("发现还有 2 条相近记忆也提到了相关内容")
    related_row = banner.locator(".profile-related-list > li").first
    expect(related_row).to_contain_text("之前常喝冰美式提神")
    related_row.get_by_role("button", name="遗忘", exact=True).click()
    expect(related_row.get_by_role("button")).to_have_text(["取消", "确认遗忘"])
    expect(related_row.get_by_role("button", name="取消", exact=True)).to_be_focused()
    assert calls == []
    mock_page.keyboard.press("Escape")
    expect(related_row.get_by_role("button", name="遗忘", exact=True)).to_be_focused()
    related_row.get_by_role("button", name="遗忘", exact=True).click()
    related_row.get_by_role("button", name="确认遗忘").click()
    expect(banner.locator(".profile-related-list > li")).to_have_count(1)
    assert calls == [("fact/archive", {"character_name": "测试猫娘", "fact_id": "fact_old_coffee"})]
    banner.get_by_role("button", name="知道了").click()
    expect(banner).to_have_count(0)


@pytest.mark.frontend
def test_memory_browser_profile_counts_what_it_asks_everywhere_alike(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """A contradiction kept for later is not in the backend's count but is asked here: badge, reminder, contents and stage agree."""
    overview = _profile_overview(corrections=1, reflections=0, duplicates=0)
    overview["memories"]["pending_corrections"][0]["status"] = "needs_confirm"
    overview["imprint"]["stats"]["pending_attention_count"] = 0
    _install_ready_memory_browser_routes(mock_page, seed_memory_file, overview_data=overview)
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    expect(mock_page.locator("#memory-profile-tab-badge")).to_have_text("1")
    expect(mock_page.locator(".imprint-attention-banner:visible .imprint-attention-text")).to_contain_text("有 1 条记忆")
    mock_page.locator("#memory-tab-profile").click()
    expect(_profile_toc(mock_page, "ask").locator(".profile-toc-count")).to_have_text("1")
    expect(_ask_progress(mock_page)).to_have_text("第 1 件，共 1 件")


@pytest.mark.frontend
def test_memory_browser_profile_writes_keep_to_themselves(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """An answer on its way is settled by its own result only, and a write lock is let go of by the write that holds it."""
    overview = _profile_overview(corrections=0, reflections=2, duplicates=0)
    calls: list[tuple[str, dict]] = []
    hold: dict = {"on": True}
    _install_ready_memory_browser_routes(
        mock_page, seed_memory_file, overview_data=overview,
        recent_files=["recent_测试猫娘.json", "recent_备用猫娘.json"], current_catgirl="测试猫娘",
    )
    _install_profile_writes(mock_page, overview, calls, hold)
    # what the page itself has sent, noted the moment it sends it
    mock_page.add_init_script(
        "window.sentWrites = []; const send = window.fetch;"
        "window.fetch = function (url, ...rest) { window.sentWrites.push(String(url)); return send.call(window, url, ...rest); };"
    )
    mock_page.goto(f"{running_server}/memory_browser?tab=profile")
    expect(_ask_progress(mock_page)).to_have_text("第 1 件，共 2 件", timeout=10_000)
    _ask_actions(mock_page).get_by_role("button", name="确实如此").click()
    _wait_until_parked(mock_page, hold)

    # Something else is written and comes back while the answer is still on its way: nothing is counted yet.
    hold["on"] = False
    _open_profile_list(mock_page, "about_you")
    row = _expand_profile_row(mock_page, "最近改喝燕麦拿铁")
    row.get_by_role("button", name="取消牢记").click()
    expect(row.get_by_role("button", name="牢记", exact=True)).to_be_visible()
    _profile_toc(mock_page, "ask").click()
    expect(_ask_progress(mock_page)).to_have_text("第 1 件，共 2 件")
    expect(_ask_actions(mock_page).get_by_role("button", name="不太对，改一下")).to_be_disabled()
    hold["parked"].pop()()
    expect(_ask_progress(mock_page)).to_have_text("第 2 件，共 2 件")

    # A write of the first role comes back after the second role has started one: the second one's lock stays shut.
    calls.clear()
    hold["on"] = True
    _open_profile_list(mock_page, "about_you")
    row = _expand_profile_row(mock_page, "最近改喝燕麦拿铁")
    row.get_by_role("button", name="牢记", exact=True).click()
    _wait_until_parked(mock_page, hold)
    _open_role_list(mock_page)
    mock_page.locator("#memory-file-list .cat-btn", has_text="备用猫娘").click()
    expect(mock_page.locator("#memory-compact-current-role-name")).to_have_text("备用猫娘")
    expect(_ask_progress(mock_page)).to_be_visible(timeout=10_000)
    _open_profile_list(mock_page, "about_you")
    row = _expand_profile_row(mock_page, "最近改喝燕麦拿铁")
    row.get_by_role("button", name="最近别提").click()
    _wait_until_parked(mock_page, hold, 2)
    flag_writes = "() => window.sentWrites.filter(url => url.includes('persona/flags')).length"
    sent = mock_page.evaluate(flag_writes)
    assert [body["character_name"] for _endpoint, body in calls] == ["测试猫娘", "备用猫娘"]
    mock_page.evaluate(
        """() => {
            window.editedRoles = [];
            const ears = new BroadcastChannel('neko_page_channel');
            ears.onmessage = event => { if (event.data.action === 'memory_edited') window.editedRoles.push(event.data.catgirl_name); };
        }"""
    )
    hold["parked"].pop(0)()
    # the page says that the first role's write is through, in the same breath as it lets go of its lock
    mock_page.wait_for_function("() => window.editedRoles.includes('测试猫娘')")
    row.get_by_role("button", name="最近别提").click()
    hold["on"] = False
    hold["parked"].pop(0)()
    expect(row.get_by_role("button", name="恢复提及")).to_be_visible()
    # the click in between was turned away: it sent nothing
    assert mock_page.evaluate(flag_writes) == sent
    assert [(body["character_name"], body.get("suppress")) for _endpoint, body in calls] == [("测试猫娘", None), ("备用猫娘", True)]


@pytest.mark.frontend
def test_memory_browser_profile_late_results_do_not_reach_into_what_came_after(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """What a write left to do when it comes back (reopen the drawer, clear the field, list related memories) is dropped once it no longer fits."""
    overview = _profile_overview(corrections=0, reflections=0, duplicates=0)
    memories = overview["memories"]
    memories["directives"] = []
    memories["suppressed"] = [dict(memories["groups"]["relationship"][0], id="rel_quiet", text="论文被拒过一次", suppress=True)]
    calls: list[tuple[str, dict]] = []
    hold: dict = {"on": True}
    _install_ready_memory_browser_routes(mock_page, seed_memory_file, overview_data=overview)
    _install_profile_writes(mock_page, overview, calls, hold)
    mock_page.route("**/api/memory/lineage/**", lambda route: route.fulfill(json={
        "success": True,
        "target": {"kind": "persona", "id": "prom_1", "entity": "master", "text": "最近改喝燕麦拿铁"},
        "steps": {
            "conversations": [], "reflections": [], "version_history": [],
            "facts": [{"id": "fact_root_1", "text": "早上改喝燕麦拿铁", "archived": False, "inferred": False}],
        },
    }))
    mock_page.route("**/api/memory/related/**", lambda route: route.fulfill(json={"success": True, "related": [
        {"kind": "fact", "id": "fact_old", "entity": "master", "text": "之前常喝冰美式提神"},
    ]}))
    mock_page.route("**/api/memory/search/**", lambda route: route.fulfill(json={"success": True, "results": [
        {"kind": "persona", "id": f"hit_{_request_json(route)['query']}", "entity": "master", "text": f"搜到 {_request_json(route)['query']}"},
    ]}))
    mock_page.goto(f"{running_server}/memory_browser?tab=profile")
    expect(_profile_stage(mock_page)).to_have_attribute("data-stage", "clear", timeout=10_000)

    # The drawer was closed before the source was forgotten: it stays closed.
    _open_profile_list(mock_page, "about_you")
    _expand_profile_row(mock_page, "最近改喝燕麦拿铁").get_by_role("button", name="为什么这么记？").click()
    drawer = mock_page.locator("#memory-lineage-drawer")
    drawer.get_by_role("button", name="忘掉这条源头记忆").click()
    drawer.get_by_role("button", name="确认遗忘").click()
    _wait_until_parked(mock_page, hold)
    mock_page.locator("#memory-lineage-drawer-close").click()
    expect(drawer).to_be_hidden()
    with mock_page.expect_response("**/api/memory/overview/**"):
        hold["parked"].pop()()
    mock_page.wait_for_timeout(200)
    expect(drawer).to_be_hidden()

    # A topic typed while the last one was being added is not wiped; the one that was added is.
    _open_profile_list(mock_page, "directives")
    field = mock_page.locator(f"{PROFILE} [data-profile-keep='directive-input']")
    add = mock_page.get_by_role("button", name="添加边界")
    field.fill("相亲话题")
    add.click()
    _wait_until_parked(mock_page, hold)
    field.fill("工作压力")
    hold["on"] = False
    hold["parked"].pop()()
    topics = mock_page.locator(f"{PROFILE} .profile-topics-term")
    expect(topics).to_have_text(["相亲话题"])
    # a click is turned away while the first write is still letting go of its lock: click until one goes through
    for _ in range(50):
        add.click()
        if field.input_value() == "" or len(calls) > 2:
            break
        mock_page.wait_for_timeout(50)
    expect(topics).to_have_text(["相亲话题", "工作压力"])
    expect(field).to_have_value("")
    memories["directives"].clear()

    # The last muted memory is forgotten: its related ones are still listed, until they are dismissed.
    quiet = _expand_profile_row(mock_page, "论文被拒过一次")
    quiet.get_by_role("button", name="遗忘", exact=True).click()
    quiet.get_by_role("button", name="确认遗忘").click()
    banner = mock_page.locator("#memory-related-check-banner")
    expect(banner).to_contain_text("之前常喝冰美式提神")
    expect(mock_page.locator(f"{PROFILE} .profile-empty")).to_have_count(0)
    banner.get_by_role("button", name="知道了").click()
    expect(mock_page.locator(f"{PROFILE} .profile-empty")).to_have_count(1)

    # Related memories belong to the search that brought them up, not to the next one.
    search = mock_page.locator("#memory-search-input")
    search.fill("咖啡")
    search.press("Enter")
    found = _expand_profile_row(mock_page, "搜到 咖啡")
    found.get_by_role("button", name="修改", exact=True).click()
    found.locator("textarea").fill("改过的咖啡")
    found.get_by_role("button", name="保存", exact=True).click()
    expect(banner).to_be_visible()
    search.fill("电影")
    search.press("Enter")
    expect(mock_page.locator("#memory-browse-results")).to_contain_text("搜到 电影")
    expect(banner).to_have_count(0)

    # The save button is gone once the save is through: the focus goes to the row, where it can be seen.
    _open_profile_list(mock_page, "about_you")
    row = _expand_profile_row(mock_page, "最近改喝燕麦拿铁")
    row.get_by_role("button", name="修改", exact=True).click()
    row.locator("textarea").fill("最近改喝热可可")
    row.get_by_role("button", name="保存", exact=True).focus()
    mock_page.keyboard.press("Enter")
    expect(row.locator(".profile-row-text")).to_have_text("最近改喝热可可")
    expect(row.locator(".profile-row")).to_be_focused()


@pytest.mark.frontend
def test_memory_browser_profile_answer_is_counted_once_when_it_has_left_the_queue(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """Accepted but not reloaded yet, the answered thing is still on the stage and locked; a reload that fails loses nothing."""
    overview = _profile_overview(corrections=0, reflections=2, duplicates=0)
    calls: list[tuple[str, dict]] = []
    reload = {"mode": "serve", "parked": []}
    _install_ready_memory_browser_routes(mock_page, seed_memory_file, overview_data=overview)
    _install_profile_writes(mock_page, overview, calls)

    def serve_overview(route):
        if reload["mode"] == "hold":
            reload["parked"].append(route)
        elif reload["mode"] == "fail":
            route.fulfill(status=503, json={"success": False, "error": "暂时取不到"})
        else:
            route.fulfill(json=overview)

    mock_page.route("**/api/memory/overview/**", serve_overview)
    mock_page.set_viewport_size({"width": 1240, "height": 800})
    mock_page.goto(f"{running_server}/memory_browser?tab=profile")
    yes = _ask_actions(mock_page).get_by_role("button", name="确实如此")
    edit = _ask_actions(mock_page).get_by_role("button", name="不太对，改一下")
    expect(_ask_progress(mock_page)).to_have_text("第 1 件，共 2 件", timeout=10_000)

    # Repainted between the write and the reload (the window got narrow): nothing is counted, nothing can be sent again.
    reload["mode"] = "hold"
    yes.click()
    _wait_until_parked(mock_page, reload)
    mock_page.set_viewport_size({"width": 900, "height": 800})
    expect(mock_page.locator(f"{PROFILE} .profile-health-chip")).to_be_visible()
    expect(_ask_progress(mock_page)).to_have_text("第 1 件，共 2 件")
    expect(edit).to_be_disabled()
    reload["mode"] = "serve"
    reload["parked"].pop().fulfill(json=overview)
    expect(_ask_progress(mock_page)).to_have_text("第 2 件，共 2 件")
    expect(edit).to_be_enabled()

    # Another refresh overtakes the reload of the write, whose answer is dropped: still locked until the newer one is in.
    overview["memories"]["pending_reflections"].append(dict(overview["memories"]["pending_reflections"][0], id="ref_late", text="猜想 晚到的一条"))
    reload["mode"] = "hold"
    yes.click()
    _wait_until_parked(mock_page, reload)
    mock_page.evaluate("() => { window.nekoMemoryImprint.refresh(); }")
    _wait_until_parked(mock_page, reload, 2)
    with mock_page.expect_response("**/api/memory/overview/**"):
        reload["parked"].pop(0).fulfill(json=overview)
    mock_page.evaluate("() => new Promise(done => setTimeout(done, 100))")
    # painted once more (the window gets wide again) while the newer one is still out
    mock_page.set_viewport_size({"width": 1240, "height": 800})
    expect(mock_page.locator(f"{PROFILE} .profile-health-chip")).to_be_hidden()
    expect(_ask_progress(mock_page)).to_have_text("第 2 件，共 2 件")
    expect(edit).to_be_disabled()
    reload["mode"] = "serve"
    reload["parked"].pop().fulfill(json=overview)
    expect(_ask_progress(mock_page)).to_have_text("第 3 件，共 3 件")

    # The write goes through, the reload fails: "retry" brings the page back with the answer counted.
    reload["mode"] = "fail"
    yes.click()
    retry = mock_page.locator(PROFILE).get_by_role("button", name="重试")
    expect(retry).to_be_visible()
    reload["mode"] = "serve"
    retry.click()
    expect(mock_page.locator("#memory-attention-title")).to_have_text("3 件都确认好了")
    assert [endpoint for endpoint, _body in calls] == ["reflection/review"] * 3


@pytest.mark.frontend
def test_memory_browser_profile_refresh_is_not_a_new_start(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """The same role picked again, or the same words searched again after a write, leave everything where it was."""
    overview = _profile_overview(corrections=0, reflections=3, duplicates=0)
    calls: list[tuple[str, dict]] = []
    _install_ready_memory_browser_routes(mock_page, seed_memory_file, overview_data=overview)
    _install_profile_writes(mock_page, overview, calls)
    mock_page.route("**/api/memory/search/**", lambda route: route.fulfill(json={
        "success": True, "results": [dict(overview["memories"]["groups"]["about_you"][0])],
    }))
    mock_page.goto(f"{running_server}/memory_browser?tab=profile")
    title = mock_page.locator(f"{PROFILE} .profile-ask-text").first
    expect(title).to_contain_text("猜想 0", timeout=10_000)
    _ask_actions(mock_page).get_by_role("button", name="确实如此").click()
    expect(title).to_contain_text("猜想 1")
    mock_page.locator(PROFILE).get_by_role("button", name="先跳过这一件").click()
    expect(title).to_contain_text("猜想 2")

    _open_role_list(mock_page)
    with mock_page.expect_response("**/api/memory/overview/**"):
        mock_page.locator("#memory-file-list .cat-btn", has_text="测试猫娘").click()
    expect(_ask_progress(mock_page)).to_have_text("第 2 件，共 3 件")
    expect(title).to_contain_text("猜想 2")

    # An edit that has not been saved outlives the refresh as well.
    _open_profile_list(mock_page, "about_you")
    row = _expand_profile_row(mock_page, "最近改喝燕麦拿铁")
    row.get_by_role("button", name="修改", exact=True).click()
    row.locator("textarea").fill("写到一半")
    _open_role_list(mock_page)
    with mock_page.expect_response("**/api/memory/overview/**"):
        mock_page.locator("#memory-file-list .cat-btn", has_text="测试猫娘").click()
    mock_page.wait_for_load_state("networkidle")
    expect(row.locator("textarea")).to_have_value("写到一半")
    row.get_by_role("button", name="取消", exact=True).click()

    # A found memory is unpinned: the search runs again, its row stays open.
    _open_profile_list(mock_page, "about_you")
    search = mock_page.locator("#memory-search-input")
    search.fill("燕麦")
    search.press("Enter")
    row = _expand_profile_row(mock_page, "最近改喝燕麦拿铁")
    with mock_page.expect_response("**/api/memory/search/**"):
        row.get_by_role("button", name="取消牢记").click()
    expect(row.get_by_role("button", name="牢记", exact=True)).to_be_visible()
    expect(row).to_have_class(re.compile(r"\bis-current\b"))

    # The save is refused because the memory has changed meanwhile: the words typed are still there to be sent again.
    mock_page.route("**/api/memory/persona/edit", lambda route: route.fulfill(status=409, json={"success": False, "error": "这条刚在别处改过"}))
    row.get_by_role("button", name="修改", exact=True).click()
    row.locator("textarea").fill("还没保存的新写法")
    with mock_page.expect_response("**/api/memory/search/**"):
        row.get_by_role("button", name="保存", exact=True).click()
    expect(mock_page.locator(f"{PROFILE} .memory-profile-toast")).to_contain_text("这条刚在别处改过")
    mock_page.wait_for_load_state("networkidle")
    expect(row.locator("textarea")).to_have_value("还没保存的新写法")


@pytest.mark.frontend
def test_memory_browser_profile_older_requests_give_way(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """Related memories of an earlier edit do not replace those of a later one; a write that comes back late does not close a newer edit."""
    overview = _profile_overview(corrections=0, reflections=0, duplicates=0)
    calls: list[tuple[str, dict]] = []
    hold: dict = {"on": False}
    asked: list = []
    _install_ready_memory_browser_routes(
        mock_page, seed_memory_file, overview_data=overview,
        recent_files=["recent_测试猫娘.json", "recent_备用猫娘.json"], current_catgirl="测试猫娘",
    )
    _install_profile_writes(mock_page, overview, calls, hold)
    mock_page.route("**/api/memory/related/**", lambda route: asked.append(route))
    mock_page.goto(f"{running_server}/memory_browser?tab=profile")
    expect(_profile_stage(mock_page)).to_have_attribute("data-stage", "clear", timeout=10_000)

    def edit(key: str, text: str, new_text: str):
        _open_profile_list(mock_page, key)
        row = _expand_profile_row(mock_page, text)
        row.get_by_role("button", name="修改", exact=True).click()
        row.locator("textarea").fill(new_text)
        row.get_by_role("button", name="保存", exact=True).click()
        return row

    def answer(route, text: str) -> None:
        route.fulfill(json={"success": True, "related": [{"kind": "fact", "id": f"fact_{text}", "entity": "master", "text": text}]})

    def wait_asked(count: int, requests: list = asked) -> None:
        for _ in range(100):
            if len(requests) >= count:
                return
            mock_page.wait_for_timeout(20)
        pytest.fail(f"{count} requests expected, got {len(requests)}")

    edit("about_you", "最近改喝燕麦拿铁", "最近改喝热可可")
    wait_asked(1)
    edit("relationship", "约定每周五晚上一起看电影", "约定每周六晚上一起看电影")
    wait_asked(2)
    banner = mock_page.locator("#memory-related-check-banner")
    answer(asked[1], "后改的那一条带出来的")
    expect(banner).to_contain_text("后改的那一条带出来的")
    with mock_page.expect_response("**/api/memory/related/**"):
        answer(asked[0], "先改的那一条带出来的")
    mock_page.evaluate("() => new Promise(done => setTimeout(done, 50))")
    expect(banner).to_contain_text("后改的那一条带出来的")

    # The edit can be left while its save is on the way; what is written next outlives that save.
    hold["on"] = True
    row = edit("about_you", "最近改喝热可可", "第一次的写法")
    _wait_until_parked(mock_page, hold)
    row.get_by_role("button", name="取消", exact=True).click()
    expect(row.locator("textarea")).to_have_count(0)
    row.get_by_role("button", name="修改", exact=True).click()
    row.locator("textarea").fill("保存以后接着写的")
    hold["parked"].pop()()
    # the related query is the last thing a save does
    wait_asked(3)
    asked[2].fulfill(json={"success": True, "related": []})
    expect(row.locator("textarea")).to_have_value("保存以后接着写的")
    row.get_by_role("button", name="取消", exact=True).click()
    expect(row.locator(".profile-row-text")).to_have_text("第一次的写法")

    # Neither does a refused forget close the edit that was started after it.
    forgetting: list = []
    mock_page.route("**/api/memory/persona/archive", lambda route: forgetting.append(route))
    row.get_by_role("button", name="遗忘", exact=True).click()
    row.get_by_role("button", name="确认遗忘").click()
    wait_asked(1, forgetting)
    row.get_by_role("button", name="取消", exact=True).click()
    row.get_by_role("button", name="修改", exact=True).click()
    row.locator("textarea").fill("没忘成，接着改")
    with mock_page.expect_response("**/api/memory/overview/**"):
        forgetting[0].fulfill(status=409, json={"success": False, "error": "这条刚在别处改过"})
    mock_page.evaluate("() => new Promise(done => setTimeout(done, 200))")
    expect(row.locator("textarea")).to_have_value("没忘成，接着改")
    row.get_by_role("button", name="保存", exact=True).click()
    _wait_until_parked(mock_page, hold)

    # Away to another role and back, and the same row opened for another edit: the old save leaves it alone.
    for role in ("备用猫娘", "测试猫娘"):
        _open_role_list(mock_page)
        mock_page.locator("#memory-file-list .cat-btn", has_text=role).click()
        expect(mock_page.locator("#memory-compact-current-role-name")).to_have_text(role)
        expect(_profile_stage(mock_page)).to_have_attribute("data-stage", "clear", timeout=10_000)
    _open_profile_list(mock_page, "about_you")
    row = _expand_profile_row(mock_page, "第一次的写法")
    row.get_by_role("button", name="修改", exact=True).click()
    row.locator("textarea").fill("第二次还没写完")
    with mock_page.expect_response("**/api/memory/overview/**"):
        hold["parked"].pop()()
    # give the old save the time to finish its last steps, which follow the reload
    mock_page.wait_for_load_state("networkidle")
    mock_page.evaluate("() => new Promise(done => setTimeout(done, 200))")
    expect(row.locator("textarea")).to_have_value("第二次还没写完")


@pytest.mark.frontend
def test_memory_browser_profile_press_beside_the_open_card_still_counts(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """In a narrow window a press outside the open health card closes it, and the button that was pressed does its work."""
    overview = _profile_overview(corrections=0, reflections=2, duplicates=0)
    calls: list[tuple[str, dict]] = []
    _install_ready_memory_browser_routes(mock_page, seed_memory_file, overview_data=overview)
    _install_profile_writes(mock_page, overview, calls)
    mock_page.set_viewport_size({"width": 900, "height": 640})
    mock_page.goto(f"{running_server}/memory_browser?tab=profile")
    yes = _ask_actions(mock_page).get_by_role("button", name="确实如此")
    expect(yes).to_be_visible(timeout=10_000)
    mock_page.locator(f"{PROFILE} .profile-health-chip").click()
    card = mock_page.locator("#memory-health-card")
    expect(card).to_be_visible()
    yes.click()
    expect(card).to_be_hidden()
    expect(_ask_progress(mock_page)).to_have_text("第 2 件，共 2 件")
    assert [endpoint for endpoint, _body in calls] == ["reflection/review"]


@pytest.mark.frontend
def test_memory_browser_profile_row_keeps_every_action(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """A list row carries every action its kind of memory had on the old card, one row open at a time; read-only rows carry none."""
    overview = _profile_overview(corrections=0, reflections=0, duplicates=0)
    memories = overview["memories"]
    groups = memories["groups"]
    groups["about_you"].append({
        "kind": "reflection", "id": "ref_habit", "entity": "master", "text": "睡前会放白噪音",
        "strength": 1, "created_at": "2026-11-16T23:50:00",
    })
    groups["about_you"].append({
        "kind": "fact", "id": "fact_rain", "entity": "master", "text": "下雨天不想出门",
        "strength": 2, "created_at": "2026-12-04T18:40:00",
    })
    quiet = dict(groups["relationship"][0], id="rel_quiet", text="论文被拒过一次", suppress=True, user_pinned=True)
    retired = dict(groups["relationship"][0], id="rel_retired", text="以前养过一只仓鼠", permanent_suppression=True)
    memories["suppressed"] = [quiet, retired]
    calls: list[tuple[str, dict]] = []
    _install_ready_memory_browser_routes(mock_page, seed_memory_file, overview_data=overview)
    _install_profile_writes(mock_page, overview, calls)
    mock_page.route("**/api/memory/related/**", lambda route: route.fulfill(json={"success": True, "related": []}))
    mock_page.route("**/api/memory/search/**", lambda route: route.fulfill(json={"success": True, "results": [
        {"kind": "fact", "id": "fact_gone", "entity": "master", "text": "去年冬天看了午夜场", "archived": True},
        {"kind": "persona", "id": "card_1", "entity": "neko", "text": "性格温柔细心", "protected": True},
    ]}))
    _freeze_profile_today(mock_page)
    mock_page.set_viewport_size({"width": 1440, "height": 900})
    mock_page.goto(f"{running_server}/memory_browser?tab=profile")
    results = _open_profile_list(mock_page, "about_you")

    def names(item) -> list[str]:
        return item.get_by_role("button").all_text_contents()

    # A long-term impression with an older version: the old version and its restore, then all five actions.
    rows = results.locator(".profile-item")
    expect(rows).to_have_count(3)
    expect(rows.first.locator(".profile-row-stars .nk-star")).to_have_count(3)
    expect(rows.first.locator(".profile-row-when")).to_have_text("10月16日已牢记")
    first = _expand_profile_row(mock_page, "最近改喝燕麦拿铁")
    expect(first.locator(".profile-row-date")).to_have_text("10月16日记下")
    expect(first.locator(".profile-versions-toggle")).to_have_text("查看历史版本 (1)")
    expect(first.locator(".profile-versions-list > li")).to_contain_text(["早上习惯喝冰美式"])
    assert names(first) == ["最近改喝燕麦拿铁10月16日记下已牢记", "查看历史版本 (1)", "恢复此版", "修改", "取消牢记", "最近别提", "为什么这么记？", "遗忘"]
    # Her words can be selected with the mouse without that counting as a click on the row.
    assert first.locator(".profile-row-text").evaluate("node => getComputedStyle(node).userSelect") == "text"
    box = first.locator(".profile-row-text").bounding_box()
    mock_page.mouse.move(box["x"] + 2, box["y"] + box["height"] / 2)
    mock_page.mouse.down()
    mock_page.mouse.move(box["x"] + box["width"] - 2, box["y"] + box["height"] / 2, steps=6)
    mock_page.mouse.up()
    assert "燕麦拿铁" in mock_page.evaluate("window.getSelection().toString()")
    expect(first).to_have_class(re.compile(r"\bis-current\b"))
    mock_page.evaluate("window.getSelection().removeAllRanges()")
    first.locator(".profile-versions-toggle").click()
    expect(first.locator(".profile-versions-list")).to_be_hidden()
    first.locator(".profile-versions-toggle").click()
    first.get_by_role("button", name="恢复此版").click()
    expect(mock_page.locator("#memory-profile-toast-slot .memory-profile-toast")).to_have_text("已恢复为该历史版本")
    # The toast comes before the reload; the restored words in the row say that the write is over.
    expect(first.locator(".profile-row-text")).to_have_text("早上习惯喝冰美式")
    first.get_by_role("button", name="取消牢记").click()
    expect(first.get_by_role("button", name="牢记", exact=True)).to_be_visible()
    first.get_by_role("button", name="最近别提").click()
    expect(first.get_by_role("button", name="恢复提及")).to_be_visible()
    expect(first.locator(".profile-row-when")).to_contain_text("暂不提起")
    assert [(ep, {k: v for k, v in body.items() if k not in ("character_name", "entity", "entry_id")}) for ep, body in calls] == [
        ("persona/restore_version", {"version_index": 0, "expected_text": "早上习惯喝冰美式", "expected_replaced_at": "2026-11-18T09:20:00"}),
        ("persona/flags", {"user_pinned": False}),
        ("persona/flags", {"suppress": True}),
    ]

    # Opening another row folds the first: one row open at a time. A guess has no pin and no mute.
    calls.clear()
    second = _expand_profile_row(mock_page, "睡前会放白噪音")
    expect(results.locator(".profile-item.is-current")).to_have_count(1)
    assert names(second) == ["睡前会放白噪音11月16日记下", "修改", "为什么这么记？", "遗忘"]
    # Edit: the text turns into a field in place; an empty text is not sent, cancel puts the text back.
    second.get_by_role("button", name="修改").click()
    field = second.locator("textarea")
    expect(field).to_be_focused()
    expect(field).to_have_value("睡前会放白噪音")
    assert names(second) == ["保存", "取消"]
    field.fill("   ")
    second.get_by_role("button", name="保存").click()
    assert calls == []
    second.get_by_role("button", name="取消").click()
    expect(second.locator(".profile-row-text")).to_have_text("睡前会放白噪音")
    expect(second.get_by_role("button", name="修改")).to_be_focused()
    second.get_by_role("button", name="修改").click()
    field.fill("睡前会放雨声")
    second.get_by_role("button", name="保存").click()
    expect(mock_page.locator("#memory-profile-toast-slot .memory-profile-toast")).to_have_text("已保存修改")
    assert calls == [("reflection/review", {
        "character_name": "测试猫娘", "reflection_id": "ref_habit", "decision": "edit", "edited_text": "睡前会放雨声",
    })]
    expect(second.locator("textarea")).to_have_count(0)
    # A plain fact is edited through its own endpoint.
    calls.clear()
    third = _expand_profile_row(mock_page, "下雨天不想出门")
    assert names(third) == ["下雨天不想出门12月4日记下", "修改", "为什么这么记？", "遗忘"]
    third.get_by_role("button", name="修改").click()
    third.locator("textarea").fill("下雨天不想出门，除非去看电影")
    third.get_by_role("button", name="保存").click()
    expect(third.locator("textarea")).to_have_count(0)
    assert calls == [("fact/edit", {"character_name": "测试猫娘", "fact_id": "fact_rain", "text": "下雨天不想出门，除非去看电影"})]

    # Off-limits: the muted and the retired memories. A retired one can only be traced or forgotten.
    results = _open_profile_list(mock_page, "directives")
    expect(mock_page.locator("#memory-browse-section .profile-head-note")).to_have_text("1 个话题 · 2 条记忆")
    expect(results.locator(".profile-rules-heading")).to_have_text(["不再提起的话题", "暂不提起的记忆"])
    expect(results.locator(".profile-row-when")).to_have_text(["11月8日已牢记暂不提起", "11月8日已自动退役"])
    muted = _expand_profile_row(mock_page, "论文被拒过一次")
    assert names(muted)[1:] == ["修改", "取消牢记", "恢复提及", "为什么这么记？", "遗忘"]
    gone = _expand_profile_row(mock_page, "以前养过一只仓鼠")
    expect(gone.locator(".profile-note")).to_have_text("该条印象已由自动整理退役，不会再被提起。")
    assert names(gone)[1:] == ["为什么这么记？", "遗忘"]

    # Read-only rows (archived, the character's own card) are not buttons and carry nothing to press.
    results = _open_profile_list(mock_page, "about_you")
    search = mock_page.locator("#memory-search-input")
    search.fill("午夜场")
    search.press("Enter")
    expect(results.locator(".profile-item")).to_have_count(2)
    expect(results.locator(".profile-row-when")).to_have_text(["已归档", "角色初始设定"])
    expect(results.get_by_role("button")).to_have_count(0)
    results.locator(".profile-row").first.click()
    expect(results.locator(".profile-item.is-current")).to_have_count(0)
    assert _lit_buttons(mock_page) == []


@pytest.mark.frontend
def test_memory_browser_profile_health_card_folds_and_remembers(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """The health card folds to one row and the device remembers it; a narrow window starts with it folded into a ring."""
    _use_classic_layout(mock_page)
    overview = _profile_overview(corrections=1, reflections=0, duplicates=0)
    calls: list[tuple[str, dict]] = []
    _install_ready_memory_browser_routes(mock_page, seed_memory_file, overview_data=overview)
    _install_profile_writes(mock_page, overview, calls)
    mock_page.set_viewport_size({"width": 1440, "height": 900})
    mock_page.goto(f"{running_server}/memory_browser?tab=profile")

    card = mock_page.locator("#memory-health-card")
    fold = card.locator(".profile-health-fold")
    chip = mock_page.locator(f"{PROFILE} .profile-health-chip")
    stored = "window.localStorage.getItem('neko_memory_health_card_folded')"

    # The first time it is open; nothing is stored until it is folded by hand.
    expect(card).to_have_class(re.compile(r"\bis-open\b"), timeout=10_000)
    expect(chip).to_be_hidden()
    expect(fold).to_have_attribute("aria-expanded", "true")
    expect(fold).to_have_attribute("aria-label", "收起")
    assert mock_page.evaluate(stored) is None
    open_box = fold.bounding_box()
    fold.click()
    expect(card).to_have_class(re.compile(r"\bis-folded\b"))
    expect(fold).to_have_attribute("aria-expanded", "false")
    expect(fold).to_have_attribute("aria-label", "展开")
    expect(fold).to_be_focused()
    # Folded it is one row: the small ring with the score, the name, the status. The button has not moved.
    expect(card.locator("#memory-health-body")).to_have_count(0)
    expect(card.locator(".profile-ring-num")).to_have_text("88")
    expect(card.locator(".profile-health-label")).to_have_text("健康诊断")
    expect(card.locator(".profile-health-status")).to_have_text("整体很棒，稍作梳理更贴合你")
    assert card.bounding_box()["height"] < 80
    assert fold.bounding_box() == pytest.approx(open_box, abs=0.5)
    assert mock_page.evaluate(stored) == "true"

    # It stays folded on the list, after a reload, and when the score changes.
    _open_profile_list(mock_page, "about_you")
    expect(card).to_have_class(re.compile(r"\bis-folded\b"))
    mock_page.reload()
    expect(card).to_have_class(re.compile(r"\bis-folded\b"), timeout=10_000)
    overview["health"]["overall_score"] = 61
    overview["health"]["overall_status"] = "bad"
    _ask_actions(mock_page).get_by_role("button", name="按新的更新").click()
    expect(card.locator(".profile-ring-num")).to_have_text("61")
    expect(card).to_have_class(re.compile(r"\bis-folded\b"))
    expect(card.locator(".profile-health-status")).to_have_text("基础稳固，几处细节待整理")
    # A low score is not painted red.
    low = card.locator(".profile-ring-arc").evaluate("node => getComputedStyle(node).stroke")
    assert low == _library_color(mock_page, "--nk-primary")
    fold.click()
    expect(card).to_have_class(re.compile(r"\bis-open\b"))
    assert mock_page.evaluate(stored) == "false"
    assert set(card.locator(".profile-dim-mark.is-find").evaluate_all(
        "nodes => nodes.map(node => getComputedStyle(node).backgroundColor)"
    )) == {_library_color(mock_page, "--nk-warn")}

    # Narrower than 1080 it starts folded whatever was stored: a ring with the score at the end of the contents row.
    mock_page.set_viewport_size({"width": 1000, "height": 720})
    expect(chip).to_be_visible()
    expect(chip).to_have_attribute("aria-expanded", "false")
    expect(chip.locator(".profile-ring-num")).to_have_text("61")
    expect(card).to_be_hidden()
    toc_box = mock_page.locator(f"{PROFILE} .profile-toc").bounding_box()
    chip_box = chip.bounding_box()
    assert chip_box["x"] > toc_box["x"] + toc_box["width"] - 1
    assert abs((chip_box["y"] + chip_box["height"] / 2) - (toc_box["y"] + toc_box["height"] / 2)) <= 2
    # The contents lie in one row.
    tops = {round(box["y"]) for box in mock_page.locator(f"{PROFILE} .profile-toc-item").evaluate_all(
        "nodes => nodes.map(node => node.getBoundingClientRect().toJSON())"
    )}
    assert len(tops) == 1
    # Opened from the ring the card drops under it, over the stage; that is not stored.
    chip.click()
    expect(chip).to_have_attribute("aria-expanded", "true")
    expect(card).to_be_visible()
    expect(card).to_have_class(re.compile(r"\bis-open\b"))
    card_box = card.bounding_box()
    assert card_box["y"] >= chip_box["y"] + chip_box["height"]
    assert card_box["x"] + card_box["width"] <= 1000
    assert mock_page.evaluate(stored) == "false"
    mock_page.keyboard.press("Escape")
    expect(card).to_be_hidden()
    expect(chip).to_be_focused()
    chip.click()
    mock_page.locator("#memory-attention-title").click()
    expect(card).to_be_hidden()
    # Wide again: back to what this device remembers.
    mock_page.set_viewport_size({"width": 1440, "height": 900})
    expect(chip).to_be_hidden()
    expect(card).to_have_class(re.compile(r"\bis-open\b"))

    # No diagnostics in the data: no card, the contents and the stage as usual.
    del overview["health"]
    mock_page.reload()
    expect(_profile_stage(mock_page)).to_have_attribute("data-stage", "clear", timeout=10_000)
    expect(mock_page.locator(f"{PROFILE} .profile-toc-item")).to_have_count(5)
    expect(card).to_have_count(0)
    expect(chip).to_have_count(0)


@pytest.mark.frontend
@pytest.mark.parametrize("state", ["no-character", "loading", "error"])
def test_memory_browser_profile_whole_tab_states(
    mock_page: Page, running_server: str, seed_memory_file, state: str,
):
    """No character, still loading and failed-with-retry each fill the tab with one quiet note."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    waiting: list = []
    gate = {"open": False, "hold": False}

    def overview_route(route):
        if gate["hold"]:
            waiting.append(route)
        elif gate["open"]:
            route.fallback()
        elif state == "loading":
            waiting.append(route)
        elif state == "error":
            route.fulfill(status=500, json={"success": False, "error": "记忆文件暂时读不出来"})
        else:
            route.fallback()

    mock_page.route("**/api/memory/overview/**", overview_route)
    if state == "no-character":
        mock_page.route("**/api/memory/recent_files", lambda route: route.fulfill(json={"files": []}))
    mock_page.goto(f"{running_server}/memory_browser?tab=profile")

    note = mock_page.locator(f"{PROFILE} > .memory-stage-note")
    expect(note).to_be_visible(timeout=10_000)
    expect(mock_page.locator(f"{PROFILE} .profile-shell")).to_have_count(0)
    if state == "no-character":
        expect(note).to_have_text("请先在左侧选择一位角色")
    elif state == "loading":
        expect(note).to_have_text("加载中...")
        expect(note.locator(".memory-stage-note-stars .nk-star")).to_have_count(3)
        gate["open"] = True
        for route in waiting:
            route.fallback()
        expect(_profile_stage(mock_page)).to_have_attribute("data-stage", "ask", timeout=10_000)
    else:
        expect(note).to_contain_text("记忆文件暂时读不出来")
        retry = note.get_by_role("button", name="重试")
        # The focus is handed on while the page goes from "failed" to "loading" to the memories, and back again.
        gate["hold"] = True
        retry.focus()
        mock_page.keyboard.press("Enter")
        expect(note).to_have_text("加载中...")
        expect(note).to_be_focused()
        _wait_until_parked(mock_page, {"parked": waiting})
        waiting.pop().fulfill(status=500, json={"success": False, "error": "记忆文件暂时读不出来"})
        expect(retry).to_be_focused()
        mock_page.keyboard.press("Enter")
        expect(note).to_be_focused()
        _wait_until_parked(mock_page, {"parked": waiting})
        waiting.pop().fallback()
        expect(_profile_stage(mock_page)).to_have_attribute("data-stage", "ask", timeout=10_000)
        expect(mock_page.locator("#memory-attention-title")).to_be_focused()


@pytest.mark.frontend
def test_memory_browser_imprint_hands_the_focus_on_from_retry_to_the_page(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """The same on the first tab: "retry", the loading note, then the word on the switch for the page showing."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    waiting: list = []
    mock_page.route("**/api/memory/overview/**", lambda route: waiting.append(route))
    mock_page.goto(f"{running_server}/memory_browser")
    note = mock_page.locator("#memory-panel-imprint > .memory-stage-note")
    expect(note).to_have_text("加载中...", timeout=10_000)
    _wait_until_parked(mock_page, {"parked": waiting})
    waiting.pop().fulfill(status=500, json={"success": False, "error": "记忆文件暂时读不出来"})
    note.get_by_role("button", name="重试").focus()
    mock_page.keyboard.press("Enter")
    expect(note).to_have_text("加载中...")
    expect(note).to_be_focused()
    _wait_until_parked(mock_page, {"parked": waiting})
    waiting.pop().fallback()
    expect(_imprint_switch_word(mock_page, "map")).to_be_focused(timeout=10_000)


@pytest.mark.frontend
def test_memory_browser_failed_refresh_keeps_what_is_on_screen(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """Once the memories are on screen, a refresh that fails leaves them there and says so; only "retry" or a success takes the notice away."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    gate = {"mode": "serve"}

    def overview_route(route):
        if gate["mode"] == "serve":
            route.fallback()
        else:
            route.fulfill(status=503, json={"success": False, "error": "[Errno 13] D:/somewhere"})

    mock_page.route("**/api/memory/overview/**", overview_route)
    mock_page.goto(f"{running_server}/memory_browser")
    rows = mock_page.locator("#memory-cluster-page .cluster-page-item")
    expect(rows.first).to_be_visible(timeout=10_000)
    before = rows.all_text_contents()

    gate["mode"] = "fail"
    refresh = "() => window.nekoMemoryImprint.refresh()"
    mock_page.evaluate(refresh)
    notice = mock_page.locator("#memory-imprint-toast-slot .memory-profile-toast")
    expect(notice).to_contain_text("没刷新成，先看刚才的")
    expect(notice).not_to_contain_text("Errno")
    assert rows.all_text_contents() == before
    expect(mock_page.locator("#memory-panel-imprint > .memory-stage-note")).to_have_count(0)
    # It goes along to the other tab, and stays: it is not one of the notes that leave by themselves.
    mock_page.locator("#memory-tab-profile").click()
    stage = _profile_stage(mock_page)
    expect(stage).to_have_attribute("data-stage", "ask")
    retry = mock_page.locator("#memory-profile-toast-slot").get_by_role("button", name="重试")
    mock_page.wait_for_timeout(3900)
    expect(retry).to_be_visible()
    # An ordinary notice takes its place for as long as that one lasts; then it is back, with the keyboard on it as before.
    mock_page.route("**/api/memory/export/**", lambda route: route.fulfill(content_type="application/zip", body=b"PK\x05\x06" + b"\x00" * 18))
    retry.focus()
    mock_page.evaluate("document.getElementById('memory-export-keepsake-btn').click()")
    expect(mock_page.locator("#memory-profile-toast-slot")).to_have_text("珍藏记忆包 (ZIP) 已开始下载")
    expect(retry).to_have_count(0)
    expect(retry).to_be_focused(timeout=6000)
    # Failing once more leaves the focus on "retry"; succeeding takes the notice away and hands the focus to the stage.
    retry.focus()
    with mock_page.expect_response("**/api/memory/overview/**"):
        mock_page.keyboard.press("Enter")
    expect(retry).to_be_focused()
    gate["mode"] = "serve"
    with mock_page.expect_response("**/api/memory/overview/**"):
        mock_page.keyboard.press("Enter")
    expect(retry).to_have_count(0)
    expect(stage).to_have_attribute("data-stage", "ask")
    assert stage.evaluate("node => node === document.activeElement || node.contains(document.activeElement)")


@pytest.mark.frontend
def test_memory_browser_related_memories_belong_to_the_latest_check(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """A question about one related memory outlives the forgetting of another; an empty or failed check clears the list; dismissed is dismissed."""
    overview = _profile_overview(corrections=0, reflections=0, duplicates=0)
    calls: list[tuple[str, dict]] = []
    hold: dict = {"on": False}
    asked: list = []
    _install_ready_memory_browser_routes(mock_page, seed_memory_file, overview_data=overview)
    _install_profile_writes(mock_page, overview, calls, hold)
    mock_page.route("**/api/memory/related/**", lambda route: asked.append(route))
    mock_page.goto(f"{running_server}/memory_browser?tab=profile")
    expect(_profile_stage(mock_page)).to_have_attribute("data-stage", "clear", timeout=10_000)
    _open_profile_list(mock_page, "about_you")
    banner = mock_page.locator("#memory-related-check-banner")
    two = {"success": True, "related": [
        {"kind": "fact", "id": "fact_a", "entity": "master", "text": "之前常喝冰美式提神"},
        {"kind": "fact", "id": "fact_b", "entity": "master", "text": "下午喝咖啡会睡不着"},
    ]}

    def edit(text: str, new_text: str) -> None:
        before = len(asked)
        row = _expand_profile_row(mock_page, text)
        row.get_by_role("button", name="修改", exact=True).click()
        row.locator("textarea").fill(new_text)
        row.get_by_role("button", name="保存", exact=True).click()
        _wait_until_parked(mock_page, {"parked": asked}, before + 1)

    edit("最近改喝燕麦拿铁", "最近改喝热可可")
    asked[-1].fulfill(json=two)
    first, second = (banner.locator(".profile-related-list > li").nth(i) for i in range(2))
    expect(second).to_contain_text("下午喝咖啡会睡不着")

    # One is on its way out; meanwhile the other is asked about. The answer to the first does not close that question.
    hold["on"] = True
    first.get_by_role("button", name="遗忘", exact=True).click()
    first.get_by_role("button", name="确认遗忘").click()
    _wait_until_parked(mock_page, hold)
    first.get_by_role("button", name="取消", exact=True).click()
    second.get_by_role("button", name="遗忘", exact=True).click()
    expect(second.get_by_role("button", name="确认遗忘")).to_be_visible()
    hold["on"] = False
    hold["parked"].pop()()
    expect(banner.locator(".profile-related-list > li")).to_have_count(1)
    expect(banner.get_by_role("button", name="确认遗忘")).to_be_visible()

    # The next check finds nothing: the list of the one before it goes. So it does when the check fails.
    edit("最近改喝热可可", "最近改喝红茶")
    expect(banner).to_be_visible()
    asked[-1].fulfill(json={"success": True, "related": []})
    expect(banner).to_have_count(0)
    edit("最近改喝红茶", "最近改喝绿茶")
    asked[-1].fulfill(json=two)
    expect(banner).to_be_visible()
    edit("最近改喝绿茶", "最近改喝白茶")
    asked[-1].fulfill(status=500, json={"success": False})
    expect(banner).to_have_count(0)

    # Dismissed while a newer check is still out: what that one brings does not come up any more.
    edit("最近改喝白茶", "最近改喝花茶")
    asked[-1].fulfill(json=two)
    expect(banner).to_be_visible()
    edit("最近改喝花茶", "最近改喝乌龙茶")
    banner.get_by_role("button", name="知道了").click()
    expect(banner).to_have_count(0)
    with mock_page.expect_response("**/api/memory/related/**"):
        asked[-1].fulfill(json=two)
    mock_page.evaluate("() => new Promise(done => setTimeout(done, 80))")
    expect(banner).to_have_count(0)


@pytest.mark.frontend
@pytest.mark.parametrize("size", [(1240, 560), (1000, 520), (1240, 470), (1240, 440)])
def test_memory_browser_imprint_letter_nav_stays_in_a_low_window(
    mock_page: Page, running_server: str, seed_memory_file, size,
):
    """In a window that is wide but low the three words of the journal's page nav are all inside it and can be pressed."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.emulate_media(reduced_motion="reduce")
    mock_page.set_viewport_size({"width": size[0], "height": size[1]})
    mock_page.goto(f"{running_server}/memory_browser")
    expect(_imprint_switch_word(mock_page, "letter")).to_be_visible(timeout=10_000)
    _turn_imprint_page(mock_page, "letter")
    words = mock_page.locator(".imprint-her-nav > button")
    expect(words).to_have_count(3)
    for word in words.all():
        box = word.bounding_box()
        assert box["y"] >= 0 and box["y"] + box["height"] <= size[1], (size, box)
    words.last.click()
    expect(words.last).to_have_attribute("aria-current", "true")
    # her card and her name are still there, not squeezed out by it
    for part in (".imprint-her-card", ".imprint-her-name"):
        assert mock_page.locator("#memory-panel-imprint").locator(part).bounding_box()["height"] >= 24, part


@pytest.mark.frontend
def test_memory_browser_search_survives_an_edit_and_drops_stale_results(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """Editing a found memory runs the same search again, and the rows from before the edit go away."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    old_record = {"kind": "persona", "id": "prom_1", "entity": "master", "text": "写入前的搜索结果"}
    queries: list[str] = []

    def search(route):
        queries.append(_request_json(route)["query"])
        if len(queries) == 1:
            route.fulfill(json={"success": True, "results": [old_record]})
        else:
            route.fulfill(status=503, json={"success": False, "error": "搜索暂不可用"})

    mock_page.route("**/api/memory/search/**", search)
    mock_page.route("**/api/memory/persona/edit", lambda route: route.fulfill(json={"success": True}))
    mock_page.goto(f"{running_server}/memory_browser?tab=profile")
    results = _open_profile_list(mock_page, "about_you")
    section = mock_page.locator("#memory-browse-section")
    search_input = section.get_by_role("searchbox")
    search_input.fill("燕麦拿铁")
    search_input.press("Enter")
    row = _expand_profile_row(mock_page, old_record["text"])
    row.get_by_role("button", name="修改", exact=True).click()
    row.locator("textarea").fill("写入后的内容")
    row.get_by_role("button", name="保存", exact=True).click()

    expect(results).to_contain_text("搜索暂不可用")
    expect(results.locator(".profile-item")).to_have_count(0)
    expect(section.locator(".profile-head-title")).to_have_text("搜索结果 (–)")
    expect(search_input).to_have_value("燕麦拿铁")
    assert queries == ["燕麦拿铁"] * 2


@pytest.mark.frontend
def test_memory_browser_slow_search_cannot_overwrite_a_newer_one(
    mock_page: Page, running_server: str, seed_memory_file,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    waiting = []

    def search(route):
        if _request_json(route)["query"] == "旧词":
            waiting.append(route)
        else:
            route.fulfill(json={"success": True, "results": [
                {"kind": "persona", "id": "rel_1", "entity": "relationship", "text": "新词的结果"},
            ]})

    mock_page.route("**/api/memory/search/**", search)
    mock_page.goto(f"{running_server}/memory_browser?tab=profile", wait_until="networkidle")
    results = _open_profile_list(mock_page, "about_you")
    search_input = mock_page.locator("#memory-search-input")
    search_input.fill("旧词")
    with mock_page.expect_request("**/api/memory/search/**"):
        search_input.press("Enter")
    # While it is on its way the results say so, and the search can be cleared.
    expect(results.locator(".memory-stage-note.is-loading")).to_have_text("加载中...")
    expect(mock_page.locator("#memory-browse-section .profile-head-title")).to_have_text("搜索结果 (…)")
    expect(mock_page.locator("#memory-search-clear")).to_be_visible()
    search_input.fill("新词")
    search_input.press("Enter")
    expect(results).to_contain_text("新词的结果")
    with mock_page.expect_response("**/api/memory/search/**"):
        waiting[0].fulfill(json={"success": True, "results": [
            {"kind": "persona", "id": "prom_1", "entity": "master", "text": "旧词的结果"},
        ]})
    mock_page.wait_for_load_state("networkidle")
    expect(results).to_contain_text("新词的结果")
    expect(results).not_to_contain_text("旧词的结果")
    # Deleting the query by hand leaves the search; so does picking a category.
    search_input.fill("")
    expect(results).to_contain_text("最近改喝燕麦拿铁")
    expect(mock_page.locator("#memory-search-clear")).to_have_count(0)


@pytest.mark.frontend
def test_memory_browser_side_window_opens_from_its_icons(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """The vault and the character card open next to every tab from the "manage" menu; Escape or the close button fold them back."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.route("**/api/visit/**", lambda route: route.fulfill(json={"ok": True, "peers": [], "items": []}))
    mock_page.set_viewport_size({"width": 1440, "height": 900})
    mock_page.goto(f"{running_server}/memory_browser?tab=profile", wait_until="networkidle")
    profile = mock_page.locator("#memory-panel-profile")
    expect(profile.get_by_text("性格温柔细心，喜欢泡茶和听雨声")).to_have_count(0)
    expect(profile.get_by_text("安全点", exact=False)).to_have_count(0)

    side = mock_page.locator("#memory-side")
    panel = side.locator("#memory-side-panel")
    close = side.locator("#memory-side-toggle")
    manage = mock_page.locator("#memory-manage-trigger")
    menu = mock_page.locator("#memory-manage-menu")
    card_entry = menu.get_by_role("button", name="角色初始设定")
    vault_entry = menu.get_by_role("button", name="记忆保险箱")
    # The icon rail on the right is gone: the four entries are the rows of the "manage" menu.
    expect(mock_page.locator(".memory-side-rail")).to_have_count(0)
    expect(menu).to_be_hidden()
    expect(panel).to_be_hidden()
    _open_manage_menu(mock_page)
    for name in ("记忆保险箱", "角色初始设定", "串门记忆", "导入记忆"):
        expect(menu.get_by_role("button", name=name)).to_be_visible()

    page_before = profile.bounding_box()
    card_entry.press("Enter")
    # Picking a row folds the menu and puts focus into the side window.
    expect(menu).to_be_hidden()
    expect(panel.get_by_role("heading", name="角色初始设定 1")).to_be_visible()
    expect(panel).to_be_focused()
    card = panel.locator(".memory-card-facts")
    expect(card.locator(".memory-card-locked")).to_contain_text("受保护，只能看")
    expect(card.locator(".memory-card-fact")).to_have_count(1)
    expect(card).to_contain_text("性格温柔细心，喜欢泡茶和听雨声")
    expect(card.get_by_role("button")).to_have_count(0)
    expect(panel.locator("#memory-vault-section")).to_be_hidden()
    expect(mock_page.locator("#memory-character-card-trigger")).to_have_attribute("aria-expanded", "true")
    # its corner button closes it and does nothing else: that is what it is called, on screen and read out
    expect(close).to_have_attribute("aria-label", "关闭")
    expect(close).to_have_attribute("title", "关闭")
    assert close.evaluate("button => [button.hasAttribute('aria-expanded'), button.disabled]") == [False, False]
    # It floats over the page at every width now (the page keeps its place), starts below the bar
    # and leaves "manage" uncovered, so the menu can be reached while it is open.
    assert profile.bounding_box() == page_before
    bar_box = manage.bounding_box()
    side_box = panel.bounding_box()
    assert side_box["y"] >= bar_box["y"] + bar_box["height"]
    assert side_box["x"] + side_box["width"] <= 1440
    assert side_box["y"] + side_box["height"] <= 900

    # The other row swaps the content, the same row folds it
    _open_manage_menu(mock_page)
    vault_entry.click()
    expect(panel.locator("#memory-vault-section")).to_be_visible()
    expect(card).to_be_hidden()
    mock_page.locator("#memory-tab-recent").click()
    expect(panel).to_be_visible()
    _open_manage_menu(mock_page)
    expect(vault_entry).to_have_attribute("aria-expanded", "true")
    vault_entry.click()
    expect(panel).to_be_hidden()
    expect(manage).to_be_focused()

    # Escape folds it and gives focus back to the button that leads to it (its row sits in the folded menu)
    _open_manage_menu(mock_page)
    vault_entry.click()
    panel.locator("#memory-snapshot-label-input").focus()
    mock_page.keyboard.press("Escape")
    expect(panel).to_be_hidden()
    expect(manage).to_be_focused()

    # A dialog opened over it goes first
    _open_manage_menu(mock_page)
    vault_entry.click()
    expect(panel).to_be_visible()
    _open_auxiliary_panel(mock_page, "visit")
    mock_page.keyboard.press("Escape")
    expect(mock_page.locator("#memory-visit-panel")).to_be_hidden()
    expect(panel).to_be_visible()
    expect(manage).to_be_focused()
    # The button in its own header folds it
    close.click()
    expect(panel).to_be_hidden()
    expect(manage).to_be_focused()

    # Narrow: the same, it lies over the page, whose width stays put
    mock_page.set_viewport_size({"width": 1100, "height": 720})
    mock_page.locator("#memory-tab-profile").click()
    before = profile.bounding_box()
    _open_manage_menu(mock_page)
    card_entry.click()
    expect(panel).to_be_visible()
    assert profile.bounding_box() == before
    assert panel.bounding_box()["x"] >= mock_page.locator(".editor").bounding_box()["x"]


@pytest.mark.frontend
def test_memory_browser_profile_tab_manual_corrections_and_directives(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    """Manual contradiction resolution, reflection confirmation, duplicate merge, and directives dispatch writes."""
    overview = _build_default_memory_overview()
    recorded_calls: list[tuple[str, dict]] = []
    _install_ready_memory_browser_routes(mock_page, seed_memory_file, overview_data=overview)
    _install_profile_writes(mock_page, overview, recorded_calls)

    mock_page.goto(f"{running_server}/memory_browser?tab=profile")
    acts = _ask_actions(mock_page)
    progress = _ask_progress(mock_page)
    toast = mock_page.locator("#memory-profile-toast-slot .memory-profile-toast")
    expect(progress).to_have_text("第 1 件，共 3 件", timeout=10_000)

    # 1. Resolve contradiction: the three answers it always had, "take the new one" being the lit one
    expect(acts.get_by_role("button")).to_have_text(["按新的更新", "保留原来的", "按编辑框合并"])
    assert _lit_buttons(mock_page) == ["按新的更新"]
    acts.get_by_role("button", name="按新的更新").click()
    expect(progress).to_have_text("第 2 件，共 3 件")
    expect(toast).to_have_text("已更新记忆")
    assert recorded_calls == [("correction/resolve", {
        "character_name": "测试猫娘",
        "correction_index": 0,
        "correction_id": None,
        "expected_old_text": "平时完全不吃辣",
        "expected_new_text": "最近开始尝试微辣川菜",
        "expected_entity": "master",
        "expected_scope": "",
        "expected_queued_at": "2026-11-20T19:30:00",
        "action": "keep_new",
        "merged_text": "最近开始尝试微辣川菜",
    })]

    # 2. Confirm pending reflection
    assert _lit_buttons(mock_page) == ["确实如此"]
    acts.get_by_role("button", name="确实如此").click()
    expect(progress).to_have_text("第 3 件，共 3 件")
    expect(toast).to_have_text("已确认这条印象")
    assert recorded_calls[-1] == ("reflection/review", {
        "character_name": "测试猫娘", "reflection_id": "ref_pending_1", "decision": "confirm",
    })

    # 3. Merge near-duplicate pair
    assert _lit_buttons(mock_page) == ["合并为一条"]
    acts.get_by_role("button", name="合并为一条").click()
    expect(_profile_stage(mock_page)).to_have_attribute("data-stage", "clear")
    expect(toast).to_have_text("已合并相似记忆")
    assert recorded_calls[-1] == ("duplicate/merge", {
        "character_name": "测试猫娘",
        "kind": "persona",
        "entity": "master",
        "keep_id": "prom_1",
        "drop_id": "prom_2",
        "merged_text": "现在早上更喜欢燕麦拿铁",
    })

    # 4. Toggle pin flag on a persona row: the action sits on the opened row, not behind a menu
    _open_profile_list(mock_page, "about_you")
    row = _expand_profile_row(mock_page, "最近改喝燕麦拿铁")
    with mock_page.expect_response("**/api/memory/persona/flags"):
        row.get_by_role("button", name="取消牢记").click()
    expect(toast).to_have_text("已取消牢记")
    assert recorded_calls[-1] == ("persona/flags", {
        "character_name": "测试猫娘", "entity": "master", "entry_id": "prom_1", "user_pinned": False,
    })

    # 5. Switch to Off-Limits Directives and add + remove one topic
    results = _open_profile_list(mock_page, "directives")
    directive_input = results.locator(".profile-rules-add input")
    expect(directive_input).to_be_visible()
    expect(directive_input).to_have_attribute("maxlength", "40")
    sent = len(recorded_calls)
    # Too short: it says so and sends nothing
    directive_input.fill("相")
    results.get_by_role("button", name="添加边界").click()
    expect(toast).to_have_text("请输入 2 到 40 个字的话题")
    expect(toast).to_have_class(re.compile(r"\bis-error\b"))
    assert len(recorded_calls) == sent
    directive_input.fill("相亲话题")
    directive_input.press("Enter")
    expect(toast).to_have_text("已添加禁提边界")
    expect(directive_input).to_have_value("")
    assert recorded_calls[-1][0] == "directive/add" and recorded_calls[-1][1].get("term") == "相亲话题"

    results.locator(".profile-topics > li", has_text="加班").get_by_role("button", name="解除").click()
    expect(toast).to_have_text("已解除禁提边界")
    assert recorded_calls[-1] == ("directive/remove", {"character_name": "测试猫娘", "term": "加班"})


@pytest.mark.frontend
def test_memory_browser_advanced_diagnostics_setting_leaves_the_health_card_as_it_was(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    """Advanced Memory Diagnostics persists and adds codes and the toolbox to the full report; the card's folding is the user's."""
    _use_classic_layout(mock_page)
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.set_viewport_size({"width": 1440, "height": 900})
    mock_page.goto(f"{running_server}/memory_browser")
    expect(mock_page.locator("#memory-panel-imprint .imprint-spread")).to_be_visible(timeout=10_000)

    _open_auxiliary_panel(mock_page, "settings")
    adv_checkbox = mock_page.locator("#advanced-diagnostics-toggle-checkbox")
    expect(adv_checkbox).not_to_be_checked()
    mock_page.locator("label.auto-review-toggle-btn[for='advanced-diagnostics-toggle-checkbox']").click()
    expect(adv_checkbox).to_be_checked()
    assert mock_page.evaluate("window.localStorage.getItem('neko_memory_advanced_diagnostics')") == "true"

    mock_page.keyboard.press("Escape")
    mock_page.locator("#memory-tab-profile").click()
    card = mock_page.locator("#memory-health-card")
    # Never folded by hand: it is open, as it is by default. The card itself reads the same as without the setting.
    expect(card).to_have_class(re.compile(r"\bis-open\b"))
    expect(card.locator(".profile-dim")).to_have_count(6)
    expect(card.locator(".profile-dim-find")).to_have_text(["1 处记忆冲突等你确认"])
    # The full report carries the finding codes and the developer tools.
    mock_page.locator(".profile-health-slot").get_by_role("button", name="完整诊断").click()
    report = mock_page.locator(f"{PROFILE} .profile-health")
    expect(report.locator(".profile-health-dim")).to_have_count(6)
    expect(report.locator(".profile-find").first).to_have_text("[N1] 1 处记忆冲突等你确认")
    expect(mock_page.locator("#memory-dev-tools-box")).to_be_visible()
    report.get_by_role("button", name="帮 TA 确认一下").click()

    # Folded by hand it stays folded: the setting does not open it again.
    card.locator(".profile-health-fold").click()
    expect(card).to_have_class(re.compile(r"\bis-folded\b"))
    mock_page.reload()
    expect(mock_page.locator("#memory-panel-imprint .imprint-spread")).to_be_visible(timeout=10_000)
    mock_page.locator("#memory-tab-profile").click()
    expect(card).to_have_class(re.compile(r"\bis-folded\b"))
    assert mock_page.evaluate("window.localStorage.getItem('neko_memory_advanced_diagnostics')") == "true"


@pytest.mark.frontend
def test_memory_browser_recent_bubble_double_click_inline_edit(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    """Double-clicking a recent chat bubble enables inline editing and preserves AI timestamp prefix on save."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    saved_payloads: list[dict] = []

    def capture_save(route):
        saved_payloads.append(_request_json(route) or {})
        route.fulfill(status=200, content_type="application/json", json={"success": True, "need_refresh": False})

    mock_page.unroute("**/api/memory/recent_file/save")
    mock_page.route("**/api/memory/recent_file/save", capture_save)

    mock_page.goto(f"{running_server}/memory_browser?tab=recent")
    ai_bubble = mock_page.locator(".chat-item[data-role='ai'] .chat-bubble")
    expect(ai_bubble).to_be_visible(timeout=10_000)

    ai_bubble.dblclick()
    inline_input = mock_page.locator(".chat-bubble-inline-input")
    expect(inline_input).to_be_visible()
    inline_input.fill("修正后的回复内容喵~")
    inline_input.blur()

    expect(ai_bubble).to_have_text("修正后的回复内容喵~")
    expect(mock_page.locator("#memory-unsaved-status")).to_be_visible()

    mock_page.locator("#save-memory-btn").click()
    mock_page.wait_for_timeout(200)
    assert len(saved_payloads) == 1
    ai_msgs = [m for m in saved_payloads[0].get("chat", []) if m.get("role") == "ai"]
    assert ai_msgs and ai_msgs[0]["text"] == "[20260101 Thu 12:00] 修正后的回复内容喵~"


@pytest.mark.frontend
def test_memory_browser_star_map_renders_constellations_and_manual_theme_refresh(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    """Imprint tab renders the interactive Canvas Memory Star Map and refreshes cluster themes only on click."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    label_calls: list[dict] = []

    def handle_label_clusters(route):
        label_calls.append(_request_json(route) or {})
        route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "success": True,
                "skipped": False,
                "labels": {"0": "早安咖啡时光", "1": "电影小宇宙"},
                "star_map": {
                    "character_name": "测试猫娘",
                    "ready": True,
                    "embedded_count": 16,
                    "min_required": 15,
                    "total_memories": 18,
                    "corpus_hash": "hash123",
                    "labels_source": "llm_cached",
                    "clusters": [
                        {"id": 0, "label": "早安咖啡时光", "fallback_label": "燕麦拿铁", "count": 8, "cx": -0.4, "cy": -0.2, "medoid_uid": "persona:master:prom_1", "samples": ["最近改喝燕麦拿铁"]},
                        {"id": 1, "label": "电影小宇宙", "fallback_label": "双人成行", "count": 8, "cx": 0.45, "cy": 0.3, "medoid_uid": "persona:relationship:rel_1", "samples": ["约定每周五晚上一起看电影"]},
                    ],
                    "points": [
                        {"uid": "persona:master:prom_1", "kind": "persona", "id": "prom_1", "entity": "master", "text": "最近改喝燕麦拿铁", "created_at": "2026-10-16T09:10:00", "strength": 3, "user_pinned": True, "x": -0.4, "y": -0.2, "cluster_id": 0, "neighbors": ["persona:relationship:rel_1"]},
                        {"uid": "persona:relationship:rel_1", "kind": "persona", "id": "rel_1", "entity": "relationship", "text": "约定每周五晚上一起看电影", "created_at": "2026-11-08T21:15:00", "strength": 3, "user_pinned": False, "x": 0.45, "y": 0.3, "cluster_id": 1, "neighbors": ["persona:master:prom_1"]},
                    ],
                },
            },
        )

    mock_page.route("**/api/memory/star_map/label_clusters/**", handle_label_clusters)
    mock_page.goto(f"{running_server}/memory_browser")

    canvas = mock_page.locator("#memory-starmap-card canvas.starmap-canvas")
    legend = mock_page.locator(".starmap-legend-pill")
    expect(canvas).to_be_visible(timeout=10_000)
    expect(legend).to_have_count(2)
    expect(mock_page.locator(SELECTED_MEMORY)).to_contain_text("燕麦拿铁")
    expect(legend.first).to_have_attribute("aria-pressed", "true")
    legend.last.click()
    expect(mock_page.locator(SELECTED_MEMORY)).to_contain_text("约定每周五晚上一起看电影")
    expect(legend.last).to_have_attribute("aria-pressed", "true")
    expect(legend.first).to_have_attribute("aria-pressed", "false")
    assert len(label_calls) == 0

    _refresh_star_cluster_names(mock_page)
    expect(mock_page.locator(".starmap-legend-pill").first).to_contain_text("早安咖啡时光", timeout=5_000)
    assert len(label_calls) == 1
    # the note saying so floats over the map, clear of the reminder's button on the right page
    toast = mock_page.locator("#memory-imprint-toast-slot .memory-profile-toast")
    expect(toast).to_be_visible()
    toast_box = toast.bounding_box()
    review_box = mock_page.locator(".imprint-page-map .imprint-attention-banner .nk-btn--primary").bounding_box()
    assert toast_box["x"] + toast_box["width"] <= review_box["x"]
    # The redraw keeps the star the user was looking at
    expect(mock_page.locator(SELECTED_MEMORY)).to_contain_text("约定每周五晚上一起看电影")

    # A theme switch repaints the canvas, once the camera and the first paint have settled
    mock_page.evaluate("window.nekoTheme.apply(false, {persist: false})")
    mock_page.wait_for_function(
        "() => { const now = document.querySelector('.starmap-canvas').toDataURL();"
        " const same = now === window.lastPaint; window.lastPaint = now; return same; }",
        polling=500,
    )
    before = canvas.evaluate("node => node.toDataURL()")
    mock_page.evaluate("window.nekoTheme.apply(true, {persist: false})")
    mock_page.wait_for_function(
        "before => document.querySelector('.starmap-canvas').toDataURL() !== before", arg=before,
    )


def _refresh_star_cluster_names(page: Page) -> None:
    """Press "refresh cluster names": the entry the imprint tab adds at the end of the manage menu."""
    slot = page.locator("#memory-manage-extra")
    if not slot.is_visible():
        page.locator("#memory-manage-trigger").click()
    slot.get_by_role("button", name="刷新星团名称").click()


# Every frame of the star map canvas: where each star is (starFrames), what it was drawn with (starMarks),
# and the cluster names written on it (starNames: the text, where its middle is, how wide and how large it is).
# A star is a dot (arcs) or a four-pointed path; its rays, glow, body and ring all share one centre.
# ink: how opaque its plain fills were, in drawing order: the body first, then the companion if it has one.
STAR_FRAMES_PROBE = """(() => {
    const proto = CanvasRenderingContext2D.prototype;
    const { clearRect, arc, moveTo, lineTo, bezierCurveTo, closePath, fill, fillText } = proto;
    window.starFrames = [];
    window.starMarks = [];
    window.starNames = [];
    const onMap = (ctx) => ctx.canvas.classList.contains('starmap-canvas');
    // a canvas reads a colour back as #rrggbb when it is opaque, and as rgba(r, g, b, a) otherwise
    const opacity = (colour) => (colour.startsWith('rgba') ? Number(colour.slice(colour.lastIndexOf(',') + 1, -1)) : 1);
    let pen = null;
    const star = (x, y) => {
        const frame = window.starFrames.at(-1);
        const last = frame.at(-1);
        if (!last || Math.abs(last[0] - x) > 0.01 || Math.abs(last[1] - y) > 0.01) {
            frame.push([x, y]);
            window.starMarks.at(-1).push({ arcs: 0, rays: [], star4: 0, companion: false, ink: [] });
        }
        return window.starMarks.at(-1).at(-1);
    };
    proto.clearRect = function (...args) {
        if (onMap(this)) {
            window.starFrames.push([]);
            window.starMarks.push([]);
            window.starNames.push([]);
        }
        return clearRect.apply(this, args);
    };
    proto.fill = function (...args) {
        // glows are gradients; the body of a star and its companion are plain colours
        const mark = onMap(this) && typeof this.fillStyle === 'string' && window.starMarks.at(-1).at(-1);
        if (mark) mark.ink.push(opacity(this.fillStyle));
        return fill.apply(this, args);
    };
    proto.fillText = function (text, x, y, ...args) {
        if (onMap(this)) {
            // written centred on (x, y): width is how wide the name is in the font it was written with
            window.starNames.at(-1).push({ text, x, y, width: this.measureText(text).width, size: parseFloat(this.font.match(/([0-9.]+)px/)[1]), ink: opacity(this.fillStyle) });
        }
        return fillText.call(this, text, x, y, ...args);
    };
    proto.arc = function (x, y, ...args) {
        // the glow (night only), the dot and the ring
        if (onMap(this)) star(x, y).arcs += 1;
        return arc.call(this, x, y, ...args);
    };
    proto.moveTo = function (x, y) {
        if (onMap(this)) pen = { x, y, curves: [] };
        return moveTo.call(this, x, y);
    };
    proto.lineTo = function (x, y) {
        // a ray is one straight stroke through the star, from tip to tip; links between stars are curves
        if (onMap(this) && pen) star((pen.x + x) / 2, (pen.y + y) / 2).rays.push(Math.hypot(x - pen.x, y - pen.y) / 2);
        return lineTo.call(this, x, y);
    };
    proto.bezierCurveTo = function (...args) {
        if (onMap(this) && pen) pen.curves.push(args);
        return bezierCurveTo.apply(this, args);
    };
    proto.closePath = function () {
        // a four-pointed star: four curves from the top tip round to the top tip; the first ends level with the centre
        if (onMap(this) && pen && pen.curves.length === 4) {
            const radius = pen.curves[0][5] - pen.y;
            // the tiny one sits beside the star drawn just before it and is not a star of its own
            if (radius < 4.5) window.starMarks.at(-1).at(-1).companion = true;
            else star(pen.x, pen.y + radius).star4 = radius;
        }
        pen = null;
        return closePath.call(this);
    };
})()"""


def _star_map_payload() -> dict:
    """Five clusters of stars huddled in the middle, the way the backend projects them."""
    points, clusters = [], []
    for cid, (cx, cy) in enumerate([(-0.5, -0.35), (0.5, -0.4), (-0.45, 0.45), (0.55, 0.4), (0.0, 0.0)]):
        uids = [f"s{cid}_{k}" for k in range(4)]
        for k, uid in enumerate(uids):
            points.append({
                "uid": uid, "id": uid, "kind": "persona", "entity": "master", "text": f"第 {cid} 团第 {k} 颗",
                "strength": k % 3 + 1, "x": cx + 0.12 * (k % 2) - 0.06, "y": cy + 0.1 * (k // 2) - 0.05,
                "cluster_id": cid, "neighbors": [u for u in uids if u != uid][:2],
            })
        clusters.append({"id": cid, "label": f"星团 {cid}", "count": 4, "cx": cx, "cy": cy, "medoid_uid": uids[0]})
    return {"success": True, "ready": True, "points": points, "clusters": clusters}


def _settle_star_map(page: Page) -> None:
    """Wait until the star map has stopped repainting (the camera and the lights have arrived)."""
    page.evaluate("window.lastCount = -1")
    page.wait_for_function(
        "() => { const n = window.starFrames.length;"
        " if (window.lastCount === n) return true; window.lastCount = n; return false; }",
        polling=200,
    )


def _assert_camera_is_on(members: list, picked: list, w: float, h: float) -> None:
    """The camera sits on a cluster: its bounding box is in the middle of the canvas, the picked star well inside."""
    xs, ys = [x for x, _ in members], [y for _, y in members]
    assert abs((min(xs) + max(xs)) / 2 - w / 2) <= w * 0.15
    assert abs((min(ys) + max(ys)) / 2 - h / 2) <= h * 0.15
    # 48px from every edge; half a pixel of slack for the arithmetic
    assert 47.5 <= picked[0] <= w - 47.5 and 47.5 <= picked[1] <= h - 47.5


@pytest.mark.frontend
@pytest.mark.parametrize("width,height", [(1080, 650), (1280, 720)])
def test_orbit_cluster_list_scroll_reaches_pager(
    mock_page: Page, running_server: str, seed_memory_file: Path, width: int, height: int,
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    payload = _star_map_payload()
    mock_page.route("**/api/memory/star_map/**", lambda route: route.fulfill(json=payload))
    mock_page.set_viewport_size({"width": width, "height": height})
    mock_page.goto(f"{running_server}/memory_browser")
    cluster = mock_page.locator("#memory-cluster-page")
    rows = cluster.locator(".cluster-page-list")
    rows.hover()
    rows.evaluate("n => { n.scrollTop = n.scrollHeight; }")
    mock_page.mouse.wheel(0, 400)
    buttons = cluster.locator(".cluster-page-pager button")
    expect(buttons).to_have_count(2)
    for button in buttons.all():
        expect(button).to_be_in_viewport(ratio=0.98)
    _assert_centers_reachable(buttons)


@pytest.mark.frontend
@pytest.mark.parametrize("width", [1440, 1100])
@pytest.mark.parametrize("reduced_motion", ["no-preference", "reduce"])
def test_memory_browser_star_map_frames_every_star_then_zooms_to_one_cluster(
    mock_page: Page, running_server: str, seed_memory_file, width, reduced_motion,
):
    """The first look shows every star; picking one puts the camera on its cluster, as close as the rule allows."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    payload = _star_map_payload()
    mock_page.route("**/api/memory/star_map/**", lambda route: route.fulfill(json=payload))
    mock_page.set_viewport_size({"width": width, "height": 1000})
    mock_page.emulate_media(reduced_motion=reduced_motion)
    mock_page.add_init_script(STAR_FRAMES_PROBE)
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    canvas = mock_page.locator(".starmap-canvas")
    canvas.scroll_into_view_if_needed()
    total = len(payload["points"])
    mock_page.wait_for_function("n => window.starFrames.at(-1)?.length === n", arg=total)
    w, h = canvas.evaluate("node => [node.clientWidth, node.clientHeight]")
    frame = "window.starFrames.at(-1)"
    legend = mock_page.locator(".starmap-legend-pill")

    def assert_inside(stars):
        for x, y in stars:
            assert 30 <= x <= w - 30 and 24 <= y <= h - 24

    def settle():
        _settle_star_map(mock_page)

    settle()
    initial = mock_page.evaluate(frame)
    assert_inside(initial)
    assert max(x for x, _ in initial) - min(x for x, _ in initial) > w * 0.7

    for cluster in range(5):
        frames_before = mock_page.evaluate("window.starFrames.length")
        legend.nth(cluster).click()
        settle()
        stars = mock_page.evaluate(frame)
        members = stars[cluster * 4:cluster * 4 + 4]
        assert_inside(members)
        # the legend picks the cluster's first star
        _assert_camera_is_on(members, members[0], w, h)
        spread = max(x for x, _ in members) - min(x for x, _ in members)
        home = initial[cluster * 4:cluster * 4 + 4]
        home_width = max(x for x, _ in home) - min(x for x, _ in home)
        home_height = max(y for _, y in home) - min(y for _, y in home)
        zoom = spread / home_width
        # the longer side of the cluster takes six tenths of the canvas's shorter side, capped at 2.6 times;
        # these clusters are four stars huddled together, so they stop at the cap
        wanted = min(2.6, max(1.0, 0.6 * min(w, h) / max(home_width, home_height)))
        assert wanted == 2.6
        assert zoom == pytest.approx(wanted, abs=0.01)
        moved = mock_page.evaluate("window.starFrames.length") - frames_before
        assert (moved > 4) == (reduced_motion == "no-preference")

    mock_page.get_by_role("button", name="重置视角").click()
    settle()
    for (x, y), (x0, y0) in zip(mock_page.evaluate(frame), initial):
        assert x == pytest.approx(x0, abs=0.5) and y == pytest.approx(y0, abs=0.5)

    # A drag moves the map by all of it, even when it arrives as a single move
    canvas.scroll_into_view_if_needed()
    box = canvas.bounding_box()
    blank = (box["x"] + w / 2, box["y"] + h * 0.3)
    mock_page.mouse.move(*blank)
    mock_page.mouse.down()
    mock_page.mouse.move(blank[0] + 60, blank[1])
    mock_page.mouse.up()
    assert mock_page.evaluate(frame)[0][0] == pytest.approx(initial[0][0] + 60, abs=0.5)
    mock_page.get_by_role("button", name="重置视角").click()
    settle()

    # A click on the canvas itself picks the star under it
    last = initial[-1]
    canvas.click(position={"x": last[0], "y": last[1]})
    expect(mock_page.locator(SELECTED_MEMORY)).to_have_text(payload["points"][-1]["text"])


@pytest.mark.frontend
def test_memory_browser_star_map_stays_on_the_picked_star_when_the_canvas_shrinks(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """A narrower window narrows the canvas; the star the user picked must not drift off."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    payload = _star_map_payload()
    mock_page.route("**/api/memory/star_map/**", lambda route: route.fulfill(json=payload))
    mock_page.set_viewport_size({"width": 1440, "height": 1000})
    mock_page.emulate_media(reduced_motion="reduce")
    mock_page.add_init_script(STAR_FRAMES_PROBE)
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    canvas = mock_page.locator(".starmap-canvas")
    total = len(payload["points"])
    mock_page.wait_for_function("n => window.starFrames.at(-1)?.length === n", arg=total)
    wide = canvas.evaluate("node => node.clientWidth")
    mock_page.locator(".starmap-legend-pill").nth(3).click()
    # the window itself, not a side panel: where the panels open from is not this test's business
    mock_page.set_viewport_size({"width": 1100, "height": 1000})
    mock_page.wait_for_function("w => document.querySelector('.starmap-canvas').clientWidth < w - 100", arg=wide)
    mock_page.wait_for_timeout(300)
    width, height = canvas.evaluate("node => [node.clientWidth, node.clientHeight]")
    stars = mock_page.evaluate("window.starFrames.at(-1)")
    # the camera is still on the cluster of the picked star (the fourth one), in the canvas as it is now
    _assert_camera_is_on(stars[12:16], stars[12], width, height)


def _camera_rule_payload() -> dict:
    """Three clusters the camera's rule treats differently: one as large as the map, one mid-sized, one tiny."""
    shapes = [
        # from corner to corner of the map: the camera cannot go further out than the overview
        [(-1.0, -1.0), (1.0, 1.0), (-1.0, 1.0), (1.0, -1.0)],
        # mid-sized: neither limit applies, so its longer side takes six tenths of the canvas's shorter side
        [(-0.2, -0.1), (0.3, 0.2), (0.3, -0.1), (-0.2, 0.2)],
        # two stars side by side: the camera stops at its closest
        [(0.6, 0.6), (0.62, 0.61)],
    ]
    points, clusters = [], []
    for cid, shape in enumerate(shapes):
        uids = [f"c{cid}_{k}" for k in range(len(shape))]
        for uid, (x, y) in zip(uids, shape):
            points.append({
                "uid": uid, "id": uid, "kind": "persona", "entity": "master", "text": f"记忆 {uid}",
                "strength": 1, "x": x, "y": y, "cluster_id": cid, "neighbors": [],
            })
        clusters.append({"id": cid, "label": f"星团 {cid}", "count": len(uids), "cx": 0, "cy": 0, "medoid_uid": uids[0]})
    return {"success": True, "ready": True, "points": points, "clusters": clusters}


@pytest.mark.frontend
def test_memory_browser_star_map_camera_goes_as_close_as_the_cluster_allows(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """Six tenths of the canvas's shorter side for the cluster, never closer than 2.6 times, never beyond the overview."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    payload = _camera_rule_payload()
    mock_page.route("**/api/memory/star_map/**", lambda route: route.fulfill(json=payload))
    mock_page.set_viewport_size({"width": 1440, "height": 1000})
    mock_page.emulate_media(reduced_motion="reduce")
    mock_page.add_init_script(STAR_FRAMES_PROBE)
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    canvas = mock_page.locator(".starmap-canvas")
    mock_page.wait_for_function("n => window.starFrames.at(-1)?.length === n", arg=len(payload["points"]))
    _settle_star_map(mock_page)
    w, h = canvas.evaluate("node => [node.clientWidth, node.clientHeight]")
    initial = mock_page.evaluate("window.starFrames.at(-1)")
    spans = [(0, 4), (4, 8), (8, 10)]

    def longer_side(stars):
        return max(max(x for x, _ in stars) - min(x for x, _ in stars), max(y for _, y in stars) - min(y for _, y in stars))

    seen = []
    for cluster, (start, end) in enumerate(spans):
        mock_page.locator(".starmap-legend-pill").nth(cluster).click()
        _settle_star_map(mock_page)
        stars = mock_page.evaluate("window.starFrames.at(-1)")
        _assert_camera_is_on(stars[start:end], stars[start], w, h)
        seen.append((longer_side(stars[start:end]) / longer_side(initial[start:end]), longer_side(stars[start:end]) / min(w, h)))

    (large_zoom, large_share), (mid_zoom, mid_share), (tiny_zoom, tiny_share) = seen
    # larger than six tenths of the canvas already: it stays at the overview's scale
    assert large_zoom == pytest.approx(1.0, abs=0.01) and large_share > 0.6
    # the rule itself
    assert 1.0 < mid_zoom < 2.6 and mid_share == pytest.approx(0.6, abs=0.01)
    # the cap: a tiny cluster is not blown up to fill the canvas
    assert tiny_zoom == pytest.approx(2.6, abs=0.01) and tiny_share < 0.1


@pytest.mark.frontend
def test_memory_browser_star_map_lights_one_cluster_only_while_the_camera_is_on_it(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """Opening shows the whole map evenly; the other clusters step back, and the line to the list is drawn, once a pick moved the camera."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    payload = _star_map_payload()
    for index, point in enumerate(payload["points"]):
        point["created_at"] = f"2026-11-{index + 1:02d}T10:00:00"
    mock_page.route("**/api/memory/star_map/**", lambda route: route.fulfill(json=payload))
    mock_page.set_viewport_size({"width": 1440, "height": 1000})
    mock_page.emulate_media(reduced_motion="reduce")
    mock_page.add_init_script(STAR_FRAMES_PROBE)
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    mock_page.wait_for_function("n => window.starFrames.at(-1)?.length === n", arg=len(payload["points"]))
    _settle_star_map(mock_page)
    page = mock_page.locator("#memory-cluster-page")
    reset = mock_page.get_by_role("button", name="重置视角")
    w, h = mock_page.locator(".starmap-canvas").evaluate("node => [node.clientWidth, node.clientHeight]")

    def bodies() -> list:
        return [mark["ink"][0] for mark in mock_page.evaluate("window.starMarks.at(-1)")]

    def names() -> dict:
        return {name["text"]: name for name in mock_page.evaluate("window.starNames.at(-1)")}

    def link() -> str:
        return mock_page.locator(".imprint-link path").get_attribute("d") or ""

    # opening: the latest memory of the first star's cluster is selected, which is the first row of the list;
    # the camera shows everything, every cluster is drawn at full strength, and no line crosses to the right page
    expect(mock_page.locator(SELECTED_MEMORY)).to_have_text("第 0 团第 3 颗")
    expect(page.locator(".cluster-page-item").first).to_have_class(re.compile(r"\bis-current\b"))
    assert page.locator(".cluster-page-list").evaluate("list => list.scrollTop") == 0
    expect(reset).to_be_hidden()
    assert min(bodies()) > 0.9
    assert link() == ""
    opening = names()
    assert sorted(opening) == [f"星团 {k}" for k in range(5)]
    assert all(name["ink"] == pytest.approx(0.9) for name in opening.values())
    assert opening["星团 0"]["size"] == 15 and {opening[f"星团 {k}"]["size"] for k in range(1, 5)} == {13}

    # a pick puts the camera on that cluster: the other clusters' stars step back, no name does, and the line is drawn
    mock_page.locator(".starmap-legend-pill").nth(2).click()
    _settle_star_map(mock_page)
    expect(reset).to_be_visible()
    inks = bodies()
    assert min(inks[8:12]) > 0.9
    assert max(inks[:8] + inks[12:]) == pytest.approx(0.49, abs=0.02)
    focused = names()
    # zoomed in, the name of the cluster the camera is on is still on the canvas, one size up
    assert focused["星团 2"]["size"] == 15
    assert 0 < focused["星团 2"]["x"] < w and 0 < focused["星团 2"]["y"] < h
    assert all(name["ink"] == pytest.approx(0.9) for name in focused.values())
    assert link().startswith("M")

    # 重置视角 goes back to the whole map: full strength everywhere and no line; what is selected stays
    reset.click()
    _settle_star_map(mock_page)
    assert min(bodies()) > 0.9
    assert link() == ""
    expect(mock_page.locator(SELECTED_MEMORY)).to_have_text("第 2 团第 0 颗")

    # the open row itself takes the camera to its cluster again
    page.locator(".cluster-page-item.is-current .cluster-page-row").click()
    _settle_star_map(mock_page)
    expect(reset).to_be_visible()
    assert link().startswith("M")
    assert max(bodies()[:8]) < 0.6


def _names_under(names: list, block: dict) -> list:
    """The cluster names of a frame whose box (written centred on x, y) reaches into a block of the canvas."""
    return [
        name["text"] for name in names
        if name["x"] + name["width"] / 2 > block["left"] and name["x"] - name["width"] / 2 < block["right"]
        and name["y"] + name["size"] / 2 > block["top"] and name["y"] - name["size"] / 2 < block["bottom"]
    ]


@pytest.mark.frontend
def test_memory_browser_star_map_writes_no_cluster_name_under_the_switch(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """The switch lies over the canvas's top left corner: no cluster name is written there, however the map is dragged or zoomed."""
    _use_classic_layout(mock_page)
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    payload = _star_map_payload()
    # and a cluster of one star: its name has only that star to stand by, above it, on it or below it
    payload["points"].append({
        "uid": "lone", "id": "lone", "kind": "persona", "entity": "master", "text": "孤零零的一颗",
        "strength": 1, "x": 0.2, "y": -0.12, "cluster_id": 5, "neighbors": [],
    })
    payload["clusters"].append({"id": 5, "label": "星团 5", "count": 1, "cx": 0.2, "cy": -0.12, "medoid_uid": "lone"})
    mock_page.route("**/api/memory/star_map/**", lambda route: route.fulfill(json=payload))
    mock_page.set_viewport_size({"width": 1440, "height": 1000})
    mock_page.emulate_media(reduced_motion="reduce")
    mock_page.add_init_script(STAR_FRAMES_PROBE)
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    canvas = mock_page.locator(".starmap-canvas")
    mock_page.wait_for_function("n => window.starFrames.at(-1)?.length === n", arg=len(payload["points"]))
    _settle_star_map(mock_page)
    box = canvas.bounding_box()
    w, h = canvas.evaluate("node => [node.clientWidth, node.clientHeight]")
    switch = mock_page.locator(IMPRINT_SWITCH).bounding_box()
    # the block the switch takes, in the canvas's own coordinates
    block = {
        "left": switch["x"] - box["x"], "top": switch["y"] - box["y"],
        "right": switch["x"] + switch["width"] - box["x"], "bottom": switch["y"] + switch["height"] - box["y"],
    }
    assert block["left"] >= 0 and block["top"] >= 0 and block["right"] < w / 2 and block["bottom"] < h / 2
    reset = mock_page.get_by_role("button", name="重置视角")
    labels = [cluster["label"] for cluster in payload["clusters"]]

    def names() -> list:
        return mock_page.evaluate("window.starNames.at(-1)")

    def drag_name_under_the_switch(label: str) -> list:
        # move the map by exactly as much as would put this name's middle on the middle of the switch
        name = next(item for item in names() if item["text"] == label)
        dx = (block["left"] + block["right"]) / 2 - name["x"]
        dy = (block["top"] + block["bottom"]) / 2 - name["y"]
        # press well inside the canvas, where the drag also ends inside it and away from the switch
        start = (box["x"] + w - 80, box["y"] + h - 120)
        mock_page.mouse.move(*start)
        mock_page.mouse.down()
        mock_page.mouse.move(start[0] + dx / 2, start[1] + dy / 2)
        mock_page.mouse.move(start[0] + dx, start[1] + dy)
        mock_page.mouse.up()
        _settle_star_map(mock_page)
        return names()

    opening = names()
    assert sorted(name["text"] for name in opening) == sorted(labels)
    assert _names_under(opening, block) == []

    # the whole map in view: each cluster in turn is dragged so that its name would land on the switch
    for label in labels:
        dragged = drag_name_under_the_switch(label)
        assert _names_under(dragged, block) == [], label
        # the name was not dropped: it took another of its places, or stepped just outside the block
        assert label in [name["text"] for name in dragged], label
        reset.click()
        _settle_star_map(mock_page)

    # and with the camera close on a cluster, whose name is a size larger
    for cluster in (0, 4):
        mock_page.locator(".starmap-legend-pill").nth(cluster).click()
        _settle_star_map(mock_page)
        assert next(name for name in names() if name["text"] == labels[cluster])["size"] == 15
        dragged = drag_name_under_the_switch(labels[cluster])
        assert _names_under(dragged, block) == [], labels[cluster]
        assert labels[cluster] in [name["text"] for name in dragged]
        reset.click()
        _settle_star_map(mock_page)

    # the stars themselves are drawn there as anywhere else. The lone star, dragged onto the middle of the switch:
    # every place its name could take (on it, just above, just below) is now inside the block, so the name
    # steps just outside the block instead, and is still written
    lone = len(payload["points"]) - 1
    star = mock_page.evaluate("window.starFrames.at(-1)")[lone]
    start = (box["x"] + w - 80, box["y"] + h - 120)
    mock_page.mouse.move(*start)
    mock_page.mouse.down()
    mock_page.mouse.move(start[0] + (block["left"] + block["right"]) / 2 - star[0], start[1] + (block["top"] + block["bottom"]) / 2 - star[1])
    mock_page.mouse.up()
    _settle_star_map(mock_page)
    moved = mock_page.evaluate("window.starFrames.at(-1)")
    assert len(moved) == len(payload["points"])
    assert block["left"] < moved[lone][0] < block["right"] and block["top"] < moved[lone][1] < block["bottom"]
    drawn = names()
    assert _names_under(drawn, block) == []
    stepped = next(name for name in drawn if name["text"] == "星团 5")
    # just outside: within a line's height of the block, not somewhere across the canvas
    gap_below = stepped["y"] - stepped["size"] / 2 - block["bottom"]
    gap_right = stepped["x"] - stepped["width"] / 2 - block["right"]
    assert 0 <= max(gap_below, gap_right) <= 24


@pytest.mark.frontend
def test_memory_browser_star_map_wheel_is_left_to_a_page_that_has_to_scroll(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """Stacked in a narrow window the wheel over the map scrolls the page and Ctrl + wheel zooms; side by side the wheel zooms."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    payload = _star_map_payload()
    mock_page.route("**/api/memory/star_map/**", lambda route: route.fulfill(json=payload))
    mock_page.emulate_media(reduced_motion="reduce")
    mock_page.set_viewport_size({"width": 720, "height": 560})
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    canvas = mock_page.locator(".starmap-canvas")
    expect(canvas).to_be_visible(timeout=10_000)
    map_page = mock_page.locator(".imprint-page-map")
    reset = mock_page.get_by_role("button", name="重置视角")
    # the map and the list are stacked and do not fit: the page they are on scrolls
    assert map_page.evaluate("node => node.scrollHeight > node.clientHeight")

    def point_at_the_canvas() -> None:
        # its lower part: once the page has scrolled, the top of the canvas is under the tabs
        box = canvas.bounding_box()
        mock_page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] - 40)

    point_at_the_canvas()
    mock_page.mouse.wheel(0, 100)
    mock_page.wait_for_function("() => document.querySelector('.imprint-page-map').scrollTop > 0")
    mock_page.wait_for_timeout(400)
    scrolled = map_page.evaluate("node => node.scrollTop")
    expect(reset).to_be_hidden()

    # with Ctrl held (a pinch on a touchpad arrives the same way) the wheel zooms the map and the page stays put
    point_at_the_canvas()
    mock_page.keyboard.down("Control")
    mock_page.mouse.wheel(0, -100)
    mock_page.keyboard.up("Control")
    expect(reset).to_be_visible()
    mock_page.wait_for_timeout(400)
    assert map_page.evaluate("node => node.scrollTop") == scrolled

    # side by side nothing around the map scrolls, and the wheel over it zooms as it always did
    mock_page.set_viewport_size({"width": 1280, "height": 800})
    reset.click()
    expect(reset).to_be_hidden()
    assert map_page.evaluate("node => node.scrollHeight <= node.clientHeight + 1")
    point_at_the_canvas()
    mock_page.mouse.wheel(0, -100)
    expect(reset).to_be_visible()


@pytest.mark.frontend
def test_memory_browser_star_map_leaves_an_upright_swipe_to_a_page_that_has_to_scroll(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """Stacked in a narrow window a finger sliding up over the map scrolls the page, sideways it drags the map, a tap picks; side by side every swipe is the map's."""
    context = mock_page.context.browser.new_context(
        has_touch=True, viewport={"width": 720, "height": 560}, reduced_motion="reduce",
    )
    try:
        _install_ready_memory_browser_routes(context, seed_memory_file)
        payload = _star_map_payload()
        context.route("**/api/memory/star_map/**", lambda route: route.fulfill(json=payload))
        context.add_init_script(STAR_FRAMES_PROBE)
        page = context.new_page()
        page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
        canvas = page.locator(".starmap-canvas")
        expect(canvas).to_be_visible(timeout=10_000)
        page.wait_for_function("n => window.starFrames.at(-1)?.length === n", arg=len(payload["points"]))
        map_page = page.locator(".imprint-page-map")
        # "reset view", found by where it sits: this context has its own language
        reset = page.locator(".starmap-canvas-controls button")
        expect(reset).to_have_count(1)
        finger = context.new_cdp_session(page)

        def swipe(across: int, upright: int) -> None:
            # a finger put down on the lower part of the canvas, moved by this much (negative: left, up), lifted
            box = canvas.bounding_box()
            x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] * 0.7
            steps = 16

            def touch(kind: str, points: list) -> None:
                finger.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": points})

            touch("touchStart", [{"x": x, "y": y, "id": 1}])
            for step in range(1, steps + 1):
                page.wait_for_timeout(16)
                touch("touchMove", [{"x": x + across * step / steps, "y": y + upright * step / steps, "id": 1}])
            page.wait_for_timeout(30)
            touch("touchEnd", [])
            page.wait_for_timeout(300)

        # stacked, the page the map is on has to scroll: an upright swipe that starts on the canvas is the page's
        assert map_page.evaluate("node => node.scrollHeight > node.clientHeight")
        assert canvas.evaluate("node => getComputedStyle(node).touchAction") == "pan-y"
        stars = page.evaluate("window.starFrames.at(-1)")
        swipe(0, -160)
        assert map_page.evaluate("node => node.scrollTop") > 0
        # ... and the map was left alone by it. The finger moved a little before the browser took the gesture
        # over; that little drag is undone, so no star has moved and there is nothing to reset
        expect(reset).to_be_hidden()
        assert page.evaluate("window.starFrames.at(-1)") == stars

        # sideways the finger drags the map, and the page stays where it is
        map_page.evaluate("node => { node.scrollTop = 0; }")
        swipe(-120, 0)
        expect(reset).to_be_visible()
        assert map_page.evaluate("node => node.scrollTop") == 0
        reset.click()
        expect(reset).to_be_hidden()

        # a tap on a star still picks it
        box = canvas.bounding_box()
        star_x, star_y = page.evaluate("window.starFrames.at(-1)")[4]
        page.touchscreen.tap(box["x"] + star_x, box["y"] + star_y)
        expect(page.locator(SELECTED_MEMORY)).to_have_text("第 1 团第 0 颗")

        # side by side nothing around the map scrolls: every swipe on the canvas is the map's, as before
        page.set_viewport_size({"width": 1280, "height": 800})
        reset.click()
        expect(reset).to_be_hidden()
        assert canvas.evaluate("node => getComputedStyle(node).touchAction") == "none"
        swipe(0, -160)
        expect(reset).to_be_visible()
    finally:
        context.close()


@pytest.mark.frontend
def test_memory_browser_star_map_drag_belongs_to_the_first_finger(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """A second finger on the canvas neither ends the first one's drag nor picks a star when it is lifted."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    payload = _star_map_payload()
    mock_page.route("**/api/memory/star_map/**", lambda route: route.fulfill(json=payload))
    mock_page.set_viewport_size({"width": 1280, "height": 900})
    mock_page.emulate_media(reduced_motion="reduce")
    mock_page.add_init_script(STAR_FRAMES_PROBE)
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    canvas = mock_page.locator(".starmap-canvas")
    mock_page.wait_for_function("n => window.starFrames.at(-1)?.length === n", arg=len(payload["points"]))
    _settle_star_map(mock_page)
    picked = mock_page.locator(SELECTED_MEMORY).inner_text()
    other = next(i for i, point in enumerate(payload["points"]) if point["text"] != picked and i > 3)

    def finger(kind: str, primary: bool, x: float, y: float) -> None:
        canvas.evaluate(
            """(canvas, [kind, primary, x, y]) => {
                const box = canvas.getBoundingClientRect();
                canvas.dispatchEvent(new PointerEvent(kind, {
                    pointerId: primary ? 7 : 8, isPrimary: primary, pointerType: 'touch', bubbles: true, cancelable: true,
                    clientX: box.left + x, clientY: box.top + y,
                }));
            }""",
            [kind, primary, x, y],
        )

    start = mock_page.evaluate("window.starFrames.at(-1)[0]")
    finger("pointerdown", True, 300, 300)
    finger("pointermove", True, 340, 300)
    star_x, star_y = mock_page.evaluate("window.starFrames.at(-1)")[other]
    finger("pointerdown", False, star_x, star_y)
    finger("pointermove", False, star_x + 90, star_y + 90)
    finger("pointerup", False, star_x, star_y)
    finger("pointercancel", False, star_x, star_y)
    finger("pointermove", True, 380, 300)
    finger("pointerup", True, 380, 300)
    end = mock_page.evaluate("window.starFrames.at(-1)[0]")
    assert end[0] - start[0] == pytest.approx(80, abs=1) and end[1] - start[1] == pytest.approx(0, abs=1)
    expect(mock_page.locator(SELECTED_MEMORY)).to_have_text(picked)


@pytest.mark.frontend
def test_memory_browser_star_map_camera_finishes_when_a_swipe_that_stopped_it_is_taken_over(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """A drag stops the camera on its way to a cluster; if the browser then takes the gesture, the camera goes where it was going."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    payload = _star_map_payload()
    mock_page.route("**/api/memory/star_map/**", lambda route: route.fulfill(json=payload))
    mock_page.set_viewport_size({"width": 1280, "height": 900})
    mock_page.emulate_media(reduced_motion="no-preference")
    mock_page.add_init_script(STAR_FRAMES_PROBE)
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    canvas = mock_page.locator(".starmap-canvas")
    mock_page.wait_for_function("n => window.starFrames.at(-1)?.length === n", arg=len(payload["points"]))
    _settle_star_map(mock_page)
    legend = mock_page.locator(".starmap-legend-pill")
    frame = "window.starFrames.at(-1)"

    def pointer(kind: str, across: int = 0) -> None:
        canvas.evaluate(
            """(canvas, [kind, across]) => {
                const box = canvas.getBoundingClientRect();
                canvas.dispatchEvent(new PointerEvent(kind, {
                    pointerId: 7, pointerType: 'touch', isPrimary: true, bubbles: true, cancelable: true,
                    clientX: box.left + box.width / 2 + across, clientY: box.top + box.height * 0.6,
                }));
            }""",
            [kind, across],
        )

    # where the camera belongs for that cluster, once it has been let there undisturbed
    legend.nth(2).click()
    _settle_star_map(mock_page)
    there = mock_page.evaluate(frame)
    mock_page.locator(".starmap-canvas-controls button").click()
    _settle_star_map(mock_page)

    # the same again, and a finger drags the map while the camera is still on its way: all of it in the page, so that
    # nothing but a few frames passes between the click and the drag
    halfway = mock_page.evaluate(
        """
        async () => {
            const canvas = document.querySelector('.starmap-canvas');
            const box = canvas.getBoundingClientRect();
            const finger = (kind, across) => canvas.dispatchEvent(new PointerEvent(kind, {
                pointerId: 7, pointerType: 'touch', isPrimary: true, bubbles: true, cancelable: true,
                clientX: box.left + box.width / 2 + across, clientY: box.top + box.height * 0.6,
            }));
            const start = window.starFrames.at(-1)[0][0];
            document.querySelectorAll('.starmap-legend-pill')[2].click();
            for (let frame = 0; frame < 60 && Math.abs(window.starFrames.at(-1)[0][0] - start) <= 1; frame += 1) {
                await new Promise(done => requestAnimationFrame(done));
            }
            const onTheWay = window.starFrames.at(-1)[0][0];
            finger('pointerdown', 0);
            finger('pointermove', 24);
            finger('pointercancel', 24);
            return [start, onTheWay];
        }
        """
    )
    assert abs(halfway[0] - there[0][0]) > 5
    assert abs(halfway[1] - there[0][0]) > 2, "the camera had arrived before it could be interrupted"
    _settle_star_map(mock_page)
    for (x, y), (want_x, want_y) in zip(mock_page.evaluate(frame), there):
        assert x == pytest.approx(want_x, abs=0.5) and y == pytest.approx(want_y, abs=0.5)

    # a view the user arranged by hand is put back as it was, not sent to the cluster
    pointer("pointerdown")
    pointer("pointermove", 90)
    pointer("pointerup", 90)
    arranged = mock_page.evaluate(frame)
    assert abs(arranged[0][0] - there[0][0]) > 50
    pointer("pointerdown")
    pointer("pointermove", -40)
    assert mock_page.evaluate(frame)[0][0] == pytest.approx(arranged[0][0] - 40, abs=0.5)
    pointer("pointercancel")
    for (x, y), (want_x, want_y) in zip(mock_page.evaluate(frame), arranged):
        assert x == pytest.approx(want_x, abs=0.5) and y == pytest.approx(want_y, abs=0.5)


def _one_cluster_across_the_canvas_payload() -> dict:
    """A cluster whose stars reach every edge of the map, its named star dead centre, and a small cluster inside it."""
    wide = [(-1.0, -1.0), (1.0, -1.0), (-1.0, 1.0), (1.0, 1.0), (0.0, 0.0)]
    small = [(0.3, 0.25), (0.4, 0.32)]
    points = [
        {
            "uid": f"{name}{k}", "id": f"{name}{k}", "kind": "persona", "entity": "master",
            "text": f"{label}第 {k} 颗", "strength": 2, "x": x, "y": y, "cluster_id": cid, "neighbors": [],
            "created_at": f"2026-11-{cid * 10 + k + 1:02d}T10:00:00",
        }
        for cid, (name, label, spots) in enumerate([("w", "大星团", wide), ("n", "小星团", small)])
        for k, (x, y) in enumerate(spots)
    ]
    clusters = [
        {"id": 0, "label": "大星团", "count": len(wide), "cx": 0, "cy": 0, "medoid_uid": "w4"},
        {"id": 1, "label": "小星团", "count": len(small), "cx": 0.35, "cy": 0.28, "medoid_uid": "n0"},
    ]
    return {"success": True, "ready": True, "points": points, "clusters": clusters}


@pytest.mark.frontend
def test_memory_browser_star_map_offers_the_way_out_of_a_cluster_the_camera_did_not_move_for(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """A cluster that already fills the canvas is picked without the camera moving at all: "reset view" is there all the same."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    payload = _one_cluster_across_the_canvas_payload()
    mock_page.route("**/api/memory/star_map/**", lambda route: route.fulfill(json=payload))
    mock_page.set_viewport_size({"width": 1440, "height": 1000})
    mock_page.emulate_media(reduced_motion="reduce")
    mock_page.add_init_script(STAR_FRAMES_PROBE)
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    mock_page.wait_for_function("n => window.starFrames.at(-1)?.length === n", arg=len(payload["points"]))
    _settle_star_map(mock_page)
    reset = mock_page.get_by_role("button", name="重置视角")

    def stars() -> list:
        # where every star is on the canvas: x, y, x, y, ...
        return [coordinate for star in mock_page.evaluate("window.starFrames.at(-1)") for coordinate in star]

    def bodies() -> list:
        return [mark["ink"][0] for mark in mock_page.evaluate("window.starMarks.at(-1)")]

    # opening: the whole map, every star at full strength, nothing to reset
    opening = stars()
    expect(reset).to_be_hidden()
    assert min(bodies()) > 0.9

    # the legend picks the big cluster by its named star, which sits dead centre: the camera is already where
    # it would go (the overview), so no star moves ...
    mock_page.locator(".starmap-legend-pill").nth(0).click()
    _settle_star_map(mock_page)
    expect(mock_page.locator(SELECTED_MEMORY)).to_have_text("大星团第 4 颗")
    assert stars() == pytest.approx(opening, abs=0.01)
    # ... yet the camera is on that cluster now: the other one has stepped back, and there is a way out
    assert max(bodies()[5:]) == pytest.approx(0.49, abs=0.02)
    expect(reset).to_be_visible()
    reset.click()
    _settle_star_map(mock_page)
    expect(reset).to_be_hidden()
    assert min(bodies()) > 0.9
    assert stars() == pytest.approx(opening, abs=0.01)


@pytest.mark.frontend
@pytest.mark.parametrize("width", [720, 1280])
def test_memory_browser_star_map_legend_fades_out_where_it_does_not_fit(
    mock_page: Page, running_server: str, seed_memory_file, width,
):
    """A legend longer than its row fades out over a stretch wider than its margin; scrolled to its end, the last entry is whole."""
    _use_classic_layout(mock_page)
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    payload = _star_map_payload()
    for cluster in payload["clusters"]:
        cluster["label"] = f"名字相当长的一个星团 {cluster['id']} 号"
    mock_page.route("**/api/memory/star_map/**", lambda route: route.fulfill(json=payload))
    mock_page.emulate_media(reduced_motion="reduce")
    mock_page.set_viewport_size({"width": width, "height": 800})
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    legend = mock_page.locator("#memory-starmap-host .starmap-legend")
    expect(legend).to_be_visible(timeout=10_000)

    def measure() -> dict:
        return legend.evaluate(
            """
            legend => {
                const style = getComputedStyle(legend);
                const box = legend.getBoundingClientRect();
                const entries = Array.from(legend.children, node => node.getBoundingClientRect());
                const current = legend.querySelector('[aria-pressed="true"]').getBoundingClientRect();
                return {
                    margin: parseFloat(style.paddingLeft),
                    fadeAtTheEnd: parseFloat(style.paddingRight),
                    mask: style.maskImage || style.webkitMaskImage,
                    doesNotFit: legend.scrollWidth > legend.clientWidth,
                    firstStartsAt: entries[0].left - box.left,
                    lastEndsBefore: box.right - entries.at(-1).right,
                    currentFromStart: current.left - box.left,
                    currentBeforeEnd: box.right - current.right,
                };
            }
            """
        )

    opening = measure()
    assert opening["doesNotFit"]
    # the margin follows the page (24px below 1080 wide, 32px from there); the fade at the end is twice as wide
    assert opening["margin"] == (32 if width >= 1080 else 24)
    assert opening["fadeAtTheEnd"] == 2 * opening["margin"]
    assert f"rgb(0, 0, 0) {opening['margin']:g}px" in opening["mask"]
    assert f"calc(100% - {opening['fadeAtTheEnd']:g}px)" in opening["mask"]
    # not scrolled, the first entry starts right after the margin: nothing of it is in the fade
    assert opening["firstStartsAt"] == pytest.approx(opening["margin"], abs=0.5)

    # the right page's footer turns to the next cluster, and each time that cluster's entry in the legend is
    # brought into sight: clear of the margin at the start and of the wider fade at the end
    for index in range(1, len(payload["clusters"])):
        mock_page.locator("#memory-cluster-page .cluster-page-next").click()
        expect(mock_page.locator(".starmap-legend-pill").nth(index)).to_have_attribute("aria-pressed", "true")
        turned = measure()
        assert turned["currentFromStart"] >= turned["margin"] - 1, index
        assert turned["currentBeforeEnd"] >= turned["fadeAtTheEnd"] - 1, index
    # some of those entries had to be scrolled to
    assert legend.evaluate("legend => legend.scrollLeft") > 0
    # scrolled to the very end, the last entry stops where the fade begins
    legend.evaluate("legend => { legend.scrollLeft = legend.scrollWidth; }")
    assert measure()["lastEndsBefore"] == pytest.approx(opening["fadeAtTheEnd"], abs=1)

    # walked with Tab alone (nothing picked), the browser scrolls the legend itself: every entry stops whole,
    # between the two faded ends, on the way there and on the way back
    entries = len(payload["clusters"])
    legend.evaluate("legend => { legend.scrollLeft = 0; }")
    mock_page.locator(".starmap-legend-pill").first.focus()

    def focused_entry_is_whole(index: int) -> None:
        mock_page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
        at, from_start, before_end = legend.evaluate(
            """legend => {
                const box = legend.getBoundingClientRect();
                const entry = document.activeElement.getBoundingClientRect();
                return [Array.from(legend.children).indexOf(document.activeElement), entry.left - box.left, box.right - entry.right];
            }"""
        )
        assert at == index
        assert from_start >= opening["margin"] - 1, (index, from_start)
        assert before_end >= opening["fadeAtTheEnd"] - 1, (index, before_end)

    focused_entry_is_whole(0)
    for index in range(1, entries):
        mock_page.keyboard.press("Tab")
        focused_entry_is_whole(index)
    assert legend.evaluate("legend => legend.scrollLeft") > 0
    for index in range(entries - 2, -1, -1):
        mock_page.keyboard.press("Shift+Tab")
        focused_entry_is_whole(index)


def _star_rules_payload() -> dict:
    """One star of every kind the drawing rules tell apart, and two more three-star ones to compare rays."""
    def noted(days_ago: int) -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - days_ago * 86400))

    kinds = [
        # uid, strength, kept by the user, noted how many days ago
        ("first", 1, False, 40),
        ("one", 1, False, 40),
        ("two", 2, False, 40),
        ("three", 3, False, 40),
        ("three_b", 3, False, 40),
        ("three_c", 3, False, 40),
        ("kept_one", 1, True, 40),
        ("kept_three", 3, True, 40),
        # the latest of the cluster: selected when the map opens, so it carries the ring
        ("this_week", 1, False, 2),
    ]
    points = [
        {
            "uid": uid, "id": uid, "kind": "persona", "entity": "master", "text": f"记忆 {uid}",
            "strength": strength, "user_pinned": kept, "created_at": noted(days_ago),
            "x": -0.6 + 0.15 * index, "y": 0.3 if index % 2 else -0.3, "cluster_id": 0, "neighbors": [],
        }
        for index, (uid, strength, kept, days_ago) in enumerate(kinds)
    ]
    clusters = [{"id": 0, "label": "星团", "count": len(points), "cx": 0, "cy": 0, "medoid_uid": "first"}]
    return {"success": True, "ready": True, "points": points, "clusters": clusters}


@pytest.mark.frontend
@pytest.mark.parametrize("dark", [False, True])
def test_memory_browser_star_map_draws_each_star_by_its_rules(
    mock_page: Page, running_server: str, seed_memory_file, dark,
):
    """Strength, "kept" and "noted this week" each change how a star is drawn; by day nothing glows."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    payload = _star_rules_payload()
    mock_page.route("**/api/memory/star_map/**", lambda route: route.fulfill(json=payload))
    mock_page.set_viewport_size({"width": 1440, "height": 1000})
    mock_page.emulate_media(reduced_motion="reduce")
    mock_page.add_init_script(STAR_FRAMES_PROBE)
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    uids = [point["uid"] for point in payload["points"]]
    mock_page.wait_for_function("n => window.starFrames.at(-1)?.length === n", arg=len(uids))

    def last_frame() -> dict:
        # the pointer leaving the canvas repaints the map there and then
        mock_page.locator(".starmap-canvas").dispatch_event("pointerleave")
        marks = mock_page.evaluate("window.starMarks.at(-1)")
        assert len(marks) == len(uids)
        return dict(zip(uids, marks))

    mock_page.evaluate("dark => window.nekoTheme.apply(dark, {persist: false})", dark)
    marks = last_frame()
    glow = 1 if dark else 0  # at night a tight glow sits behind the body; by day there is none

    # a dot for an ordinary star, a four-pointed star for one the user asked to keep
    for uid in ("first", "one", "two", "three", "three_b", "three_c"):
        assert marks[uid]["arcs"] == glow + 1 and marks[uid]["star4"] == 0, uid
    assert marks["this_week"]["arcs"] == glow + 2  # its dot and the selection ring
    for uid in ("kept_one", "kept_three"):
        assert marks[uid]["arcs"] == glow and marks[uid]["star4"] > 4.5, uid

    # rays: none on one star, long ones on three, short ones on two at night only
    for uid in ("first", "one", "kept_one", "this_week"):
        assert marks[uid]["rays"] == [], uid
    for uid in ("three", "three_b", "three_c", "kept_three"):
        across, upright = marks[uid]["rays"]
        assert upright > across * 1.1, uid
    if dark:
        short, _upright = marks["two"]["rays"]
        assert short < marks["three"]["rays"][0] * 0.6
    else:
        assert marks["two"]["rays"] == []

    # each star's rays differ a little by its id, and a star is drawn the same way every time
    assert len({round(marks[uid]["rays"][0], 2) for uid in ("three", "three_b", "three_c")}) > 1
    assert last_frame() == marks

    # only the memory noted within the last seven days carries the small companion
    assert [uid for uid in uids if marks[uid]["companion"]] == ["this_week"]


@pytest.mark.frontend
def test_memory_browser_star_map_says_when_it_fails_and_retries(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """A star map that cannot be fetched says so and offers a retry, instead of loading forever."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    payload = _star_map_payload()
    pending: list = []
    mock_page.route("**/api/memory/star_map/**", lambda route: pending.append(route))
    mock_page.goto(f"{running_server}/memory_browser")
    host = mock_page.locator("#memory-starmap-host")

    def answer(**response) -> None:
        mock_page.wait_for_function("() => true")  # let the page send what it is about to send
        for _ in range(50):
            if pending:
                break
            mock_page.wait_for_timeout(100)
        assert pending
        while pending:
            pending.pop().fulfill(**response)

    expect(host.get_by_role("status")).to_have_text("正在展开星图", timeout=10_000)
    answer(status=500, json={"success": False, "error": "embedding store is busy"})
    expect(host.get_by_role("alert")).to_contain_text("星图没能加载出来")
    expect(host.locator("canvas")).to_have_count(0)

    host.get_by_role("button", name="重试").click()
    expect(host.get_by_role("status")).to_have_text("正在展开星图")
    answer(json=payload)
    expect(host.locator("canvas.starmap-canvas")).to_be_visible()
    expect(host.get_by_role("alert")).to_have_count(0)
    expect(mock_page.locator(".starmap-legend-pill")).to_have_count(len(payload["clusters"]))


@pytest.mark.frontend
def test_memory_browser_star_map_cold_start_shows_progress_only(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """Under the threshold there is no map yet: a title with the count, a progress bar, and nothing to pick."""
    _use_classic_layout(mock_page)
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.route("**/api/memory/star_map/**", lambda route: route.fulfill(json={
        "success": True, "ready": False, "embedded_count": 6, "min_required": 15, "clusters": [], "points": [],
    }))
    mock_page.goto(f"{running_server}/memory_browser")
    panel = mock_page.locator("#memory-panel-imprint")
    # no map to open on yet: the panel opens on her letter, with a line under it saying the map is still growing
    expect(panel).to_have_attribute("data-imprint-page", "letter", timeout=10_000)
    # the switch is whole all the same: both words, the letter page's one marked
    assert mock_page.locator(f"{IMPRINT_SWITCH} > button").all_text_contents() == ["星图", "手账"]
    expect(_imprint_switch_word(mock_page, "letter")).to_have_attribute("aria-current", "page")
    expect(_imprint_switch_word(mock_page, "map")).not_to_have_attribute("aria-current", "page")
    growing = panel.locator(".imprint-letter-growing")
    expect(growing).to_contain_text("6 / 15")
    expect(growing.get_by_role("progressbar")).to_have_attribute("aria-valuenow", "6")
    # the bar is named by the line beside it: found by that name, it is this one
    expect(panel.get_by_role("progressbar", name="星图还在长：6 / 15")).to_have_attribute("aria-valuemax", "15")

    # the map page says the same in its own way: the unfinished constellation on the left, the progress on the right
    _turn_imprint_page(mock_page, "map")
    expect(_imprint_switch_word(mock_page, "map")).to_have_attribute("aria-current", "page")
    info = mock_page.locator("#memory-cluster-page .starmap-coldstart-info")
    # the title says one thing and fits on one line; how many are lit has a small line of its own under it
    title = info.locator(".starmap-coldstart-title")
    expect(title).not_to_contain_text("15")
    assert title.evaluate("node => node.offsetHeight < 30")
    expect(info.locator(".starmap-coldstart-count")).to_contain_text("6 / 15")
    assert info.locator(".starmap-coldstart-count").evaluate("node => getComputedStyle(node).fontSize") == "12px"
    meter = info.get_by_role("progressbar")
    expect(meter).to_have_attribute("aria-valuenow", "6")
    expect(meter).to_have_attribute("aria-valuemax", "15")
    # this one has a name too: the line saying how many stars are lit
    expect(info.get_by_role("progressbar", name="已点亮 6 / 15 颗星")).to_have_count(1)
    assert meter.evaluate("node => node.style.getPropertyValue('--p')") == "40%"
    # six of the fifteen stars of the outline are lit
    cold = mock_page.locator("#memory-starmap-host .starmap-coldstart")
    expect(cold.locator(".starmap-coldstart-star")).to_have_count(6)
    expect(cold.locator(".starmap-coldstart-seat")).to_have_count(9)
    # the constellation is sized by the left page: the cat's outline (232 of the drawing's 320 units across)
    # takes about four tenths of the page's shorter side
    sky = cold.locator(".starmap-coldstart-sky").bounding_box()
    left_page = mock_page.locator("#memory-starmap-card").bounding_box()
    cat_share = sky["width"] * 232 / 320 / min(left_page["width"], left_page["height"])
    assert 0.35 <= cat_share <= 0.45
    expect(mock_page.locator(".starmap-canvas")).to_have_count(0)
    expect(mock_page.locator(".cluster-page-row")).to_have_count(0)
    expect(mock_page.locator("button", has_text="刷新星团名称")).to_have_count(0)


@pytest.mark.frontend
def test_memory_browser_star_map_reports_the_selected_star(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """mount() tells its caller which star is selected, and draws nothing about that star besides the canvas."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    payload = _star_map_payload()
    mock_page.route("**/api/memory/star_map/**", lambda route: route.fulfill(json=payload))
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    expect(mock_page.locator(SELECTED_MEMORY)).to_have_count(1)
    expect(mock_page.locator(STAR_MAP_OWN_DETAIL)).to_have_count(0)
    result = mock_page.evaluate("""async ([data, ownDetail]) => {
        const host = document.createElement('div');
        document.body.appendChild(host);
        const twoFrames = () => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)));
        const calls = [];
        const unmount = window.nekoMemoryStarMap.mount(host, data, {
            onSelect: (point, info) => calls.push([point && point.uid, info.picked, info.initial]),
        });
        host.querySelectorAll('.starmap-legend-pill')[2].click();
        // the function handed back selects a star from outside, the way a click on it would
        const jumped = unmount.select('s4_1') && !unmount.select('no-such-star');
        const view = unmount();
        // the call shapes from before the option existed still work
        const plain = window.nekoMemoryStarMap.mount(host, data)();
        // whatever it is handed (the options its own card used to take included), the map draws no detail of
        // the selected star: no card, no text of that memory, no button besides the legend and "reset view"
        const shapes = [undefined, {}, { detail: true }, { detail: false }, { detail: true, onTrace() {}, onCorrect() {} }];
        const drawn = shapes.map(options => {
            const done = window.nekoMemoryStarMap.mount(host, data, options);
            host.querySelectorAll('.starmap-legend-pill')[1].click();
            const selected = done.select('s4_1');
            const found = {
                selected,
                ownDetail: host.querySelectorAll(ownDetail).length,
                layout: Array.from(host.querySelector('.starmap-layout').children, node => node.className),
                column: Array.from(host.querySelector('.starmap-map-column').children, node => node.className),
                otherButtons: Array.from(host.querySelectorAll('button'))
                    .filter(node => !node.matches('.starmap-legend-pill') && !node.closest('.starmap-canvas-controls')).length,
                saysTheMemory: host.textContent.includes('第 4 团第 1 颗'),
            };
            done();
            return found;
        });
        // a map that stays up draws its first frame and says where the selected star is ...
        const toldWhileUp = [];
        const staying = window.nekoMemoryStarMap.mount(host, data, { onSelectedAt: at => toldWhileUp.push(at) });
        await twoFrames();
        staying();
        // ... one taken down in the same breath does neither: the frame it had queued is called off with it
        const toldAfterGone = [];
        const fleeting = window.nekoMemoryStarMap.mount(host, data, { onSelectedAt: at => toldAfterGone.push(at) });
        const canvas = host.querySelector('canvas');
        const blank = [canvas.width, canvas.height];
        fleeting();
        await twoFrames();
        const firstFrame = {
            whileUp: toldWhileUp.length > 0,
            afterGone: toldAfterGone.length,
            drewAfterGone: canvas.width !== blank[0] || canvas.height !== blank[1],
        };
        host.remove();
        return { calls, view, plain, jumped, drawn, firstFrame };
    }""", [payload, STAR_MAP_OWN_DETAIL])
    assert result["firstFrame"] == {"whileUp": True, "afterGone": 0, "drewAfterGone": False}
    assert result["calls"] == [["s0_0", False, True], ["s2_0", True, False], ["s4_1", True, False]]
    assert result["jumped"] is True
    assert result["view"]["selectedUid"] == "s4_1" and result["view"]["picked"] is True
    assert result["plain"]["selectedUid"] == "s0_0" and result["plain"]["picked"] is False
    assert result["drawn"] == [{
        "selected": True,
        "ownDetail": 0,
        "layout": ["starmap-map-column"],
        "column": ["starmap-stage", "starmap-legend"],
        "otherButtons": 0,
        "saysTheMemory": False,
    }] * 5
    # nothing of the throwaway maps is left on the page; the page's own right page is untouched
    expect(mock_page.locator(STAR_MAP_OWN_DETAIL)).to_have_count(0)
    expect(mock_page.locator(SELECTED_MEMORY)).to_have_count(1)


@pytest.mark.frontend
def test_memory_browser_star_map_correct_lands_on_the_results(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """"Correct" on a star lands on the list with the search results in view, however many things wait for confirmation."""
    overview = _build_default_memory_overview()
    overview["memories"]["pending_corrections"] = [
        dict(overview["memories"]["pending_corrections"][0], index=i) for i in range(6)
    ]
    _install_ready_memory_browser_routes(mock_page, seed_memory_file, overview_data=overview)
    mock_page.route("**/api/memory/search/**", lambda route: route.fulfill(json={
        "success": True,
        "results": [{"kind": "persona", "id": "prom_1", "entity": "master", "text": "最近改喝燕麦拿铁"}],
    }))
    mock_page.set_viewport_size({"width": 1440, "height": 900})
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    mock_page.locator("#memory-cluster-page").get_by_role("button", name="去校准").click()

    expect(mock_page.locator("#memory-tab-profile")).to_have_attribute("aria-selected", "true")
    # Not the first item of the contents this time: the list, with the query filled in and holding focus.
    expect(_profile_stage(mock_page)).to_have_attribute("data-stage", "list:search")
    expect(mock_page.locator(f"{PROFILE} .profile-toc-item[aria-current='true']")).to_have_count(0)
    section = mock_page.locator("#memory-browse-section")
    expect(section.get_by_role("searchbox")).to_have_value("最近改喝燕麦拿铁")
    expect(section.get_by_role("searchbox")).to_be_focused()
    expect(section.locator(".profile-head-title")).to_have_text("搜索结果 (1)")
    expect(section.locator(".profile-item")).to_be_in_viewport()
    panel_top = _profile_stage(mock_page).bounding_box()["y"]
    assert section.bounding_box()["y"] == pytest.approx(panel_top, abs=12)


@pytest.mark.frontend
def test_memory_browser_lineage_drawer_and_cascade_related_memories(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    """List rows open the lineage drawer (root-fact forget asks first) and trigger cascade related checks after edits."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    archived_facts: list[dict] = []

    mock_page.route(
        "**/api/memory/lineage/**",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "success": True,
                "character_name": "测试猫娘",
                "target": {"kind": "persona", "id": "prom_1", "entity": "master", "text": "最近改喝燕麦拿铁", "created_at": "2026-10-16T09:10:00"},
                "steps": {
                    "conversations": [{"role": "human", "text": "早上改喝燕麦拿铁啦，不喝美式了", "timestamp": "2026-10-16T09:05:00", "inferred": False}],
                    "facts": [{"id": "fact_root_1", "text": "早上改喝燕麦拿铁", "created_at": "2026-10-16T09:06:00", "archived": False, "inferred": False}],
                    "facts_inferred": False,
                    "reflections": [{"id": "ref_1", "text": "更偏爱燕麦拿铁", "status": "promoted", "created_at": "2026-10-16T09:08:00"}],
                    "version_history": [],
                },
            },
        ),
    )
    mock_page.route(
        "**/api/memory/fact/archive",
        lambda route: (
            archived_facts.append(_request_json(route) or {}),
            route.fulfill(status=200, content_type="application/json", json={"success": True}),
        ),
    )
    mock_page.route(
        "**/api/memory/persona/edit",
        lambda route: route.fulfill(status=200, content_type="application/json", json={"success": True}),
    )
    mock_page.route(
        "**/api/memory/related/**",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "success": True,
                "related": [
                    {"kind": "fact", "id": "fact_old_coffee", "entity": "master", "text": "之前常喝冰美式提神", "similarity": 0.84, "method": "embedding"}
                ],
            },
        ),
    )

    mock_page.goto(f"{running_server}/memory_browser?tab=profile")
    expect(_profile_stage(mock_page)).to_have_attribute("data-stage", "ask", timeout=10_000)
    _open_profile_list(mock_page, "about_you")
    first_row = _expand_profile_row(mock_page, "最近改喝燕麦拿铁")

    # 1. Open the lineage drawer & forget root fact: it asks in place, and only the confirmation sends it
    first_row.get_by_role("button", name="为什么这么记？").click()
    drawer = mock_page.locator("#memory-lineage-drawer")
    expect(drawer).to_be_visible(timeout=5_000)
    # one line from the chat down to the memory as it is now, whose star is the lit one
    expect(drawer.locator(".lineage-step h4")).to_have_text(["当时的那几句聊天", "记下的那件事", "中间的猜想", "现在这条记忆"])
    expect(drawer.locator(".lineage-step.is-now .lineage-memory")).to_have_text("最近改喝燕麦拿铁")
    expect(drawer.locator(".lineage-step").nth(0).locator(".lineage-who")).to_have_text("我")
    forget_root = drawer.get_by_role("button", name="忘掉这条源头记忆")
    forget_root.click()
    confirm = drawer.locator(".lineage-fact .profile-acts-confirm")
    expect(confirm.locator(".profile-warn")).to_have_text("遗忘后，测试猫娘 不会再记得这件事")
    expect(confirm.get_by_role("button")).to_have_text(["取消", "确认遗忘"])
    expect(confirm.get_by_role("button", name="取消", exact=True)).to_be_focused()
    mock_page.wait_for_timeout(150)
    assert archived_facts == []
    # Escape takes the question back and leaves the drawer open, with focus on the button again
    mock_page.keyboard.press("Escape")
    expect(drawer).to_be_visible()
    expect(forget_root).to_be_focused()
    forget_root.click()
    confirm.get_by_role("button", name="取消", exact=True).click()
    expect(forget_root).to_be_focused()
    assert archived_facts == []
    forget_root.click()
    confirm.get_by_role("button", name="确认遗忘").click()
    expect(drawer.locator(".memory-profile-toast")).to_have_text("已忘掉源头事件，避免再次总结出相同误解")
    assert archived_facts == [{"character_name": "测试猫娘", "fact_id": "fact_root_1"}]

    mock_page.keyboard.press("Shift+Tab")
    assert drawer.evaluate("node => node.contains(document.activeElement)")
    mock_page.keyboard.press("Escape")
    expect(drawer).to_be_hidden()
    # The row that opened it was redrawn meanwhile, so focus falls back to the tab
    expect(mock_page.locator("#memory-tab-profile")).to_be_focused()

    # 2. Edit a persona row and verify the related memories are listed right under it
    first_row = _expand_profile_row(mock_page, "最近改喝燕麦拿铁")
    first_row.get_by_role("button", name="修改").click()
    first_row.locator("textarea").fill("现在只喝温热乌龙茶")
    first_row.get_by_role("button", name="保存").click()
    banner = mock_page.locator("#memory-related-check-banner")
    expect(banner).to_be_visible(timeout=5_000)
    expect(banner).to_contain_text("之前常喝冰美式提神")
    expect(first_row.locator("#memory-related-check-banner")).to_have_count(1)
    expect(banner.get_by_role("button")).to_have_text(["为什么这么记？", "遗忘", "知道了"])


def _lineage_story(**steps) -> dict:
    """A lineage answer with the given steps; the ones left out are empty."""
    return {
        "success": True, "character_name": "测试猫娘",
        "target": {"kind": "persona", "id": "prom_1", "entity": "master", "text": "最近改喝燕麦拿铁", "created_at": "2026-10-16T09:10:00"},
        "steps": {"conversations": [], "facts": [], "facts_inferred": False, "reflections": [], "version_history": [], **steps},
    }


@pytest.mark.frontend
def test_memory_browser_lineage_tells_only_what_is_known_and_marks_what_is_guessed(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """Steps without anything in them are left out, guesses are named as guesses, long lines are folded, and a failure can be retried."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    _freeze_profile_today(mock_page)
    long_line = "今天又是组会前一晚，还差最后两页没做完。上次说我的实验设计不够严谨，这次想好好表现一下，所以每一页都改了三四遍，越改越觉得哪里都不对，干脆从头再来"
    answers: list = [
        (500, {"success": False}),
        (200, _lineage_story(
            conversations=[
                {"role": "ai", "text": "改完对着镜子顺一遍，我陪你", "timestamp": "2026-10-12T20:42:00", "inferred": True},
                {"role": "human", "text": long_line, "timestamp": "2026-10-12T20:41:00", "inferred": True},
                {"role": "human", "text": "每周四都这样", "timestamp": "2026-10-19T23:10:00", "inferred": True},
            ],
            facts=[{"id": "", "text": "周四下午有组会", "created_at": "2026-10-12T20:45:00", "archived": False, "inferred": True},
                   {"id": "old", "text": "方向是计算机视觉", "created_at": "2026-10-11T21:00:00", "archived": True, "inferred": True}],
            facts_inferred=True,
            version_history=[{"text": "以前喝冰美式", "replaced_at": "2026-11-02T10:00:00"}],
        )),
        (200, _lineage_story()),
    ]

    def serve(route):
        status, body = answers.pop(0)
        route.fulfill(status=status, json=body)

    mock_page.route("**/api/memory/lineage/**", serve)
    mock_page.goto(f"{running_server}/memory_browser?tab=profile")
    expect(_profile_stage(mock_page)).to_have_attribute("data-stage", "ask", timeout=10_000)
    _open_profile_list(mock_page, "about_you")
    why = _expand_profile_row(mock_page, "最近改喝燕麦拿铁").get_by_role("button", name="为什么这么记？")
    why.click()
    drawer = mock_page.locator("#memory-lineage-drawer")
    expect(drawer.get_by_role("alert")).to_contain_text("暂时找不到这条记忆的来龙去脉")
    drawer.get_by_role("button", name="重试").click()

    titles = drawer.locator(".lineage-step h4")
    expect(titles).to_have_text(["推测来自这几句聊天", "记下的那件事", "现在这条记忆"])
    expect(drawer.locator(".lineage-step").nth(1).locator(".lineage-flag")).to_have_text("推测有关")
    # read in the order it was said, with the day in front of each day's first line, hers in her own hand
    talk = drawer.locator(".lineage-talk")
    expect(talk.locator(".lineage-who")).to_have_text(["我", "测试猫娘", "我"])
    expect(talk.locator(".lineage-talk-day")).to_have_text(["10月12日", "10月19日"])
    expect(talk.locator(".lineage-words.nk-voice")).to_have_text(["改完对着镜子顺一遍，我陪你"])
    # the long one shows two lines until the rest is asked for
    words = talk.locator(".lineage-words").first
    folded = words.bounding_box()["height"]
    more = talk.get_by_role("button", name="看完整的这一句")
    expect(talk.get_by_role("button")).to_have_count(1)
    more.click()
    expect(talk.get_by_role("button", name="收起")).to_have_attribute("aria-expanded", "true")
    assert words.bounding_box()["height"] > folded
    assert words.evaluate("node => node.scrollHeight <= node.clientHeight + 1")
    # nothing can be forgotten that has no id, or that is put away already
    expect(drawer.get_by_role("button", name="忘掉这条源头记忆")).to_have_count(0)
    expect(drawer.locator(".lineage-fact.is-archived")).to_contain_text("10月11日 已归档")
    now = drawer.locator(".lineage-step.is-now")
    expect(now).to_contain_text("11月2日改过")
    expect(now.locator(".lineage-before")).to_contain_text("以前喝冰美式")
    mock_page.keyboard.press("Escape")
    expect(drawer).to_be_hidden()
    expect(why).to_be_focused()

    # Nothing is known about where it came from: only the memory itself, and one line that says so.
    why.click()
    expect(titles).to_have_text(["现在这条记忆"])
    expect(drawer.locator(".lineage-none")).to_contain_text("没找到它是从哪儿来的")


@pytest.mark.frontend
def test_memory_browser_lineage_forgets_one_source_at_a_time(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """While one source is being forgotten the others show that they cannot be pressed; another memory or another role starts unlocked."""
    overview = _profile_overview(corrections=0, reflections=0, duplicates=0)
    calls: list[tuple[str, dict]] = []
    hold: dict = {"on": True}
    _install_ready_memory_browser_routes(
        mock_page, seed_memory_file, overview_data=overview,
        recent_files=["recent_测试猫娘.json", "recent_备用猫娘.json"], current_catgirl="测试猫娘",
    )
    _install_profile_writes(mock_page, overview, calls, hold)
    sources = [{"id": f"root_{i}", "text": f"源头 {i}", "created_at": "2026-10-16T09:06:00", "archived": False, "inferred": False} for i in (1, 2)]
    stories: dict = {"on": False, "parked": []}

    def tell(route):
        if stories["on"]:
            stories["parked"].append(route)
        else:
            story = _lineage_story(facts=sources)
            if parse_qs(urlparse(route.request.url).query)["entry_id"] != ["prom_1"]:
                story["target"].update(id="rel_1", entity="relationship", text="约定每周五晚上一起看电影")
                story["steps"]["facts"] = [dict(sources[0], id="root_film", text="说好一起看电影")]
            route.fulfill(json=story)

    mock_page.route("**/api/memory/lineage/**", tell)
    mock_page.goto(f"{running_server}/memory_browser?tab=profile")
    expect(_profile_stage(mock_page)).to_have_attribute("data-stage", "clear", timeout=10_000)
    drawer = mock_page.locator("#memory-lineage-drawer")
    first, second = (drawer.locator(".lineage-fact", has_text=f"源头 {i}") for i in (1, 2))

    def open_drawer() -> None:
        _open_profile_list(mock_page, "about_you")
        _expand_profile_row(mock_page, "最近改喝燕麦拿铁").get_by_role("button", name="为什么这么记？").click()
        expect(drawer.locator(".lineage-fact")).to_have_count(2)

    def forget(row) -> None:
        row.get_by_role("button", name="忘掉这条源头记忆").click()
        row.get_by_role("button", name="确认遗忘").click()

    open_drawer()
    # "forget" takes the place of the day: the row is as tall, and the words stand where they stood
    ask = first.get_by_role("button", name="忘掉这条源头记忆")
    mock_page.mouse.move(2, 2)
    expect(ask).to_have_css("opacity", "0")
    _settle_animations(drawer)
    place = first.bounding_box()
    first.hover()
    expect(ask).to_have_css("opacity", "1")
    expect(first.locator(".lineage-fact-when")).to_have_css("opacity", "0")
    assert first.bounding_box() == place
    # by keyboard it comes up as well
    mock_page.mouse.move(2, 2)
    expect(ask).to_have_css("opacity", "0")
    mock_page.locator("#memory-lineage-drawer-close").focus()
    mock_page.keyboard.press("Tab")
    expect(ask).to_be_focused()
    expect(ask).to_have_css("opacity", "1")

    # the second one is asked about, then the first is forgotten: until that is through, nothing of the second can be pressed
    second.get_by_role("button", name="忘掉这条源头记忆").click()
    forget(first)
    _wait_until_parked(mock_page, hold)
    expect(first.get_by_role("button", name="确认遗忘")).to_have_attribute("aria-busy", "true")
    expect(first.get_by_role("button", name="取消", exact=True)).to_be_disabled()
    for name in ("取消", "确认遗忘"):
        expect(second.get_by_role("button", name=name, exact=True)).to_be_disabled()

    # Closed and opened again: not locked any more, and the second one goes out while the first has not come back.
    mock_page.locator("#memory-lineage-drawer-close").click()
    expect(drawer).to_be_hidden()
    open_drawer()
    expect(second.get_by_role("button", name="忘掉这条源头记忆")).to_be_enabled()
    forget(second)
    _wait_until_parked(mock_page, hold, 2)
    assert [body["fact_id"] for _endpoint, body in calls] == ["root_1", "root_2"]
    # the first coming back does not let go of the second one's lock
    with mock_page.expect_response("**/api/memory/overview/**"):
        hold["parked"].pop(0)()
    mock_page.evaluate("() => new Promise(done => setTimeout(done, 150))")
    expect(first.get_by_role("button", name="忘掉这条源头记忆")).to_be_disabled()

    # Another role while one is on its way: her drawer starts unlocked too.
    mock_page.locator("#memory-lineage-drawer-close").click()
    _open_role_list(mock_page)
    mock_page.locator("#memory-file-list .cat-btn", has_text="备用猫娘").click()
    expect(mock_page.locator("#memory-compact-current-role-name")).to_have_text("备用猫娘")
    expect(_profile_stage(mock_page)).to_have_attribute("data-stage", "clear", timeout=10_000)
    open_drawer()
    forget(first)
    _wait_until_parked(mock_page, hold, 2)
    assert calls[-1] == ("fact/archive", {"character_name": "备用猫娘", "fact_id": "root_1"})

    # It goes through: the drawer reloads in place, the old rows standing until the new ones are in.
    # They can be read meanwhile, not acted on: the first one is forgotten already.
    sources.pop(0)
    hold["on"] = False
    stories["on"] = True
    hold["parked"].pop()()
    _wait_until_parked(mock_page, stories)
    expect(drawer.locator(".lineage-fact")).to_have_count(2)
    for button in drawer.locator(".lineage-fact button").all():
        expect(button).to_be_disabled()
    expect(drawer).to_be_focused()
    stories["on"] = False
    stories["parked"].pop().fulfill(json=_lineage_story(facts=sources))
    expect(drawer.locator(".lineage-fact")).to_have_count(1)
    expect(second.get_by_role("button", name="忘掉这条源头记忆")).to_be_enabled()
    assert drawer.evaluate("node => node === document.activeElement || node.contains(document.activeElement)")

    # Refused: the reason is said in the drawer, which lies over the page; once it is closed the page goes on saying it.
    def refuse(route) -> None:
        route.fulfill(status=500, json={"success": False, "error": "这条现在动不了"})

    mock_page.route("**/api/memory/fact/archive", refuse)
    forget(second)
    said = mock_page.locator(".memory-profile-toast")
    expect(said).to_have_count(1)
    expect(drawer.locator(".memory-profile-toast.is-error")).to_have_text("这条现在动不了")
    expect(said).to_be_in_viewport(ratio=1)
    mock_page.locator("#memory-lineage-drawer-close").click()
    expect(drawer.locator(".memory-profile-toast")).to_have_count(0)
    expect(said).to_have_text("这条现在动不了")
    mock_page.unroute("**/api/memory/fact/archive", refuse)
    _expand_profile_row(mock_page, "最近改喝燕麦拿铁").get_by_role("button", name="为什么这么记？").click()
    expect(drawer.locator(".lineage-fact")).to_have_count(1)

    # Closed while one is on its way: it still goes through, and the drawer does not open itself again.
    hold["on"] = True
    parked = len(hold["parked"])
    forget(second)
    _wait_until_parked(mock_page, hold, parked + 1)
    mock_page.keyboard.press("Escape")
    expect(drawer).to_be_hidden()
    with mock_page.expect_response("**/api/memory/overview/**"):
        hold["parked"].pop()()
    mock_page.evaluate("() => new Promise(done => setTimeout(done, 150))")
    expect(drawer).to_be_hidden()

    # What comes of it is not said in the drawer of another memory, where it would read as if it were about that one.
    open_story = lambda row: row.get_by_role("button", name="为什么这么记？").click()  # noqa: E731
    open_story(_expand_profile_row(mock_page, "最近改喝燕麦拿铁"))
    expect(drawer.locator(".lineage-fact")).to_have_count(1)
    parked = len(hold["parked"])
    forget(second)
    _wait_until_parked(mock_page, hold, parked + 1)
    mock_page.locator("#memory-lineage-drawer-close").click()
    _open_profile_list(mock_page, "relationship")
    open_story(_expand_profile_row(mock_page, "约定每周五晚上一起看电影"))
    expect(drawer.locator(".lineage-fact")).to_have_count(1)
    expect(drawer.locator(".lineage-fact")).to_contain_text("说好一起看电影")
    # the same words were said a moment ago: wait until they are gone, so that the next ones come from this answer
    said = mock_page.locator("#memory-profile-toast-slot .memory-profile-toast")
    expect(said).to_have_count(0)
    with mock_page.expect_response("**/api/memory/overview/**"):
        hold["parked"].pop()()
    expect(said).to_have_text("已忘掉源头事件，避免再次总结出相同误解")
    expect(drawer).to_be_visible()
    expect(drawer.locator(".memory-profile-toast")).to_have_count(0)


@pytest.mark.frontend
def test_memory_browser_phase3_vault_snapshots_and_keepsake_export(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    """Imprint offers keepsake ZIP export, and Profile Memory Vault creates & restores checkpoints with inline confirmation."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    created_labels: list[str] = []
    restored_ids: list[str] = []
    export_modes: list[str] = []

    mock_page.route(
        "**/api/memory/export/**",
        lambda route: (
            export_modes.append(parse_qs(urlparse(route.request.url).query).get("mode", [""])[0]),
            route.fulfill(status=200, content_type="application/zip", body=b"PK\x05\x06" + b"\x00" * 18),
        ),
    )
    mock_page.route(
        "**/api/memory/snapshots/create/**",
        lambda route: (
            created_labels.append((_request_json(route) or {}).get("label", "")),
            route.fulfill(
                status=200,
                content_type="application/json",
                json={"success": True, "snapshot": {"snapshot_id": "snap_new_1", "label": "我的安全点"}},
            ),
        ),
    )
    mock_page.route(
        "**/api/memory/snapshots/restore/**",
        lambda route: (
            restored_ids.append((_request_json(route) or {}).get("snapshot_id", "")),
            route.fulfill(
                status=200,
                content_type="application/json",
                json={"success": True, "restored_snapshot_id": "snap_20261121_090000_abc123"},
            ),
        ),
    )

    mock_page.goto(f"{running_server}/memory_browser")
    expect(_imprint_switch_word(mock_page, "letter")).to_be_visible(timeout=10_000)
    _turn_imprint_page(mock_page, "letter")
    expect(mock_page.locator("#memory-export-keepsake-btn")).to_be_visible()
    mock_page.locator("#memory-export-keepsake-btn").click()
    mock_page.wait_for_timeout(150)
    assert "keepsake" in export_modes

    # Switch to Profile tab: Developer tools must stay hidden when toggle is OFF, also on the full report
    mock_page.locator("#memory-tab-profile").click()
    mock_page.locator(".profile-health-slot").get_by_role("button", name="完整诊断").click()
    expect(mock_page.locator("#memory-panel-profile .profile-health .profile-funnel")).to_be_visible()
    expect(mock_page.locator("#memory-dev-tools-box")).to_have_count(0)

    # Open Memory Vault, create a snapshot, and restore an existing one via 2-step inline confirm
    _open_side_window(mock_page, "vault")
    vault = mock_page.locator("#memory-vault-section")
    expect(mock_page.locator("#memory-side-title")).to_have_text("记忆保险箱 1")
    mock_page.locator("#memory-snapshot-label-input").fill("我的安全点")
    mock_page.locator("#memory-snapshot-create-btn").click()
    mock_page.wait_for_timeout(150)
    assert "我的安全点" in created_labels

    row = _open_vault_row(mock_page, "大整理前备份")
    row.get_by_role("button", name="恢复至此").click()
    expect(row).to_contain_text("现在的记忆会先自动留一份")
    assert restored_ids == []
    row.get_by_role("button", name="确认恢复").click()
    expect(mock_page.locator("#memory-side-toast-slot")).to_contain_text("已恢复记忆安全点")
    assert restored_ids == ["snap_20261121_090000_abc123"]
    # the row that was pressed has the focus again, folded up as it was
    expect(row.locator(".memory-vault-save")).to_be_focused()
    expect(vault.get_by_role("button", name="确认恢复")).to_have_count(0)


@pytest.mark.frontend
def test_memory_browser_vault_deletes_one_backup_after_confirming(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """Delete is there once a row is opened, asks first, reports why it failed, and can be retried."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    _freeze_profile_today(mock_page)
    backups = [
        {"snapshot_id": "manual_one", "label": "整理前的手动安全点", "reason": "manual", "created_at": "2026-12-06T21:30:00"},
        {"snapshot_id": "auto_one", "label": "Auto backup", "reason": "pre_restore", "created_at": "2026-12-05T10:15:00"},
    ]
    delete_calls: list[str] = []

    def handle_delete(route):
        snapshot_id = _request_json(route)["snapshot_id"]
        delete_calls.append(snapshot_id)
        if delete_calls == ["manual_one"]:
            backups[0]["pending_delete"] = True
            route.fulfill(status=500, json={"success": False, "error": "disk is busy"})
        elif delete_calls.count("auto_one") == 1 and snapshot_id == "auto_one":
            route.fulfill(status=409, json={"success": False, "error": "snapshot_in_use"})
        else:
            backups[:] = [backup for backup in backups if backup["snapshot_id"] != snapshot_id]
            route.fulfill(json={"success": True, "deleted": True})

    mock_page.route("**/api/memory/snapshots/*", lambda route: route.fulfill(json={"success": True, "snapshots": backups}))
    mock_page.route("**/api/memory/snapshots/delete/**", handle_delete)
    mock_page.goto(f"{running_server}/memory_browser?tab=profile", wait_until="networkidle")
    _open_side_window(mock_page, "vault")
    panel = mock_page.locator("#memory-side-panel")
    manual = panel.locator(".memory-vault-row").filter(has_text="整理前的手动安全点")
    automatic = panel.locator(".memory-vault-row").filter(has_text="恢复前自动备份")
    # Automatic backups carry a machine-made label; their kind and time say more. No machine names anywhere.
    expect(automatic.locator(".memory-vault-label")).to_have_text("恢复前自动备份")
    expect(automatic.locator(".memory-vault-when")).to_contain_text("12月5日 10:15")
    expect(panel).not_to_contain_text("auto_one")
    expect(panel).not_to_contain_text("Auto backup")
    # what kind a named one is, is said by its star to those who cannot see it
    expect(manual.get_by_role("img", name="手动备份")).to_have_count(1)
    focus_inside = "node => node === document.activeElement || node.contains(document.activeElement)"

    # Folded, a row is one button and offers nothing else; only one is open at a time.
    expect(manual.get_by_role("button")).to_have_count(1)
    _open_vault_row(mock_page, "整理前的手动安全点")
    _open_vault_row(mock_page, "恢复前自动备份")
    expect(manual.get_by_role("button")).to_have_count(1)

    def ask_to_delete(row, text):
        _open_vault_row(mock_page, text)
        row.get_by_role("button", name="删除", exact=True).click()
        expect(row.get_by_role("button", name="取消", exact=True)).to_be_focused()
        expect(row).to_contain_text("删掉这个安全点？")
        expect(row).to_contain_text("删了以后就不能再恢复到这里")

    ask_to_delete(manual, "整理前的手动安全点")
    expect(automatic.get_by_role("button", name="确认删除")).to_have_count(0)
    manual.get_by_role("button", name="取消", exact=True).click()
    expect(manual.get_by_role("button", name="删除", exact=True)).to_be_focused()
    # Escape takes the question back and leaves the side window open; a double click on "delete" deletes nothing
    ask_to_delete(manual, "整理前的手动安全点")
    mock_page.keyboard.press("Escape")
    expect(panel).to_be_visible()
    expect(manual.get_by_role("button", name="删除", exact=True)).to_be_focused()
    manual.get_by_role("button", name="删除", exact=True).dblclick()
    mock_page.wait_for_timeout(150)
    assert delete_calls == []

    # A cleanup that stopped halfway leaves a row that can only be deleted again
    manual.get_by_role("button", name="确认删除").click()
    retry = manual.get_by_role("button", name="重试", exact=True)
    expect(retry).to_be_enabled()
    expect(retry).to_be_focused()
    expect(manual).to_contain_text("删除备份失败")
    expect(manual.get_by_role("button")).to_have_count(1)
    retry.click()
    expect(manual).to_have_count(0)
    expect(panel.locator("#memory-side-toast-slot")).to_contain_text("已删除备份")
    # the row next to it takes the focus
    expect(automatic.locator(".memory-vault-save")).to_be_focused()

    ask_to_delete(automatic, "恢复前自动备份")
    automatic.get_by_role("button", name="确认删除").click()
    expect(automatic).to_contain_text("上一次恢复还没做完")
    assert panel.evaluate(focus_inside)
    ask_to_delete(automatic, "恢复前自动备份")
    automatic.get_by_role("button", name="确认删除").click()
    expect(panel).to_contain_text("还没有安全点")
    expect(panel.locator("#memory-snapshot-label-input")).to_be_focused()
    assert delete_calls == ["manual_one", "manual_one", "auto_one", "auto_one"]

    # The note about it outlives the side window, on whichever tab is in front
    mock_page.locator("#memory-tab-recent").click()
    _open_manage_menu(mock_page)
    mock_page.locator("#memory-vault-trigger").click()
    expect(mock_page.locator("#memory-side-panel")).to_be_hidden()
    expect(mock_page.locator("#memory-recent-toast-slot")).to_contain_text("已删除备份")


@pytest.mark.frontend
def test_memory_browser_vault_remembers_why_each_backup_could_not_be_deleted(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """The reason stays with its backup: another row opened meanwhile, or failing as well, does not take it away."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    backups = [
        {"snapshot_id": f"snap_{i}", "label": f"第 {i} 份", "reason": "manual", "created_at": f"2026-12-0{i}T09:00:00"} for i in (1, 2)
    ]
    deletes: list = []
    mock_page.route("**/api/memory/snapshots/*", lambda route: route.fulfill(json={"success": True, "snapshots": backups}))
    mock_page.route("**/api/memory/snapshots/delete/**", lambda route: deletes.append(route))
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    _open_side_window(mock_page, "vault")
    first, second = (mock_page.locator("#memory-vault-section .memory-vault-row").filter(has_text=f"第 {i} 份") for i in (1, 2))
    in_use = "上一次恢复还没做完，还要用到这份备份，暂时不能删"

    def delete(row, text: str) -> None:
        _open_vault_row(mock_page, text)
        row.get_by_role("button", name="删除", exact=True).click()
        row.get_by_role("button", name="确认删除").click()
        _wait_until_parked(mock_page, {"parked": deletes})
        expect(row.locator(".memory-vault-failed")).to_have_count(0)

    delete(first, "第 1 份")
    _open_vault_row(mock_page, "第 2 份")
    deletes.pop().fulfill(status=409, json={"success": False, "error": "snapshot_in_use"})
    expect(first.locator(".memory-vault-save")).to_have_attribute("aria-expanded", "false")
    expect(second.get_by_role("button", name="删除", exact=True)).to_be_enabled()
    expect(second.locator(".memory-vault-failed")).to_have_count(0)
    _open_vault_row(mock_page, "第 1 份")
    expect(first.locator(".memory-vault-failed")).to_have_text(in_use)

    delete(second, "第 2 份")
    deletes.pop().fulfill(status=500, json={"success": False, "error": "disk is busy"})
    expect(second.locator(".memory-vault-failed")).to_have_text("删除备份失败，请重试")
    _open_vault_row(mock_page, "第 1 份")
    expect(first.locator(".memory-vault-failed")).to_have_text(in_use)
    # asking and thinking better of it leaves it there; deleting it once more takes it away
    first.get_by_role("button", name="删除", exact=True).click()
    first.get_by_role("button", name="取消", exact=True).click()
    expect(first.locator(".memory-vault-failed")).to_have_text(in_use)
    delete(first, "第 1 份")
    backups.pop(0)
    deletes.pop().fulfill(json={"success": True, "deleted": True})
    expect(first).to_have_count(0)
    _open_vault_row(mock_page, "第 2 份")
    expect(second.locator(".memory-vault-failed")).to_have_text("删除备份失败，请重试")


@pytest.mark.frontend
def test_memory_browser_vault_retry_of_the_role_before_leaves_the_focus_alone(
    mock_page: Page, running_server: str, seed_memory_file,
):
    _install_ready_memory_browser_routes(
        mock_page, seed_memory_file, recent_files=["recent_测试猫娘.json", "recent_备用猫娘.json"], current_catgirl="测试猫娘",
    )
    reads: dict = {"on": False, "parked": []}

    def read(route):
        if reads["on"]:
            reads["parked"].append(route)
        else:
            route.fulfill(status=500, json={"success": False})

    mock_page.route("**/api/memory/snapshots/*", read)
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    _open_side_window(mock_page, "vault")
    retry = mock_page.locator("#memory-vault-section").get_by_role("button", name="重试")
    retry.focus()
    reads["on"] = True
    mock_page.keyboard.press("Enter")
    _wait_until_parked(mock_page, reads)
    before = reads["parked"].pop()

    reads["on"] = False
    _open_role_list(mock_page)
    mock_page.locator("#memory-file-list .cat-btn", has_text="备用猫娘").click()
    expect(mock_page.locator("#memory-compact-current-role-name")).to_have_text("备用猫娘")
    expect(retry).to_be_visible()
    retry.focus()
    reads["on"] = True
    mock_page.keyboard.press("Enter")
    _wait_until_parked(mock_page, reads)
    expect(retry).to_have_count(0)
    # the read of the role before comes in now: it is not the one that was just asked for
    before.fulfill(status=500, json={"success": False})
    mock_page.wait_for_timeout(200)
    expect(mock_page.locator("#memory-snapshot-label-input")).not_to_be_focused()
    reads["parked"].pop().fulfill(status=500, json={"success": False})
    expect(retry).to_be_focused()


@pytest.mark.frontend
def test_memory_browser_vault_keeps_its_place_while_it_works_and_says_when_it_cannot_be_read(
    mock_page: Page, running_server: str, seed_memory_file,
):
    """Everything in the vault is locked while it works; a list that cannot be read is an error with a retry, not "none yet"; Enter creates."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.emulate_media(reduced_motion="reduce")
    listing = {"mode": "fail"}
    created: list = []
    restores: list = []
    backups = [
        {"snapshot_id": f"snap_{i}", "label": f"第 {i} 份", "reason": "manual", "created_at": f"2026-12-0{i}T09:00:00"} for i in range(1, 8)
    ]

    def handle_list(route):
        if listing["mode"] == "fail":
            route.fulfill(status=500, json={"success": False})
        else:
            route.fulfill(json={"success": True, "snapshots": backups, "max_keep": {"manual": 10, "auto": 3}})

    mock_page.route("**/api/memory/snapshots/*", handle_list)
    mock_page.route("**/api/memory/snapshots/create/**", lambda route: created.append(route))
    mock_page.route("**/api/memory/snapshots/restore/**", lambda route: restores.append(route))
    mock_page.set_viewport_size({"width": 1000, "height": 600})
    mock_page.goto(f"{running_server}/memory_browser", wait_until="networkidle")
    _open_side_window(mock_page, "vault")
    vault = mock_page.locator("#memory-vault-section")
    expect(vault.get_by_role("alert")).to_contain_text("安全点没能读出来")
    expect(vault).not_to_contain_text("还没有安全点")
    listing["mode"] = "serve"
    vault.get_by_role("button", name="重试").click()
    rows = vault.locator(".memory-vault-row")
    expect(rows).to_have_count(7)
    expect(vault).to_contain_text("手动的留最近 10 份，自动的留最近 3 份")

    # Enter in the name field keeps a copy; what is typed while that is on its way stays.
    label = mock_page.locator("#memory-snapshot-label-input")
    label.fill("搬家前")
    label.press("Enter")
    _wait_until_parked(mock_page, {"parked": created})
    assert _request_json(created[0]) == {"label": "搬家前", "reason": "manual"}
    expect(mock_page.locator("#memory-snapshot-create-btn")).to_be_disabled()
    label.fill("下一个名字")
    created[0].fulfill(json={"success": True})
    expect(mock_page.locator("#memory-side-toast-slot")).to_contain_text("已创建记忆安全点")
    expect(label).to_have_value("下一个名字")
    expect(label).to_be_focused()

    # The last row sits below the fold: opening it and asking brings the question into sight.
    row = _open_vault_row(mock_page, "第 7 份")
    row.get_by_role("button", name="恢复至此").click()
    confirm = row.get_by_role("button", name="确认恢复")
    side = mock_page.locator("#memory-side-panel").bounding_box()
    box = confirm.bounding_box()
    assert side["y"] < box["y"] and box["y"] + box["height"] <= side["y"] + side["height"], (side, box)
    confirm.click()
    _wait_until_parked(mock_page, {"parked": restores})
    busy = row.get_by_role("button", name="恢复中...")
    expect(busy).to_have_attribute("aria-busy", "true")
    expect(vault.locator("button:not([disabled]):not(.memory-vault-save)")).to_have_count(0)
    restores[0].fulfill(status=500, json={"success": False, "error": "这份备份读不出来"})
    expect(mock_page.locator("#memory-side-toast-slot")).to_contain_text("这份备份读不出来")
    expect(row.locator(".memory-vault-save")).to_be_focused()


@pytest.mark.frontend
def test_memory_browser_phase3_developer_mode_unlocks_dag_and_deep_conflicts(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    """Enabling Developer Mode unlocks the 5-lane SVG causal DAG, manual deep conflict audit, and redacted ZIP export."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    conflict_calls = 0

    def handle_deep_conflicts(route):
        nonlocal conflict_calls
        conflict_calls += 1
        route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "success": True,
                "character_name": "测试猫娘",
                "checked_pairs": 1,
                "summary": {"contradiction": 1, "duplicate": 0, "complementary": 0, "unrelated": 0},
                "findings": [
                    {
                        "pair_id": "P1",
                        "entity": "master",
                        "similarity": 0.89,
                        "verdict": "contradiction",
                        "reason": "咖啡偏好冲突：冰美式 vs 燕麦拿铁",
                        "suggestion": "建议保留燕麦拿铁并归档旧印象",
                        "left": {"kind": "persona", "id": "p1", "text": "早上习惯喝冰美式"},
                        "right": {"kind": "persona", "id": "p2", "text": "最近改喝燕麦拿铁"},
                    }
                ],
            },
        )

    mock_page.route("**/api/memory/deep_conflicts/**", handle_deep_conflicts)
    mock_page.route(
        "**/api/memory/lineage_graph/**",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "success": True,
                "character_name": "测试猫娘",
                "lanes": ["message", "recent_memo", "fact", "reflection", "persona_entry"],
                "lane_counts": {"message": 1, "recent_memo": 0, "fact": 1, "reflection": 1, "persona_entry": 1},
                "nodes": [
                    {"id": "msg:0", "lane": "message", "kind": "message", "raw_id": "0", "entity": "human", "label": "早上改喝燕麦拿铁啦", "status": "human"},
                    {"id": "fact:f1", "lane": "fact", "kind": "fact", "raw_id": "f1", "entity": "master", "label": "早上改喝燕麦拿铁", "status": "absorbed"},
                    {"id": "reflection:r1", "lane": "reflection", "kind": "reflection", "raw_id": "r1", "entity": "master", "label": "偏好燕麦拿铁", "status": "promoted"},
                    {"id": "persona:p1", "lane": "persona_entry", "kind": "persona", "raw_id": "p1", "entity": "master", "label": "最近改喝燕麦拿铁", "status": "pinned"},
                ],
                "edges": [
                    {"source": "msg:0", "target": "fact:f1", "relation": "extracted_from", "inferred": True},
                    {"source": "fact:f1", "target": "reflection:r1", "relation": "synthesized_into", "inferred": False},
                    {"source": "reflection:r1", "target": "persona:p1", "relation": "promoted_to", "inferred": False},
                ],
            },
        ),
    )

    mock_page.goto(f"{running_server}/memory_browser")
    _open_auxiliary_panel(mock_page, "settings")
    mock_page.locator("label.auto-review-toggle-btn[for='advanced-diagnostics-toggle-checkbox']").click()
    mock_page.keyboard.press("Escape")

    # The developer tools sit at the end of the full report, which opens from the health card
    mock_page.locator("#memory-tab-profile").click()
    expect(mock_page.locator("#memory-dev-tools-box")).to_have_count(0)
    mock_page.locator(".profile-health-slot").get_by_role("button", name="完整诊断").click()
    dev_box = mock_page.locator("#memory-panel-profile .profile-health #memory-dev-tools-box")
    expect(dev_box).to_be_visible(timeout=10_000)
    expect(dev_box.get_by_role("button")).to_have_text(
        ["导出脱敏诊断包 (ZIP)", "深度矛盾核查 (LLM)", "展开 5 泳道因果图 (DAG)"]
    )
    assert conflict_calls == 0

    # Trigger manual deep conflict check
    mock_page.locator("#memory-deep-conflict-btn").click()
    results = mock_page.locator("#memory-deep-conflict-results")
    expect(results).to_contain_text("咖啡偏好冲突", timeout=5_000)
    expect(results.locator(".profile-deep-summary")).to_have_text("核查 1 组：潜在矛盾 1 · 高度重复 0 · 互补 0 · 无关 0")
    expect(results.locator(".profile-deep-item")).to_have_count(1)
    expect(results.locator(".profile-deep-meta")).to_have_text("潜在矛盾89%")
    expect(results.locator(".profile-ask-text")).to_have_text(["早上习惯喝冰美式", "最近改喝燕麦拿铁"])
    assert conflict_calls == 1

    # Expand 5-lane SVG DAG and click a node to highlight its chain
    mock_page.locator("#memory-dag-toggle-btn").click()
    expect(mock_page.locator("#memory-dag-host svg.memory-dag-svg")).to_be_visible(timeout=5_000)
    expect(mock_page.locator("#memory-dag-toggle-btn")).to_have_text("收起 5 泳道因果图")
    expect(mock_page.locator("#memory-dag-host .memory-dag-node")).to_have_count(4)
    # whose a node is reads as "you" and her name, never as the words the data uses for them
    expect(mock_page.locator("#memory-dag-host .memory-dag-node-meta")).to_have_text(["你", "你 · absorbed", "你 · promoted", "你 · pinned"])
    # The graph is wider than the column: it scrolls sideways in its own box, the page does not.
    sizes = mock_page.evaluate(
        """() => { const box = document.querySelector('#memory-dag-host .memory-dag-scroll');
            const page = document.scrollingElement;
            return [box.scrollWidth > box.clientWidth, page.scrollWidth - page.clientWidth]; }"""
    )
    assert sizes == [True, 0]
    mock_page.locator("#memory-dag-host .memory-dag-node[data-dag-node-id='persona:p1']").click()
    inspector = mock_page.locator("#memory-dag-host .memory-dag-inspector")
    expect(inspector.locator(".memory-dag-inspector-kind")).to_have_text("长期人设")
    expect(inspector.locator(".memory-dag-inspector-text")).to_have_text("最近改喝燕麦拿铁")
    mock_page.mouse.move(2, 2)
    _assert_looks_like_library(mock_page, "#memory-dag-host .memory-dag-inspector > button", "nk-btn nk-btn--secondary nk-btn--sm")
    # the graph brings no colours of its own: the marks of the five lanes are painted by the stylesheet
    expect(mock_page.locator("#memory-dag-host .memory-dag-node-mark").first).to_have_css("fill", _library_color(mock_page, "--nk-primary"))
    expect(mock_page.locator("#memory-dag-host [fill]")).to_have_count(0)

    # The same role picked again is a refresh: both were worked out from the old memories, so both go,
    # the report stays open, and the graph is fetched anew when it is asked for.
    _open_role_list(mock_page)
    with mock_page.expect_response("**/api/memory/overview/**"):
        mock_page.locator("#memory-file-list .cat-btn", has_text="测试猫娘").click()
    expect(results).to_have_count(0)
    expect(mock_page.locator("#memory-dag-host")).to_have_count(0)
    expect(dev_box).to_be_visible()
    expect(mock_page.locator("#memory-dag-toggle-btn")).to_have_text("展开 5 泳道因果图 (DAG)")
    with mock_page.expect_request("**/api/memory/lineage_graph/**"):
        mock_page.locator("#memory-dag-toggle-btn").click()
    expect(mock_page.locator("#memory-dag-host svg.memory-dag-svg")).to_be_visible(timeout=5_000)
    assert conflict_calls == 1


@pytest.mark.frontend
def test_memory_browser_history_tab_lazy_load_search_and_retry(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    """History tab lazy-loads on activation, guards markup, continues empty scans, retries errors, and keeps its settings."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    _serve_handwriting_font(mock_page)
    requests_seen: list[dict[str, str]] = []
    char_requests_seen: list[str] = []
    console_errors: list[str] = []
    mock_page.on("pageerror", lambda exc: console_errors.append(str(exc)))
    mock_page.on(
        "console",
        lambda msg: console_errors.append(msg.text)
        if msg.type == "error" and "status of 503" not in msg.text
        else None,
    )

    fail_once = {"armed": False}

    def handle_history(route):
        qs = {k: v[0] for k, v in parse_qs(urlparse(route.request.url).query).items()}
        requests_seen.append(qs)
        if fail_once["armed"]:
            fail_once["armed"] = False
            route.fulfill(
                status=503,
                content_type="application/json",
                json={"detail": "history_unavailable"},
            )
            return
        if "anchor" in qs:
            route.fulfill(
                status=200,
                content_type="application/json",
                json={
                    "messages": [
                        {"id": 100, "session": "s1", "role": "user", "text": "今天想听音乐", "time": "2026-11-02 09:00:00"},
                        {"id": 101, "session": "s1", "role": "assistant", "text": "聊到音乐 <img src=x onerror=window.__xss=1>", "time": "2026-11-02 09:01:00"},
                        {"id": 102, "session": "s1", "role": "user", "text": "后一句回复", "time": "2026-11-02 09:02:00"},
                    ],
                    "nextCursor": None,
                    "scanned": 3,
                    "available": True,
                },
            )
            return
        if qs.get("q") == "emptybatch":
            if qs.get("cursor") == "50":
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    json={
                        "messages": [
                            {"id": 12, "session": "s0", "role": "user", "text": "命中 emptybatch 的旧消息", "time": "2026-10-01 08:00:00"},
                        ],
                        "nextCursor": None,
                        "scanned": 100,
                        "available": True,
                    },
                )
            else:
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    json={"messages": [], "nextCursor": 50, "scanned": 5000, "available": True},
                )
            return
        route.fulfill(
            status=200,
            content_type="application/json",
            json={
                "messages": [
                    {"id": 101, "session": "s1", "role": "assistant", "text": "聊到音乐 <img src=x onerror=window.__xss=1>", "time": "2026-11-02 09:01:00"},
                    {"id": 100, "session": "s1", "role": "user", "text": "今天想听音乐", "time": "2026-11-02 09:00:00"},
                ],
                "nextCursor": None,
                "scanned": 2,
                "available": True,
            },
        )

    def handle_characters(route):
        char_requests_seen.append(route.request.url)
        route.fulfill(
            status=200,
            content_type="application/json",
            json={"characters": ["测试猫娘", "仅归档角色"]},
        )

    mock_page.route("**/api/chat-history/characters*", handle_characters)
    mock_page.route("**/api/chat-history/messages*", handle_history)

    mock_page.goto(f"{running_server}/memory_browser")
    expect(mock_page.locator("#memory-tab-imprint")).to_have_attribute("aria-selected", "true", timeout=10_000)
    mock_page.wait_for_timeout(150)
    # Lazy loading: no chat-history fetch while staying on Imprint tab.
    assert len(requests_seen) == 0
    assert len(char_requests_seen) == 0

    mock_page.locator("#memory-tab-history").click()
    expect(mock_page.locator("#memory-tab-history")).to_have_attribute("aria-selected", "true")
    rows = mock_page.locator("#memory-history-items .history-row")
    expect(rows).to_have_count(2, timeout=5_000)
    assert len(char_requests_seen) == 1
    # Raw markup stays inert text, never parsed as HTML.
    expect(mock_page.locator("#memory-history-items img")).to_have_count(0)
    assert mock_page.evaluate("() => Boolean(window.__xss)") is False
    # within a day from early to late, whatever order the answer came in
    assert rows.evaluate_all("nodes => nodes.map(node => node.dataset.historyId)") == ["100", "101"]
    expect(rows.last.locator(".history-text")).to_contain_text("<img src=x")

    # Order and clocks live in the small menu and are remembered on this device.
    mock_page.locator("#memory-history-more-btn").click()
    mock_page.locator("#memory-history-order-select").click()
    mock_page.locator(".nk-select__option", has_text="最早在前").click()
    mock_page.locator("#memory-history-show-time-checkbox").uncheck()
    expect(mock_page.locator("#memory-history-items .history-time").first).to_be_hidden()
    mock_page.keyboard.press("Escape")
    expect(mock_page.locator("#memory-history-menu")).to_be_hidden()
    expect(mock_page.locator("#memory-history-more-btn")).to_be_focused()
    assert requests_seen[-1]["order"] == "asc"

    # Search highlights literal hits and never persists the query into localStorage.
    mock_page.locator("#memory-history-search-input").fill("音乐")
    mock_page.locator("#memory-history-search-btn").click()
    hits = mock_page.locator("#memory-history-hits .history-hit")
    expect(hits).to_have_count(2, timeout=5_000)
    expect(mock_page.locator("#memory-history-hits mark")).to_have_count(2)
    expect(mock_page.locator("#memory-history-hits img")).to_have_count(0)
    stored_prefs = mock_page.evaluate("() => window.localStorage.getItem('neko.memoryBrowser.historyPrefs')")
    assert stored_prefs is not None
    assert json.loads(stored_prefs) == {"order": "asc", "times": False}
    assert "音乐" not in stored_prefs

    # The first hit brings its context along; picking another one costs one request and leaves the list alone.
    context = mock_page.locator("#memory-history-context-items")
    expect(context.locator(".history-row.is-hit")).to_have_attribute("data-history-id", "101", timeout=5_000)
    before_context_count = len(requests_seen)
    hits.nth(1).click()
    expect(context.locator(".history-row.is-hit")).to_have_attribute("data-history-id", "100")
    expect(hits).to_have_count(2)
    assert [query.get("anchor") for query in requests_seen[before_context_count:]] == ["100"]
    # Escape from there puts the search away.
    mock_page.keyboard.press("Escape")
    expect(hits).to_have_count(0)
    expect(rows).to_have_count(2)

    # Empty 5,000-row scan batch continues automatically until a hit arrives.
    mock_page.locator("#memory-history-search-input").fill("emptybatch")
    mock_page.locator("#memory-history-search-btn").click()
    expect(mock_page.locator("#memory-history-hits [data-hit-id='12']")).to_be_visible(timeout=5_000)

    # Clear search restores the days before exercising error + retry recovery.
    mock_page.locator("#memory-history-clear-search-btn").click()
    expect(rows).to_have_count(2, timeout=5_000)

    # Error state offers inline retry and recovers; the focus follows to the retry button and on to the days.
    fail_once["armed"] = True
    mock_page.locator("#memory-history-more-btn").click()
    mock_page.locator("#memory-history-role-select").click()
    mock_page.locator(".nk-select__option", has_text=re.compile("^你$")).click()
    mock_page.keyboard.press("Escape")
    alert = mock_page.locator("#memory-history-note [role='alert']")
    expect(alert).to_be_visible(timeout=5_000)
    alert.get_by_role("button").focus()
    mock_page.keyboard.press("Enter")
    # the days of before are still in the page behind the message, so the message has to go first
    expect(alert).to_have_count(0, timeout=5_000)
    expect(rows).to_have_count(2)
    expect(mock_page.locator("#memory-history-items")).to_be_focused()
    assert requests_seen[-1]["role"] == "user"

    # Dark theme + narrow viewport check with zero console errors.
    mock_page.evaluate("() => document.documentElement.setAttribute('data-theme', 'dark')")
    mock_page.set_viewport_size({"width": 760, "height": 900})
    mock_page.wait_for_timeout(120)
    expect(mock_page.locator("#memory-history-items .history-row").first).to_be_visible()
    assert console_errors == []


@pytest.mark.frontend
def test_memory_browser_history_tab_end_to_end_real_sqlite_archive(
    mock_page: Page,
    running_server: str,
    seed_memory_file,
):
    """End-to-end check against real /api/chat-history/messages reading time_indexed.db."""
    import sqlite3
    from contextlib import closing

    db_path = seed_memory_file.parent / "time_indexed.db"
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute(
            "CREATE TABLE time_indexed_original"
            "(id INTEGER PRIMARY KEY, session_id TEXT, message TEXT, timestamp TEXT)"
        )
        rows = [
            (
                1,
                "sess-a-turn1",
                json.dumps({"type": "human", "data": {"content": "昨晚去看星空了", "metadata": {}}}),
                "2026-11-10 21:00:00.123456",
            ),
            (
                2,
                "sess-a-turn2",
                json.dumps(
                    {
                        "type": "ai",
                        "data": {
                            "content": "星空真漂亮 SECRET_ACTION_NOTE",
                            "additional_kwargs": {"anti_repeat_visible_text_length": "5"},
                            "metadata": {},
                        },
                    }
                ),
                "2026-11-10 21:01:00",
            ),
            (
                3,
                "sess-b-turn1",
                json.dumps({"type": "human", "data": {"content": "今天喝了桂花拿铁", "metadata": {}}}),
                "2026-11-11 09:30:00",
            ),
            (
                4,
                "sess-b-turn2",
                json.dumps({"type": "ai", "data": {"content": "😀 Auf der Straße spazieren", "metadata": {}}}),
                "2026-11-11 09:31:00",
            ),
        ]
        db.executemany("INSERT INTO time_indexed_original VALUES(?,?,?,?)", rows)

    # Seed an archive-only character with time_indexed.db and NO recent.json file.
    archive_only_name = "仅归档猫娘"
    archive_only_dir = seed_memory_file.parent.parent / archive_only_name
    archive_only_dir.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(archive_only_dir / "time_indexed.db")) as db, db:
        db.execute(
            "CREATE TABLE time_indexed_original"
            "(id INTEGER PRIMARY KEY, session_id TEXT, message TEXT, timestamp TEXT)"
        )
        db.execute(
            "INSERT INTO time_indexed_original VALUES(?,?,?,?)",
            (
                1,
                "only-s1",
                json.dumps({"type": "human", "data": {"content": "没有 recent 文件也能查看归档", "metadata": {}}}),
                "2026-11-12 08:00:00",
            ),
        )

    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    mock_page.goto(f"{running_server}/memory_browser?tab=history")

    expect(mock_page.locator("#memory-tab-history")).to_have_attribute("aria-selected", "true", timeout=10_000)
    items = mock_page.locator("#memory-history-items .history-row")
    expect(items).to_have_count(4, timeout=10_000)
    # the latest day first, each day from early to late
    assert items.evaluate_all("nodes => nodes.map(node => node.dataset.historyId)") == ["3", "4", "1", "2"]
    expect(mock_page.locator("#memory-history-items")).not_to_contain_text("SECRET_ACTION_NOTE")
    expect(mock_page.locator("#memory-history-items [data-history-id='2']")).to_contain_text("星空真漂亮")
    # The clock is enough inside a day; the full time, without its microseconds, is on hover.
    clock = mock_page.locator("#memory-history-items [data-history-id='1'] .history-time")
    expect(clock).to_have_text("21:00")
    expect(clock).to_have_attribute("title", "2026-11-10 21:00:00")

    # Casefold search highlights Unicode expansions such as STRASSE -> Straße in the list and in the context.
    mock_page.locator("#memory-history-search-input").fill("STRASSE")
    mock_page.locator("#memory-history-search-btn").click()
    expect(mock_page.locator("#memory-history-hits .history-hit")).to_have_count(1, timeout=5_000)
    expect(mock_page.locator("#memory-history-hits mark")).to_have_text("Straße")
    expect(mock_page.locator("#memory-history-context-items mark")).to_have_text("Straße", timeout=5_000)
    mock_page.locator("#memory-history-clear-search-btn").click()
    expect(items).to_have_count(4, timeout=5_000)

    # one of two lines: the context stops at the sitting, the line that was found is marked
    mock_page.locator("#memory-history-search-input").fill("星空真漂亮")
    mock_page.keyboard.press("Enter")
    ctx_rows = mock_page.locator("#memory-history-context-items .history-row")
    expect(ctx_rows).to_have_count(2, timeout=5_000)
    expect(mock_page.locator("#memory-history-context-items .is-hit")).to_have_attribute("data-history-id", "2")
    mock_page.locator("#memory-history-whole-day-btn").click()
    expect(mock_page.locator("#memory-history-items [data-day='2026-11-10'] .history-row")).to_have_count(2)
    expect(mock_page.locator("#memory-history-toc .history-day[aria-current='true']")).to_have_attribute("data-day", "2026-11-10")

    # Archive-only character without recent.json is selectable and readable without creating recent.json.
    mock_page.locator("#memory-history-more-btn").click()
    mock_page.locator("#memory-history-character-select").click()
    mock_page.locator(".nk-select__option", has_text=archive_only_name).click()
    expect(items).to_have_count(1, timeout=5_000)
    expect(items.first).to_contain_text("没有 recent 文件也能查看归档")
    assert not (archive_only_dir / "recent.json").exists()
    assert not (seed_memory_file.parent.parent / f"recent_{archive_only_name}.json").exists()


# ── The recent tab: her memo on the left, the chat on the right ──

RECENT_TALK = [
    {"type": "system", "data": {"content": "先前对话的备忘录: 主要的一段。\n\n---\n\n更早的一段。"}},
    {"type": "ai", "data": {"content": "[20261209 Wed 22:33] 那我们周五晚上八点。"}},
    {"type": "human", "data": {"content": "早上好"}},
    {"type": "ai", "data": {"content": "[20261210 Thu 08:35] 早呀！先吃点东西。"}},
    {"type": "ai", "data": {"content": "[20261210 Thu 08:36] 围巾别忘了。"}},
    {"type": "human", "data": {"content": "围上了"}},
]


def _open_recent_talk(page: Page, running_server: str, memory_file: Path, rows: list[dict] | None = None, **kwargs):
    """Write these rows as the recent file, open the recent tab on them and return the live list of saved payloads."""
    memory_file.write_text(json.dumps(RECENT_TALK if rows is None else rows, ensure_ascii=False), encoding="utf-8")
    _install_ready_memory_browser_routes(page, memory_file, **kwargs)
    saves: list[dict] = []

    def save(route):
        saves.append(_request_json(route))
        route.fulfill(json={"success": True, "need_refresh": False, "fingerprint": f"fp{len(saves)}", "identity_token": "token"})

    page.unroute("**/api/memory/recent_file/save")
    page.route("**/api/memory/recent_file/save", save)
    page.clock.set_fixed_time("2026-12-11T12:00:00")
    page.goto(f"{running_server}/memory_browser?tab=recent")
    expect(page.locator("#memory-recent-shell")).to_have_attribute("data-recent-state", "ready", timeout=10000)
    return saves


def _unsaved(page: Page, count: int) -> None:
    status = page.locator("#memory-unsaved-status")
    if count:
        expect(status).to_have_text(f"有 {count} 处改动还没保存")
        expect(page.locator("#save-memory-btn")).to_be_visible()
    else:
        expect(status).to_be_hidden()
        expect(page.locator("#save-memory-btn")).to_be_hidden()
    assert page.evaluate("window._memoryHasUnsavedChanges") is bool(count)


def _has_focus(page: Page, selector: str) -> bool:
    return page.evaluate("selector => document.activeElement.matches(selector)", selector)


@pytest.mark.frontend
def test_recent_chat_is_dated_grouped_and_opens_on_the_last_line(mock_page: Page, running_server: str, seed_memory_file: Path):
    rows = RECENT_TALK + [
        {"type": "human", "data": {"content": f"第 {i} 句，凑够一屏用的"}} for i in range(40)
    ]
    _open_recent_talk(mock_page, running_server, seed_memory_file, rows)
    lines = mock_page.locator(RECENT_LINES)
    expect(lines).to_have_count(45)
    # it opens on the latest line, and the fade at the bottom is gone there
    expect(lines.last).to_be_in_viewport()
    expect(mock_page.locator("#memory-chat-edit")).to_have_class(re.compile(r"\bis-scrolled-to-end\b"))

    # The days stand between the lines. A line of yours carries no time: the one she answers right away belongs to her day.
    layout = mock_page.locator("#memory-chat-edit .recent-chat > *").evaluate_all(
        "nodes => nodes.slice(0, 8).map(node => node.matches('h3') ? node.textContent"
        " : node.dataset.role + (node.querySelector('.recent-face') ? ' face' : '') + ' ' + (node.querySelector('time')?.textContent ?? '-'))"
    )
    assert layout == ["12月9日 周三", "ai face 22:33", "12月10日 周四", "human -", "ai face 08:35", "ai 08:36", "human -", "human -"]
    expect(mock_page.locator("#memory-recent-count")).to_have_text("对话 45 句")

    # Reading further up and coming back from another tab stays where it was.
    mock_page.evaluate("document.getElementById('memory-chat-edit').scrollTop = 200")
    mock_page.locator("#memory-tab-history").click()
    mock_page.locator("#memory-tab-recent").click()
    assert mock_page.evaluate("document.getElementById('memory-chat-edit').scrollTop") == 200


@pytest.mark.frontend
def test_recent_line_actions_follow_the_pointer_and_the_keyboard(mock_page: Page, running_server: str, seed_memory_file: Path):
    _open_recent_talk(mock_page, running_server, seed_memory_file)
    lines = mock_page.locator(RECENT_LINES)
    first, second = lines.nth(0), lines.nth(1)
    expect(first.locator(".delete-btn")).to_be_hidden()
    first.hover()
    expect(first.locator(".edit-btn")).to_be_visible()
    expect(first.locator(".delete-btn")).to_be_visible()
    expect(second.locator(".delete-btn")).to_be_hidden()
    mock_page.mouse.move(2, 2)
    expect(first.locator(".delete-btn")).to_be_hidden()

    # By keyboard: the line itself, then its two actions, in that order on both sides of the chat.
    second.locator(".chat-bubble").focus()
    mock_page.keyboard.press("Tab")
    assert _has_focus(mock_page, ".chat-item[data-role='human'] .edit-btn")
    expect(second.locator(".delete-btn")).to_be_visible()
    mock_page.keyboard.press("Tab")
    mock_page.keyboard.press("Enter")
    expect(lines).to_have_count(4)
    # the button went away with its line: the focus is on the line that took its place
    expect(lines.nth(1).locator(".chat-bubble")).to_be_focused()
    expect(lines.nth(1)).to_contain_text("早呀！先吃点东西。")
    _unsaved(mock_page, 1)


@pytest.mark.frontend
def test_recent_line_is_edited_in_place_and_the_count_is_exact(mock_page: Page, running_server: str, seed_memory_file: Path):
    saves = _open_recent_talk(mock_page, running_server, seed_memory_file)
    lines = mock_page.locator(RECENT_LINES)
    hers = lines.nth(2)
    box = mock_page.locator(".chat-bubble-inline-input")
    _unsaved(mock_page, 0)

    # Typing is already a change: nothing has been confirmed yet, and leaving would ask.
    hers.locator(".chat-bubble").focus()
    mock_page.keyboard.press("Enter")
    expect(box).to_be_focused()
    expect(box).to_have_value("早呀！先吃点东西。")
    box.press_sequentially("再出门")
    _unsaved(mock_page, 1)
    # Escape puts the line back as it was, and back where the keyboard was
    mock_page.keyboard.press("Escape")
    expect(hers.locator(".chat-bubble")).to_have_text("早呀！先吃点东西。")
    expect(hers.locator(".chat-bubble")).to_be_focused()
    _unsaved(mock_page, 0)

    # Emptied is not changed; the buttons under the box work with a pointer (pressing them does not close the box first).
    _line_action(mock_page, hers, "edit-btn").click()
    box.fill("   ")
    _unsaved(mock_page, 0)
    box.fill("早呀，改过了")
    mock_page.locator(".recent-edit").get_by_role("button", name="改好了").click()
    expect(box).to_have_count(0)
    expect(hers).to_have_class(re.compile(r"\bis-changed\b"))
    expect(hers.locator(".recent-changed")).to_be_visible()
    # A click elsewhere keeps what was typed, and lands where it was aimed although the box under it folds away.
    lines.nth(1).locator(".chat-bubble").dblclick()
    box.fill("早上好呀")
    _line_action(mock_page, lines.nth(4), "delete-btn").click()
    expect(lines).to_have_count(4)
    expect(lines.nth(1).locator(".chat-bubble")).to_have_text("早上好呀")
    _edit_memo(mock_page).fill("主要的一段，改了。")
    _edit_memo(mock_page, older=True).fill("更早的一段，也改了。")
    _unsaved(mock_page, 5)

    # Typed back to what the file says, it no longer counts.
    mock_page.locator(f"{RECENT_NOTE} .memo-textarea--older").fill("更早的一段。")
    _unsaved(mock_page, 4)
    _recent_view(mock_page, memo=False)
    lines.nth(1).locator(".chat-bubble").dblclick()
    box.fill("早上好")
    mock_page.keyboard.press("Control+Enter")
    expect(lines.nth(1)).not_to_have_class(re.compile(r"\bis-changed\b"))
    _unsaved(mock_page, 3)

    mock_page.locator("#save-memory-btn").click()
    _unsaved(mock_page, 0)
    expect(mock_page.locator("#save-status")).to_have_text("保存成功")
    expect(mock_page.locator(".chat-item.is-changed")).to_have_count(0)
    # the pressed button is gone: the focus is kept on the chat, not dropped on the page
    assert _has_focus(mock_page, "#memory-chat-edit")
    assert saves[0]["fingerprint"] == "fp:recent_测试猫娘.json"
    assert saves[0]["identity_token"] == "token:recent_测试猫娘.json"
    assert saves[0]["chat"] == [
        {"role": "system", "text": "先前对话的备忘录: 主要的一段，改了。\n\n---\n\n更早的一段。", "source_index": 0, "theater": False},
        {"role": "ai", "text": "[20261209 Wed 22:33] 那我们周五晚上八点。", "source_index": 1, "theater": False},
        {"role": "human", "text": "早上好", "source_index": 2, "theater": False},
        {"role": "ai", "text": "[20261210 Thu 08:35] 早呀，改过了", "source_index": 3, "theater": False},
        {"role": "ai", "text": "[20261210 Thu 08:36] 围巾别忘了。", "source_index": 4, "theater": False},
    ]


@pytest.mark.frontend
def test_recent_line_typed_back_is_the_line_of_the_file_again(mock_page: Page, running_server: str, seed_memory_file: Path):
    """Changed, confirmed, then changed back in a second go: to the letter what the file holds, so nothing to save."""
    rows = [*RECENT_TALK, {"type": "ai", "data": {"content": "没有写时间的一句"}}]
    _open_recent_talk(mock_page, running_server, seed_memory_file, rows)
    line = mock_page.locator(RECENT_LINES).last
    for text, count in (("改成了别的", 1), ("没有写时间的一句", 0)):
        line.locator(".chat-bubble").dblclick()
        mock_page.locator(".chat-bubble-inline-input").fill(text)
        mock_page.keyboard.press("Control+Enter")
        expect(line.locator(".chat-bubble")).to_have_text(text)
        _unsaved(mock_page, count)


@pytest.mark.frontend
@pytest.mark.parametrize("saved", [True, False])
def test_recent_line_typed_back_while_it_is_being_saved_is_a_change_again(
    mock_page: Page, running_server: str, seed_memory_file: Path, saved: bool,
):
    """The file will hold what was sent off, so the old words are unsaved ones, unless that saving fails."""
    rows = [*RECENT_TALK, {"type": "ai", "data": {"content": "没有写时间的一句"}}]
    _open_recent_talk(mock_page, running_server, seed_memory_file, rows)
    held: list = []
    mock_page.route("**/api/memory/recent_file/save", lambda route: held.append(route))
    line = mock_page.locator(RECENT_LINES).last

    def write(text: str) -> None:
        line.locator(".chat-bubble").dblclick()
        mock_page.locator(".chat-bubble-inline-input").fill(text)
        mock_page.keyboard.press("Control+Enter")
        expect(line.locator(".chat-bubble")).to_have_text(text)

    write("改成了别的")
    mock_page.locator("#save-memory-btn").click()
    _wait_until(mock_page, lambda: held)
    write("没有写时间的一句")
    assert mock_page.evaluate("window._memoryHasUnsavedChanges") is True
    held[0].fulfill(json={"success": True, "need_refresh": False, "fingerprint": "fp1", "identity_token": "token"} if saved
                    else {"success": False, "error": "写不进去"})
    expect(mock_page.locator("#memory-save-bar")).to_have_attribute("aria-busy", "false")
    _unsaved(mock_page, 1 if saved else 0)


@pytest.mark.frontend
def test_recent_day_that_comes_twice_does_not_slide_from_the_place_of_the_other(
    mock_page: Page, running_server: str, seed_memory_file: Path,
):
    rows = [{"type": "ai", "data": {"content": f"[{stamp}] {text}"}} for stamp, text in (
        ("20261209 Wed 09:00", "第一句"), ("20261210 Thu 09:00", "第二句"), ("20261211 Fri 09:00", "第三句"),
        ("20261211 Fri 09:01", "第四句"), ("20261210 Thu 09:02", "第五句"), ("20261210 Thu 09:03", "第六句"),
    )]
    mock_page.add_init_script("""(() => {
        const play = Element.prototype.animate;
        window.__slid = [];
        Element.prototype.animate = function (...args) {
            const key = this.getAttribute('data-chat-row-key');
            if (key && String(args[0]?.[0]?.transform).startsWith('translateY')) window.__slid.push(key);
            return play.apply(this, args);
        };
    })()""")
    _open_recent_talk(mock_page, running_server, seed_memory_file, rows)
    days = mock_page.locator("#memory-chat-edit .recent-day")
    expect(days).to_have_text(["12月9日 周三", "12月10日 周四", "12月11日 周五", "12月10日 周四"])
    _line_action(mock_page, mock_page.locator(RECENT_LINES).nth(2), "delete-btn").click()
    expect(mock_page.locator(RECENT_LINES)).to_have_count(5)
    mock_page.wait_for_function("window.__slid.length > 0")
    _settle_animations(mock_page.locator("#memory-chat-edit"))
    twice = days.nth(1).get_attribute("data-chat-row-key")
    assert twice and twice == days.nth(3).get_attribute("data-chat-row-key")
    assert twice not in mock_page.evaluate("window.__slid")


@pytest.mark.frontend
def test_recent_memo_can_be_written_where_there_was_none(mock_page: Page, running_server: str, seed_memory_file: Path):
    saves = _open_recent_talk(mock_page, running_server, seed_memory_file, [])
    note = mock_page.locator(RECENT_NOTE)
    expect(note).to_contain_text("还没有要记的，等我们多聊几句")
    expect(mock_page.locator("#memory-chat-edit")).to_contain_text("最近还没有聊过")
    expect(mock_page.locator("#memory-recent-refresh")).to_be_visible()
    expect(mock_page.locator("#clear-memory-btn")).to_be_hidden()

    box = _edit_memo(mock_page)
    box.fill("周五一起看电影")
    _unsaved(mock_page, 1)
    note.get_by_role("button", name="取消").click()
    expect(note).to_contain_text("还没有要记的")
    expect(note.locator(".recent-note-pen")).to_be_focused()
    _unsaved(mock_page, 0)

    _edit_memo(mock_page).fill("周五一起看电影")
    note.get_by_role("button", name="改好了").click()
    expect(note.locator(".recent-note-text")).to_have_text("周五一起看电影")
    mock_page.locator("#save-memory-btn").press("Enter")
    _unsaved(mock_page, 0)
    expect(mock_page.locator('.recent-orbit-switch [aria-controls="memory-recent-note"]')).to_be_focused()
    assert saves[0]["chat"] == [{"role": "system", "text": "先前对话的备忘录: 周五一起看电影", "theater": False}]

    # A click on the words opens them too; dragging over them is for copying and opens nothing.
    words = note.locator(".recent-note-text")
    box = words.bounding_box()
    mock_page.mouse.move(box["x"] + 2, box["y"] + 12)
    mock_page.mouse.down()
    mock_page.mouse.move(box["x"] + 60, box["y"] + 12, steps=5)
    mock_page.mouse.up()
    assert mock_page.evaluate("getSelection().toString()") != ""
    expect(note.locator("textarea")).to_have_count(0)
    mock_page.evaluate("getSelection().removeAllRanges()")
    words.click()
    expect(note.locator("textarea")).to_be_focused()
    # emptied, it is stored the way the rest of the program writes "no memo"
    mock_page.keyboard.press("Control+a")
    mock_page.keyboard.press("Delete")
    _unsaved(mock_page, 1)
    mock_page.locator("#save-memory-btn").click()
    _unsaved(mock_page, 0)
    assert saves[1]["chat"] == [{"role": "system", "text": "先前对话的备忘录: 无。", "theater": False, "source_index": 0}]
    expect(note).to_contain_text("还没有要记的")


@pytest.mark.frontend
def test_recent_older_memo_folds_and_a_foreign_prefix_is_not_shown(mock_page: Page, running_server: str, seed_memory_file: Path):
    rows = [{"type": "system", "data": {"content": "Memo from prior conversations: The main part.\n---\nThe older part."}}, *RECENT_TALK[1:]]
    _open_recent_talk(mock_page, running_server, seed_memory_file, rows)
    note = mock_page.locator(RECENT_NOTE)
    _recent_view(mock_page, memo=True)
    expect(note.locator(".recent-note-text")).to_have_text(["The main part.", "The older part."])
    fold = note.get_by_role("button", name="较久前", exact=True)
    expect(fold).to_have_attribute("aria-expanded", "true")
    fold.click()
    expect(note.locator(".recent-note-text")).to_have_text(["The main part."])
    expect(fold).to_be_focused()
    fold.click()
    expect(note.locator(".recent-note-text")).to_have_count(2)


@pytest.mark.frontend
def test_recent_clear_survives_pending_save_and_warns_on_partial_cleanup(
    mock_page: Page, running_server: str, seed_memory_file: Path,
):
    _open_recent_talk(mock_page, running_server, seed_memory_file, RECENT_TALK[:2])
    held: list = []
    mock_page.route("**/api/memory/recent_file/save", lambda route: held.append(route))
    save = mock_page.locator("#save-memory-btn")
    bar = mock_page.locator("#memory-save-bar")
    _edit_memo(mock_page).fill("改过的备忘录")
    save.click()
    _wait_until(mock_page, lambda: held)
    assert "clear_dialogue" not in _request_json(held[0])

    _recent_view(mock_page, memo=False)
    mock_page.locator("#clear-memory-btn").click()
    expect(mock_page.locator(RECENT_LINES)).to_have_count(0)
    held[0].fulfill(json={"success": True, "fingerprint": "fp1", "identity_token": "token1"})
    expect(bar).to_have_attribute("aria-busy", "false")
    _unsaved(mock_page, 1)
    save.click()
    _wait_until(mock_page, lambda: len(held) == 2)
    assert _request_json(held[1])["clear_dialogue"] is True
    mock_page.evaluate("""() => {
        const channel = new BroadcastChannel('neko_page_channel');
        channel.onmessage = ({data}) => {
            if (data.action !== 'memory_edited') return;
            window.__refreshedCat = data.catgirl_name;
            channel.close();
        };
    }""")
    held[1].fulfill(json={
        "success": True, "recovery_backup_cleanup_failed": True, "need_refresh": True,
        "fingerprint": "fp2", "identity_token": "token2", "catgirl_name": "测试猫娘",
    })
    _unsaved(mock_page, 0)
    status = mock_page.locator("#save-status")
    expect(status).to_have_attribute("role", "alert")
    expect(status).to_have_text("对话已清空，但恢复副本未能全部清理。")
    mock_page.wait_for_function("window.__refreshedCat === '测试猫娘'")

    _edit_memo(mock_page).fill("又改了备忘录")
    save.click()
    _wait_until(mock_page, lambda: len(held) == 3)
    payload = _request_json(held[2])
    assert "clear_dialogue" not in payload
    assert (payload["fingerprint"], payload["identity_token"]) == ("fp2", "token2")
    held[2].fulfill(json={"success": True, "fingerprint": "fp3", "identity_token": "token3"})
    _unsaved(mock_page, 0)


@pytest.mark.frontend
def test_recent_backup_clear_remains_available_after_late_startup(
    mock_page: Page, running_server: str, seed_memory_file: Path,
):
    # Hold the fallback lookup after the role list has scheduled its auto-selection.
    mock_page.add_init_script("""
        (() => {
            const nativeFetch = window.fetch.bind(window);
            const resume = new Promise(resolve => { window.__resumeMemoryStartup = resolve; });
            window.fetch = async (input, init) => {
                if (String(input).includes('/api/characters/current_catgirl')
                        && document.querySelector('#memory-file-list .cat-btn')) {
                    await resume;
                }
                return nativeFetch(input, init);
            };
            window.addEventListener('neko:memory-storage-ready', () => {
                window.__memoryStartupFinished = true;
            }, { once: true });
        })();
    """)
    _open_recent_talk(mock_page, running_server, seed_memory_file, RECENT_TALK[:2])
    saves = []

    def save(route):
        saves.append(_request_json(route))
        route.fulfill(json={
            "success": True, "recovery_backup_cleanup_failed": len(saves) == 1,
            "fingerprint": "after-clear", "identity_token": "same-file",
        })

    mock_page.route("**/api/memory/recent_file/save", save)
    clear = mock_page.locator("#clear-memory-btn")
    submit = mock_page.locator("#save-memory-btn")
    status = mock_page.locator("#save-status")
    clear.click()
    expect(mock_page.locator(RECENT_LINES)).to_have_count(0)
    submit.click()
    expect(status).to_have_text("对话已清空，但恢复副本未能全部清理。")
    assert not mock_page.evaluate("Boolean(window.__memoryStartupFinished)")
    mock_page.evaluate("window.__resumeMemoryStartup()")
    mock_page.wait_for_function("window.__memoryStartupFinished")
    expect(status).to_be_visible()
    expect(clear).to_have_text("清理恢复副本")
    clear.click()
    _unsaved(mock_page, 1)
    expect(status).to_have_text("点「保存」后，清理该角色当前的所有对话恢复副本。")
    assert len(saves) == 1
    submit.click()
    _unsaved(mock_page, 0)
    assert len(saves) == 2 and saves[1]["clear_dialogue"] is True
    assert (saves[1]["fingerprint"], saves[1]["identity_token"]) == ("after-clear", "same-file")
    expect(clear).to_be_hidden()


@pytest.mark.frontend
def test_recent_backup_clear_survives_refresh_and_discard_without_granting_permission(
    mock_page: Page, running_server: str, seed_memory_file: Path,
):
    _open_recent_talk(mock_page, running_server, seed_memory_file, RECENT_TALK[:2])
    saves = []

    def save(route):
        saves.append(_request_json(route))
        route.fulfill(json={
            "success": True, "recovery_backup_cleanup_failed": len(saves) == 1,
            "fingerprint": "saved", "identity_token": saves[-1]["identity_token"],
        })

    mock_page.route("**/api/memory/recent_file/save", save)
    clear = mock_page.locator("#clear-memory-btn")
    submit = mock_page.locator("#save-memory-btn")
    clear.click()
    expect(mock_page.locator(RECENT_LINES)).to_have_count(0)
    submit.click()
    expect(clear).to_have_text("清理恢复副本")

    seed_memory_file.write_text(json.dumps([{"type": "system", "data": {"content": "重读后的备忘录"}}]), encoding="utf-8")
    mock_page.locator("#memory-recent-refresh").click()
    expect(mock_page.locator(f"{RECENT_NOTE} .recent-note-text").first).to_have_text("重读后的备忘录")
    expect(clear).to_have_text("清理恢复副本")
    clear.click()
    _unsaved(mock_page, 1)
    mock_page.locator("#discard-memory-btn").click()
    mock_page.locator(".modal-overlay").get_by_role("button", name="放弃修改").click()
    _unsaved(mock_page, 0)
    expect(clear).to_be_enabled()
    expect(clear).to_have_text("清理恢复副本")

    _edit_memo(mock_page).fill("只改备忘录")
    submit.click()
    _unsaved(mock_page, 0)
    assert len(saves) == 2 and "clear_dialogue" not in saves[1]
    _recent_view(mock_page, memo=False)
    clear.click()
    submit.click()
    _unsaved(mock_page, 0)
    assert len(saves) == 3 and saves[2]["clear_dialogue"] is True
    expect(clear).to_be_hidden()


@pytest.mark.frontend
def test_recent_clear_warns_before_switching_away_after_save(
    mock_page: Page, running_server: str, seed_memory_file: Path,
):
    _open_recent_talk(
        mock_page, running_server, seed_memory_file, RECENT_TALK[:2],
        recent_files=["recent_测试猫娘.json", "recent_备用猫娘.json"], current_catgirl="测试猫娘",
    )
    mock_page.route("**/api/memory/recent_file/save", lambda route: route.fulfill(json={
        "success": True, "recovery_backup_cleanup_failed": True,
        "fingerprint": "fp1", "identity_token": "token1",
    }))
    mock_page.locator("#clear-memory-btn").click()
    expect(mock_page.locator(RECENT_LINES)).to_have_count(0)
    _open_role_list(mock_page)
    target = mock_page.locator("#memory-file-list .cat-btn", has_text="备用猫娘")
    target.click()
    mock_page.locator("#memory-unsaved-switch-save").click()
    expect(mock_page.locator(".modal-overlay .modal-body")).to_have_text("对话已清空，但恢复副本未能全部清理。")
    expect(target).to_have_attribute("aria-current", "false")
    mock_page.keyboard.press("Escape")
    expect(target).to_have_attribute("aria-current", "true")
    _unsaved(mock_page, 0)


@pytest.mark.frontend
def test_recent_clear_discard_does_not_mark_last_line_delete_as_clear(
    mock_page: Page, running_server: str, seed_memory_file: Path,
):
    saves = _open_recent_talk(mock_page, running_server, seed_memory_file, RECENT_TALK[:2])
    lines = mock_page.locator(RECENT_LINES)
    mock_page.locator("#clear-memory-btn").click()
    expect(lines).to_have_count(0)
    mock_page.locator("#discard-memory-btn").click()
    mock_page.locator(".modal-overlay").get_by_role("button", name="放弃修改").click()
    expect(lines).to_have_count(1)
    _unsaved(mock_page, 0)
    _line_action(mock_page, lines.first, "delete-btn").click()
    expect(lines).to_have_count(0)
    mock_page.locator("#save-memory-btn").click()
    _unsaved(mock_page, 0)
    assert "clear_dialogue" not in saves[0]


@pytest.mark.frontend
def test_recent_discard_asks_and_reads_the_file_again(mock_page: Page, running_server: str, seed_memory_file: Path):
    _open_recent_talk(mock_page, running_server, seed_memory_file)
    lines = mock_page.locator(RECENT_LINES)
    _line_action(mock_page, lines.nth(0), "delete-btn").click()
    expect(lines).to_have_count(4)
    _edit_memo(mock_page).fill("写了一半")
    _unsaved(mock_page, 2)

    mock_page.locator("#discard-memory-btn").click()
    dialog = mock_page.locator(".modal-overlay")
    expect(dialog.locator(".modal-title")).to_have_text("放弃这些改动？")
    expect(dialog.locator(".modal-body")).to_have_text("2 处改动都不要了，回到上次保存时的样子。")
    dialog.get_by_role("button", name="接着改").click()
    expect(dialog).to_have_count(0)
    _unsaved(mock_page, 2)
    expect(mock_page.locator(f"{RECENT_NOTE} textarea")).to_have_value("写了一半")

    # the file has moved on meanwhile: discarding shows what it says now
    rows = RECENT_TALK + [{"type": "human", "data": {"content": "后来又聊的一句"}}]
    seed_memory_file.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    mock_page.locator("#discard-memory-btn").click()
    dialog.get_by_role("button", name="放弃修改").click()
    expect(lines).to_have_count(6)
    expect(lines.last).to_contain_text("后来又聊的一句")
    expect(mock_page.locator(f"{RECENT_NOTE} .recent-note-text").first).to_have_text("主要的一段。")
    _unsaved(mock_page, 0)


@pytest.mark.frontend
def test_recent_refresh_keeps_the_place_and_never_drops_what_was_typed(mock_page: Page, running_server: str, seed_memory_file: Path):
    rows = RECENT_TALK + [{"type": "human", "data": {"content": f"第 {i} 句，凑够一屏用的"}} for i in range(40)]
    saves = _open_recent_talk(mock_page, running_server, seed_memory_file, rows)
    lines = mock_page.locator(RECENT_LINES)
    refresh = mock_page.locator("#memory-recent-refresh")
    expect(lines).to_have_count(45)

    def grow(text: str, drop: int = 0) -> None:
        rows.append({"type": "human", "data": {"content": text}})
        seed_memory_file.write_text(json.dumps([rows[0], *rows[1 + drop:]], ensure_ascii=False), encoding="utf-8")

    # at the end: still at the end, on the new last line
    grow("新的一句")
    refresh.click()
    expect(lines).to_have_count(46)
    expect(lines.last).to_have_text(re.compile("新的一句"))
    expect(lines.last).to_be_in_viewport()

    # further up: the line being read stays put, also when the oldest lines have moved into her memo
    top_of = """text => {
        const row = [...document.querySelectorAll('#memory-chat-edit .chat-item')].find(node => node.textContent.includes(text));
        return Math.round(row.getBoundingClientRect().top);
    }"""
    mock_page.evaluate("document.getElementById('memory-chat-edit').scrollTop = 500")
    mock_page.wait_for_timeout(100)
    before = mock_page.evaluate(top_of, "第 12 句")
    grow("又一句", drop=3)
    refresh.click()
    expect(lines).to_have_count(44)
    assert abs(mock_page.evaluate(top_of, "第 12 句") - before) <= 1

    # with something unsaved it asks first, the same way as switching the role does
    _edit_memo(mock_page).fill("还没保存的一段")
    _recent_view(mock_page, memo=False)
    refresh.click()
    dialog = mock_page.locator("#memory-unsaved-switch-dialog")
    expect(dialog.locator("#memory-unsaved-switch-title")).to_have_text("重新读一遍？")
    expect(dialog.locator("#memory-unsaved-switch-save")).to_have_text("保存并刷新")
    mock_page.locator("#memory-unsaved-switch-cancel").click()
    expect(dialog).to_be_hidden()
    expect(refresh).to_be_focused()
    expect(mock_page.locator(f"{RECENT_NOTE} .recent-note-text").first).to_have_text("还没保存的一段")
    _unsaved(mock_page, 1)
    refresh.click()
    mock_page.locator("#memory-unsaved-switch-save").click()
    expect(dialog).to_be_hidden()
    assert len(saves) == 1 and saves[0]["chat"][0]["text"].startswith("先前对话的备忘录: 还没保存的一段")
    _unsaved(mock_page, 0)
    _edit_memo(mock_page).fill("不要了的一段")
    _recent_view(mock_page, memo=False)
    refresh.click()
    mock_page.locator("#memory-unsaved-switch-discard").click()
    expect(mock_page.locator(f"{RECENT_NOTE} .recent-note-text").first).to_have_text("主要的一段。")
    _unsaved(mock_page, 0)


@pytest.mark.frontend
def test_recent_sync_notice_waits_for_an_open_input_box(mock_page: Page, running_server: str, seed_memory_file: Path):
    """A box that is open but still unchanged must not vanish under the caret; the refresh happens once it is closed."""
    _open_recent_talk(mock_page, running_server, seed_memory_file)
    lines = mock_page.locator(RECENT_LINES)
    lines.nth(1).locator(".chat-bubble").dblclick()
    box = mock_page.locator(".chat-bubble-inline-input")
    expect(box).to_be_focused()
    rows = RECENT_TALK + [{"type": "ai", "data": {"content": "别处新聊的一句"}}]
    seed_memory_file.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    mock_page.evaluate("""() => { const channel = new BroadcastChannel('neko_page_channel');
        channel.postMessage({action: 'recent_memory_changed', catgirl_name: '测试猫娘'}); channel.close(); }""")
    mock_page.wait_for_timeout(200)
    expect(box).to_be_focused()
    expect(lines).to_have_count(5)
    mock_page.keyboard.press("Escape")
    expect(lines).to_have_count(6)
    expect(lines.last).to_contain_text("别处新聊的一句")

    # The notice finds no box open, but one is opened while the list of roles is still being asked for.
    held: list = []
    mock_page.route("**/api/memory/recent_files", lambda route: held.append(route))
    for count, text in ((7, "又一句"), (8, "再一句")):
        rows.append({"type": "ai", "data": {"content": text}})
        seed_memory_file.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        mock_page.evaluate("""() => { const channel = new BroadcastChannel('neko_page_channel');
            channel.postMessage({action: 'recent_memory_changed', catgirl_name: '测试猫娘'}); channel.close(); }""")
        _wait_until(mock_page, lambda: held)
        if count == 7:
            box = _edit_memo(mock_page)
        else:
            _recent_view(mock_page, memo=False)
            lines.nth(1).locator(".chat-bubble").dblclick()
        expect(box).to_be_focused()
        held.pop().fallback()
        mock_page.wait_for_timeout(250)
        expect(box).to_be_focused()
        expect(lines).to_have_count(count - 1)
        # the list was drawn anew: the role shown is still the one marked in it
        expect(mock_page.locator("#memory-file-list .cat-btn[aria-current='true']")).to_have_count(1)
        mock_page.keyboard.press("Escape")
        _wait_until(mock_page, lambda: held)
        held.pop().fallback()
        expect(lines).to_have_count(count)
        expect(lines.last).to_contain_text(text)
        box = mock_page.locator(".chat-bubble-inline-input")


@pytest.mark.frontend
def test_recent_read_failure_offers_a_retry_and_a_failed_refresh_keeps_the_page(
    mock_page: Page, running_server: str, seed_memory_file: Path
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    broken = {"on": True}
    mock_page.route(
        "**/api/memory/recent_file?**",
        lambda route: route.fulfill(status=500, json={"success": False, "error": "x"}) if broken["on"] else route.fallback(),
    )
    mock_page.goto(f"{running_server}/memory_browser?tab=recent")
    chat = mock_page.locator("#memory-chat-edit")
    expect(chat.locator("[role='alert']")).to_contain_text("近期对话没读出来", timeout=10000)
    expect(mock_page.locator(".recent-side")).to_be_hidden()
    broken["on"] = False
    retry = chat.get_by_role("button", name="重试")
    retry.focus()
    mock_page.keyboard.press("Enter")
    expect(mock_page.locator(RECENT_LINES)).to_have_count(2)
    assert not _has_focus(mock_page, "body")

    refresh, status = mock_page.locator("#memory-recent-refresh"), mock_page.locator("#save-status")
    broken["on"] = True
    refresh.click()
    expect(status).to_have_text("近期对话没读出来")
    expect(mock_page.locator(RECENT_LINES)).to_have_count(2)
    broken["on"] = False
    # an answer that holds no list does not say "nothing has been said yet" either
    garbled: dict = {"content": None}
    mock_page.route("**/api/memory/recent_file?**", lambda route: route.fallback() if garbled["content"] is None else route.fulfill(
        json={"content": garbled["content"], "fingerprint": "fp:other", "identity_token": "token:other"}
    ))
    for content in ("{}", '[{"type": "ai"', "null"):
        # a reading that goes well takes the last complaint away, so that the next one is about this answer
        garbled["content"] = None
        refresh.click()
        expect(status).to_be_hidden()
        garbled["content"] = content
        refresh.click()
        expect(status).to_be_visible()
        expect(status).to_have_text("近期对话没读出来")
        expect(mock_page.locator(RECENT_LINES)).to_have_count(2)
    garbled["content"] = None
    # what is still shown can still be edited and saved against the file it came from
    _edit_memo(mock_page).fill("读不出来以后改的")
    with mock_page.expect_request("**/api/memory/recent_file/save") as saved:
        mock_page.locator("#save-memory-btn").click()
    assert saved.value.post_data_json["fingerprint"] == "fp:recent_测试猫娘.json"


@pytest.mark.frontend
def test_recent_save_conflict_stays_on_the_bar_until_it_is_settled(mock_page: Page, running_server: str, seed_memory_file: Path):
    _open_recent_talk(mock_page, running_server, seed_memory_file)
    mock_page.route(
        "**/api/memory/recent_file/save",
        lambda route: route.fulfill(status=409, json={"success": False, "code": "RECENT_FILE_CONFLICT", "error": "x"}),
    )
    _line_action(mock_page, mock_page.locator(RECENT_LINES).first, "delete-btn").click()
    mock_page.locator("#save-memory-btn").click()
    status = mock_page.locator("#save-status")
    expect(status).to_have_attribute("role", "alert")
    expect(status).to_contain_text("近期记忆已在其他任务中更新")
    mock_page.wait_for_timeout(300)
    expect(status).to_be_visible()
    _unsaved(mock_page, 1)
    # the reason stands above the bar in the same place, it does not cover the chat or the buttons
    boxes = mock_page.evaluate("""() => ['#memory-chat-edit', '#save-status', '#memory-save-bar'].map(selector => {
        const rect = document.querySelector(selector).getBoundingClientRect(); return [rect.top, rect.bottom]; })""")
    assert boxes[0][1] <= boxes[1][0] and boxes[1][1] <= boxes[2][0]


@pytest.mark.frontend
@pytest.mark.parametrize("start", ["narrow", "dark"])
def test_recent_memo_stays_open_when_entering_orbit(
    mock_page: Page, running_server: str, seed_memory_file: Path, start: str,
):
    wide = {"width": 1280, "height": 720}
    mock_page.set_viewport_size({"width": 1000, "height": 720} if start == "narrow" else wide)
    if start == "dark":
        _use_classic_layout(mock_page)
    _open_recent_talk(mock_page, running_server, seed_memory_file)
    switch = mock_page.locator('.recent-orbit-switch [aria-controls="memory-recent-note"]')
    expect(switch).to_be_hidden()
    box = _edit_memo(mock_page)
    box.fill("还没写完的备忘录")

    if start == "narrow":
        mock_page.set_viewport_size(wide)
    else:
        mock_page.evaluate("document.documentElement.removeAttribute('data-theme')")
    expect(switch).to_be_visible()
    expect(box).to_be_visible()
    expect(box).to_be_focused()
    expect(box).to_have_value("还没写完的备忘录")
    expect(mock_page.locator('[data-recent-focus="memo:done"]')).to_be_visible()
    expect(mock_page.locator('[data-recent-focus="memo:cancel"]')).to_be_visible()


@pytest.mark.frontend
@pytest.mark.parametrize("action", ["done", "cancel"])
def test_recent_finished_memo_in_classic_layout_does_not_hide_chat(
    mock_page: Page, running_server: str, seed_memory_file: Path, action: str,
):
    mock_page.set_viewport_size({"width": 1000, "height": 720})
    _open_recent_talk(mock_page, running_server, seed_memory_file)
    _edit_memo(mock_page).fill("刚写的备忘录")
    mock_page.locator(f'[data-recent-focus="memo:{action}"]').click()

    mock_page.set_viewport_size({"width": 1280, "height": 720})
    expect(mock_page.locator(".recent-orbit-switch")).to_be_visible()
    expect(mock_page.locator("#memory-chat-edit")).to_be_visible()
    _unsaved(mock_page, 1 if action == "done" else 0)


@pytest.mark.frontend
def test_recent_hidden_panel_keeps_orbit_memo_on_character_change(
    mock_page: Page, running_server: str, seed_memory_file: Path,
):
    mock_page.set_viewport_size({"width": 1280, "height": 720})
    _open_recent_talk(
        mock_page, running_server, seed_memory_file,
        recent_files=["recent_测试猫娘.json", "recent_另一位.json"], current_catgirl="测试猫娘",
    )
    _edit_memo(mock_page)
    mock_page.locator("#memory-tab-imprint").click()
    expect(mock_page.locator("#memory-panel-recent")).to_be_hidden()
    _open_role_list(mock_page)
    mock_page.locator("#memory-file-list .cat-btn", has_text="另一位").click()
    expect(mock_page.locator("#memory-compact-current-role-name")).to_have_text("另一位")
    mock_page.locator("#memory-tab-recent").click()
    expect(mock_page.locator(".recent-orbit-switch")).to_be_visible()
    expect(mock_page.locator(RECENT_NOTE)).to_be_visible()
    expect(mock_page.locator(f"{RECENT_NOTE} .memo-textarea")).to_have_count(0)


@pytest.mark.frontend
def test_recent_line_edit_survives_return_to_orbit_after_memo(
    mock_page: Page, running_server: str, seed_memory_file: Path,
):
    mock_page.set_viewport_size({"width": 1280, "height": 720})
    _open_recent_talk(mock_page, running_server, seed_memory_file)
    _edit_memo(mock_page).press("Escape")
    expect(mock_page.locator(RECENT_NOTE)).to_be_visible()
    mock_page.evaluate("document.documentElement.setAttribute('data-theme', 'dark')")
    mock_page.locator(RECENT_LINES).nth(2).locator(".chat-bubble").dblclick()
    box = mock_page.locator(".chat-bubble-inline-input")
    box.fill("还没写完的对话")

    mock_page.evaluate("document.documentElement.removeAttribute('data-theme')")
    expect(mock_page.locator(".recent-orbit-switch")).to_be_visible()
    expect(box).to_be_visible()
    expect(box).to_be_focused()
    expect(box).to_have_value("还没写完的对话")
    box.press("Escape")
    _unsaved(mock_page, 0)


@pytest.mark.frontend
@pytest.mark.parametrize("key", ["Control+Enter", "Escape"])
def test_recent_open_memo_resumes_after_line_edit_on_entering_orbit(
    mock_page: Page, running_server: str, seed_memory_file: Path, key: str,
):
    mock_page.set_viewport_size({"width": 1280, "height": 720})
    _use_classic_layout(mock_page)
    _open_recent_talk(mock_page, running_server, seed_memory_file)
    memo = _edit_memo(mock_page)
    memo.fill("备忘录草稿")
    mock_page.locator(RECENT_LINES).nth(2).locator(".chat-bubble").dblclick()
    line = mock_page.locator(".chat-bubble-inline-input")
    line.fill("插空修改的一句")
    memo_tab = mock_page.locator('.recent-orbit-switch [aria-controls="memory-recent-note"]')
    expect(memo_tab).to_be_hidden()
    expect(memo_tab).to_have_attribute("aria-pressed", "false")
    line.press(key)
    expect(line).to_have_count(0)
    expect(memo_tab).to_have_attribute("aria-pressed", "true")
    memo.focus()
    mock_page.evaluate("document.documentElement.removeAttribute('data-theme')")
    expect(mock_page.locator(".recent-orbit-switch")).to_be_visible()
    expect(memo).to_be_visible()
    expect(memo).to_be_focused()
    expect(memo).to_have_value("备忘录草稿")
    _unsaved(mock_page, 1 if key == "Escape" else 2)


@pytest.mark.frontend
@pytest.mark.parametrize("key", ["Control+Enter", "Escape"])
@pytest.mark.parametrize("start", ["dark", "narrow"])
def test_recent_orbit_keeps_line_focus_when_a_memo_is_also_open(
    mock_page: Page, running_server: str, seed_memory_file: Path, key: str, start: str,
):
    wide = {"width": 1280, "height": 720}
    mock_page.set_viewport_size(wide if start == "dark" else {"width": 1000, "height": 720})
    if start == "dark":
        _use_classic_layout(mock_page)
    _open_recent_talk(mock_page, running_server, seed_memory_file)
    memo = _edit_memo(mock_page)
    memo.fill("备忘录草稿")
    bubble = mock_page.locator(RECENT_LINES).nth(2).locator(".chat-bubble")
    original = bubble.inner_text()
    if start == "narrow":
        bubble.press("Enter")
    else:
        bubble.dblclick()
    line = mock_page.locator(".chat-bubble-inline-input")
    line.fill("修改后的一句")

    if start == "narrow":
        mock_page.set_viewport_size(wide)
    else:
        mock_page.evaluate("document.documentElement.removeAttribute('data-theme')")
    expect(mock_page.locator(".recent-orbit-switch")).to_be_visible()
    expect(line).to_be_focused()
    mock_page.keyboard.press(key)
    expect(bubble).to_be_focused()
    expect(bubble).to_be_visible()
    expect(bubble).to_have_text(original if key == "Escape" else "修改后的一句")
    _unsaved(mock_page, 1 if key == "Escape" else 2)
    _recent_view(mock_page, memo=True)
    expect(memo).to_be_visible()
    expect(memo).to_have_value("备忘录草稿")


@pytest.mark.frontend
def test_recent_memo_folds_into_one_row_in_a_narrow_window(mock_page: Page, running_server: str, seed_memory_file: Path):
    mock_page.set_viewport_size({"width": 720, "height": 440})
    _open_recent_talk(mock_page, running_server, seed_memory_file)
    note = mock_page.locator(RECENT_NOTE)
    strip, sheet = note.locator(".recent-note-strip"), note.locator(".recent-note-sheet")
    expect(strip).to_contain_text("主要的一段。")
    expect(sheet).to_be_hidden()
    strip.click()
    expect(strip).to_have_attribute("aria-expanded", "true")
    expect(sheet).to_be_visible()
    # it drops over the chat and stays inside the window; the chat does not move
    box = sheet.bounding_box()
    assert box["y"] >= strip.bounding_box()["y"] + 48 and box["y"] + box["height"] <= 440
    mock_page.keyboard.press("Escape")
    expect(sheet).to_be_hidden()
    expect(strip).to_be_focused()
    strip.click()
    mock_page.locator("#memory-chat-edit").click(position={"x": 660, "y": 120})
    expect(sheet).to_be_hidden()

    # while it is being written in, a click outside does not take it away; Escape first leaves the box, then the sheet
    _edit_memo(mock_page).fill("窄窗口里写的")
    mock_page.locator("#memory-chat-edit").click(position={"x": 660, "y": 120})
    expect(sheet).to_be_visible()
    note.locator("textarea").press("Escape")
    expect(note.locator("textarea")).to_have_count(0)
    expect(sheet).to_be_visible()
    mock_page.keyboard.press("Escape")
    expect(sheet).to_be_hidden()
    # every button of the tab is reachable in the lowest window, the bar included
    _line_action(mock_page, mock_page.locator(RECENT_LINES).last, "delete-btn").click()
    for selector in ("#memory-recent-refresh", "#clear-memory-btn", "#discard-memory-btn", "#save-memory-btn"):
        expect(mock_page.locator(selector)).to_be_in_viewport(ratio=1)


# ── The history tab: days to read, words to look for ──

HISTORY = "#memory-panel-history"
HISTORY_DAYS = f"{HISTORY} .history-day"
HISTORY_ROWS = "#memory-history-items .history-row"
HISTORY_CHAPTERS = "#memory-history-items .history-chapter"
HISTORY_HITS = f"{HISTORY} .history-hit"
HISTORY_CONTEXT = "#memory-history-context-items"


def _history_row(row_id: int, role: str, time_: str, text: str) -> dict:
    return {"id": row_id, "session": f"s{row_id}", "role": role, "text": text, "time": time_}


def _history_days(*days: tuple[str, int], start: int = 1) -> list[dict]:
    """Rows for (day, how many lines), oldest day first, ids in the order they were written."""
    rows: list[dict] = []
    for day, count in days:
        for i in range(count):
            row_id = start + len(rows)
            role = "user" if i % 2 == 0 else "assistant"
            rows.append(_history_row(row_id, role, f"{day} {8 + i // 60:02d}:{i % 60:02d}:30.000001", f"{day} 的第 {i + 1} 句"))
    return rows


def _serve_history(page: Page, archives: dict[str, list[dict]], characters: list[str] | None = None) -> dict:
    """Answer the two history endpoints like services/chat_history/store.py does.

    One order (the id), an exclusive cursor, a day filter on the written date, an anchor with its neighbours.
    ``state["hold"]`` is asked for every request: the ones it says yes to are kept in ``state["held"]``.
    """
    state: dict = {"requests": [], "hold": lambda query: False, "held": [], "fail": lambda query: False}

    def answer(route, query: dict[str, str]) -> None:
        rows = archives.get(query["character"])
        if rows is None:
            route.fulfill(json={"messages": [], "nextCursor": None, "scanned": 0, "available": False})
            return
        wanted = query.get("q", "").casefold()

        def mark(row: dict) -> dict:
            if not wanted:
                return dict(row)
            at = row["text"].casefold().find(wanted)
            return dict(row, matches=[[at, at + len(wanted)]] if at >= 0 else [])

        if "anchor" in query:
            at = next(i for i, row in enumerate(rows) if row["id"] == int(query["anchor"]))
            near = [mark(row) for row in rows[max(0, at - 10):at + 11]]
            route.fulfill(json={"messages": near, "nextCursor": None, "scanned": len(near), "available": True})
            return
        newest_first = query.get("order", "desc") == "desc"
        cursor, limit = int(query.get("cursor", "0")), int(query.get("limit", "30"))
        assert 1 <= limit <= 100
        pool = [
            row for row in (rows[::-1] if newest_first else rows)
            if (not cursor or (row["id"] < cursor if newest_first else row["id"] > cursor))
            and (not query.get("day") or row["time"].startswith(query["day"]))
            and query.get("role", "all") in ("all", row["role"])
            and wanted in row["text"].casefold()
        ]
        shown = pool[:limit]
        route.fulfill(json={
            "messages": [mark(row) for row in shown],
            "nextCursor": shown[-1]["id"] if len(pool) > limit else None,
            "scanned": len(pool),
            "available": True,
        })

    def handle(route):
        query = {key: value[0] for key, value in parse_qs(urlparse(route.request.url).query).items()}
        state["requests"].append(query)
        if state["hold"](query):
            state["held"].append((route, query))
        elif state["fail"](query):
            route.fulfill(status=503, json={"detail": "history_unavailable"})
        else:
            answer(route, query)

    state["answer"] = answer
    page.route("**/api/chat-history/messages*", handle)
    page.route("**/api/chat-history/characters*", lambda route: route.fulfill(
        json={"characters": sorted({"测试猫娘", *(characters or []), *archives})}
    ))
    return state


def _open_history(page: Page, running_server: str) -> None:
    page.clock.set_fixed_time("2026-12-11T12:00:00")
    page.goto(f"{running_server}/memory_browser?tab=history")
    expect(page.locator(f"{HISTORY} .history-shell")).to_have_attribute("data-history-state", "ready", timeout=10000)


def _toc(page: Page) -> list[str]:
    """The directory of days as it reads: the month headings, and each day with its number of lines."""
    return page.locator("#memory-history-toc > *").evaluate_all(
        "nodes => nodes.map(node => node.matches('.history-day')"
        " ? `${node.dataset.day} ${node.querySelector('.history-day-count').textContent}`.trim() : node.textContent)"
    )


def _current_day(page: Page):
    return page.locator(f"{HISTORY_DAYS}[aria-current='true']")


def _search_history(page: Page, text: str) -> None:
    page.locator("#memory-history-search-input").fill(text)
    page.keyboard.press("Enter")


def _pick_history_option(page: Page, control: str, label: str) -> None:
    """Open the small menu and choose in one of its lists."""
    trigger = page.locator("#memory-history-more-btn")
    # asked of the button: the menu itself is still visible for a moment while it fades out
    if trigger.get_attribute("aria-expanded") != "true":
        trigger.click()
    # the list opened last is still fading out for a moment
    expect(page.locator(".nk-select__menu")).to_have_count(0)
    page.locator(f"#memory-history-{control}-select").click()
    page.locator(".nk-select__option", has_text=re.compile(f"^{re.escape(label)}$")).click()


@pytest.mark.frontend
@pytest.mark.parametrize("layout", ["orbit", "classic", "partly-visible"])
def test_history_keeps_manual_scroll_on_recent_sync(
    mock_page: Page, running_server: str, seed_memory_file: Path, layout: str,
):
    mock_page.set_viewport_size({"width": 1280, "height": 720})
    if layout != "orbit":
        _use_classic_layout(mock_page)
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    rows = _history_days(*[(f"2026-11-{day:02d}", 3) for day in range(1, 29)])
    _serve_history(mock_page, {"测试猫娘": rows})
    _open_history(mock_page, running_server)
    toc = mock_page.locator("#memory-history-toc")
    current = _current_day(mock_page)
    expect(current).to_have_attribute("data-day", "2026-11-28")
    expect(mock_page.locator("#memory-recent-shell")).to_have_attribute("data-recent-state", "ready")
    if layout == "partly-visible":
        # Leave only the bottom quarter of the selected row at the edge.
        visible = toc.evaluate("""el => {
            const item = el.querySelector('[aria-current="true"]');
            const top = el.getBoundingClientRect().top;
            const row = item.getBoundingClientRect();
            el.scrollTop += row.top - top + row.height * 0.75;
            return (item.getBoundingClientRect().bottom - top) / row.height;
        }""")
        assert 0 < visible < 0.5
    else:
        toc.evaluate("el => el.scrollTo(el.scrollWidth, el.scrollHeight)")
        expect(current).not_to_be_in_viewport()
    position = "el => [el.scrollLeft, el.scrollTop]"
    before = toc.evaluate(position)
    assert max(before) > 0
    with mock_page.expect_response("**/api/memory/recent_file?**"):
        mock_page.evaluate("""() => {
            const channel = new BroadcastChannel('neko_page_channel');
            channel.postMessage({action: 'recent_memory_changed', catgirl_name: '测试猫娘'});
            channel.close();
        }""")
    expect(current).to_have_attribute("data-day", "2026-11-28")
    assert toc.evaluate(position) == pytest.approx(before, abs=1)


@pytest.mark.frontend
@pytest.mark.parametrize("width,height", [(1280, 720), (1440, 900)])
def test_history_orbit_latest_link_reachable_after_calendar_jump(
    mock_page: Page, running_server: str, seed_memory_file: Path, width: int, height: int,
):
    mock_page.set_viewport_size({"width": width, "height": height})
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    # December 5 is outside the initial three pages, so the calendar opens a new feed.
    rows = _history_days(*[(f"2026-12-{day:02d}", 80) for day in range(1, 11)])
    _serve_history(mock_page, {"测试猫娘": rows})
    _open_history(mock_page, running_server)
    mock_page.locator("#memory-history-jump-btn").click()
    mock_page.locator("#memory-history-calendar [data-date='2026-12-05']").click()
    expect(_current_day(mock_page)).to_have_attribute("data-day", "2026-12-05")
    latest = mock_page.locator("#memory-history-toc .history-latest")
    expect(latest).to_be_in_viewport(ratio=0.95)
    _assert_centers_reachable(latest)
    latest.click()
    expect(_current_day(mock_page)).to_have_attribute("data-day", "2026-12-10")


@pytest.mark.frontend
def test_history_ignores_old_date_while_changing_speaker(
    mock_page: Page, running_server: str, seed_memory_file: Path,
):
    mock_page.set_viewport_size({"width": 1280, "height": 720})
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    rows = _history_days(*[(f"2026-12-{day:02d}", 10) for day in range(1, 11)])
    server = _serve_history(mock_page, {"测试猫娘": rows})
    _open_history(mock_page, running_server)
    expect(_current_day(mock_page)).to_have_attribute("data-day", "2026-12-10")
    mock_page.evaluate("""() => {
        window.addEventListener('neko:memory-orbit-day', event => { window.lastOrbitDay = event.detail; });
    }""")
    server["hold"] = lambda query: query.get("role") == "user"
    _pick_history_option(mock_page, "role", "你")
    _wait_until(mock_page, lambda: server["held"])
    trigger = mock_page.locator("#memory-history-more-btn")
    if trigger.get_attribute("aria-expanded") == "true":
        trigger.click()
    mock_page.locator(f"{HISTORY_DAYS}[data-day='2026-12-08']").click()
    server["hold"] = lambda query: False
    for route, query in server["held"]:
        server["answer"](route, query)
    expect(mock_page.locator(HISTORY_ROWS)).to_have_count(50)
    expect(mock_page.locator(f"{HISTORY_CHAPTERS} .history-head").first).to_be_in_viewport()
    expect(_current_day(mock_page)).to_have_attribute("data-day", "2026-12-10")
    assert sorted(mock_page.evaluate("window.lastOrbitDay.ids")) == [91, 93, 95, 97, 99]


@pytest.mark.frontend
@pytest.mark.parametrize("control,label,first,second", [
    ("role", "你", "2026-12-09", "2026-11-12"),
    ("order", "最早在前", "2026-11-01", "2026-11-02"),
])
def test_history_replacing_pending_feed_tracks_first_scroll(
    mock_page: Page, running_server: str, seed_memory_file: Path,
    control: str, label: str, first: str, second: str,
):
    mock_page.set_viewport_size({"width": 1280, "height": 720})
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    rows = _history_days(*[(f"2026-11-{day:02d}", 30) for day in range(1, 13)], ("2026-12-09", 10))
    server = _serve_history(mock_page, {"测试猫娘": rows})
    _open_history(mock_page, running_server)
    expect(mock_page.locator(HISTORY_CHAPTERS)).to_have_count(10)
    server["hold"] = lambda query: "cursor" in query
    mock_page.locator(f"{HISTORY_DAYS}[data-day='2026-11-03']").click()
    _wait_until(mock_page, lambda: server["held"])
    server["hold"] = lambda query: False
    _pick_history_option(mock_page, control, label)
    expect(_current_day(mock_page)).to_have_attribute("data-day", first)
    chapters = mock_page.locator(HISTORY_CHAPTERS)
    expect(chapters.first).to_have_attribute("data-day", first)
    expect(chapters.first.locator(".history-row")).to_have_count(5 if control == "role" else 30)
    expect(chapters.nth(1)).to_have_attribute("data-day", second)

    # Scroll without a wheel or key event that would release the previous feed's lock.
    mock_page.evaluate("""() => {
        window.addEventListener('neko:memory-orbit-day', event => { window.lastOrbitDay = event.detail; });
    }""")
    chapters.nth(1).evaluate("chapter => chapter.scrollIntoView({block: 'start', behavior: 'instant'})")
    expect(_current_day(mock_page)).to_have_attribute("data-day", second)
    assert mock_page.evaluate("window.lastOrbitDay.day") == second


@pytest.mark.frontend
def test_history_orbit_uses_undated_records_until_leaving_history(
    mock_page: Page, running_server: str, seed_memory_file: Path,
):
    mock_page.set_viewport_size({"width": 1280, "height": 720})
    mock_page.emulate_media(reduced_motion="reduce")
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    rows = [_history_row(1, "user", "", "没有日期的记录"), *_history_days(("2026-12-10", 3), start=2)]
    _serve_history(mock_page, {"测试猫娘": rows})
    mock_page.add_init_script("""window.addEventListener('neko:memory-orbit-day', event => {
        window.lastOrbitDay = event.detail;
    });""")
    _open_history(mock_page, running_server)
    expect(_current_day(mock_page)).to_have_attribute("data-day", "2026-12-10")
    mock_page.locator(f'{HISTORY_DAYS}[data-day=""]').click()
    expect(_current_day(mock_page)).to_have_attribute("data-day", "")
    undated = {"inHistory": True, "day": "", "ids": [1]}
    assert mock_page.evaluate("window.lastOrbitDay") == undated

    wave = mock_page.locator(".memory-wave")
    expect(wave).to_be_visible()
    next_wave = "el => new Promise(resolve => requestAnimationFrame(() => resolve(el.toDataURL())))"
    snapshot = wave.evaluate_handle(next_wave)
    mock_page.locator("#memory-tab-recent").click()
    assert mock_page.evaluate("window.lastOrbitDay") == {"inHistory": False, "day": "", "ids": []}
    recent = wave.evaluate_handle(next_wave)
    assert recent.evaluate("(image, other) => image !== other", snapshot)
    mock_page.locator("#memory-tab-history").click()
    expect(_current_day(mock_page)).to_have_attribute("data-day", "")
    assert mock_page.evaluate("window.lastOrbitDay") == undated
    assert snapshot.evaluate("(image, other) => image === other", wave.evaluate_handle(next_wave))

    mock_page.locator("#memory-history-jump-btn").click()
    mock_page.locator("#memory-history-calendar [data-date='2026-12-03']").click()
    expect(mock_page.locator("#memory-history-note")).to_contain_text("这一天没有聊过")
    expect(_current_day(mock_page)).to_have_count(0)
    assert recent.evaluate("(image, other) => image === other", wave.evaluate_handle(next_wave))


@pytest.mark.frontend
def test_history_pending_day_after_empty_jump_never_selects_the_first_day(
    mock_page: Page, running_server: str, seed_memory_file: Path,
):
    mock_page.set_viewport_size({"width": 1280, "height": 720})
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    rows = _history_days(*[(f"2026-11-{day:02d}", 30) for day in range(1, 13)], ("2026-12-09", 10))
    server = _serve_history(mock_page, {"测试猫娘": rows})
    _open_history(mock_page, running_server)
    expect(mock_page.locator(HISTORY_CHAPTERS)).to_have_count(10)
    mock_page.locator("#memory-history-jump-btn").click()
    mock_page.locator("#memory-history-calendar [data-date='2026-12-03']").click()
    expect(mock_page.locator("#memory-history-note")).to_contain_text("这一天没有聊过")
    expect(_current_day(mock_page)).to_have_count(0)

    server["hold"] = lambda query: "cursor" in query
    mock_page.evaluate("""() => {
        window.orbitDays = [];
        window.addEventListener('neko:memory-orbit-day', event => window.orbitDays.push(event.detail));
    }""")
    pending = "2026-11-03"
    mock_page.locator(f"{HISTORY_DAYS}[data-day='{pending}']").click()
    _wait_until(mock_page, lambda: server["held"])
    expect(_current_day(mock_page)).to_have_attribute("data-day", pending)
    events = mock_page.evaluate("window.orbitDays")
    assert events and all(event["day"] == pending and not event["ids"] for event in events)

    server["hold"] = lambda query: False
    for route, query in server["held"]:
        server["answer"](route, query)
    expect(mock_page.locator(f"{HISTORY_CHAPTERS}[data-day='{pending}'] .history-head")).to_be_in_viewport()
    expect(_current_day(mock_page)).to_have_attribute("data-day", pending)
    assert sorted(mock_page.evaluate("window.orbitDays.at(-1).ids")) == list(range(61, 91))


@pytest.mark.frontend
@pytest.mark.parametrize("retry", ["date", "more"])
def test_history_failed_pending_day_restores_visible_day_and_scroll_tracking(
    mock_page: Page, running_server: str, seed_memory_file: Path, retry: str,
):
    mock_page.set_viewport_size({"width": 1280, "height": 720})
    mock_page.emulate_media(reduced_motion="reduce")
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    rows = _history_days(*[(f"2026-11-{day:02d}", 30) for day in range(1, 13)], ("2026-12-09", 10))
    server = _serve_history(mock_page, {"测试猫娘": rows})
    _open_history(mock_page, running_server)
    expect(mock_page.locator(HISTORY_CHAPTERS)).to_have_count(10)
    mock_page.evaluate("""() => {
        window.addEventListener('neko:memory-orbit-day', event => { window.lastOrbitDay = event.detail; });
    }""")
    mock_page.locator(f"{HISTORY_DAYS}[data-day='2026-11-12']").click()
    visible = mock_page.locator(f"{HISTORY_CHAPTERS}[data-day='2026-11-12'] .history-head")
    expect(visible).to_be_in_viewport()
    before = mock_page.evaluate("window.lastOrbitDay")
    assert before["day"] == "2026-11-12" and before["ids"]

    server["fail"] = lambda query: "cursor" in query
    pending = mock_page.locator(f"{HISTORY_DAYS}[data-day='2026-11-03']")
    pending.click()
    expect(mock_page.locator(".history-status-error")).to_have_count(1)
    expect(visible).to_be_in_viewport()
    expect(_current_day(mock_page)).to_have_attribute("data-day", "2026-11-12")
    assert mock_page.evaluate("window.lastOrbitDay") == before

    # Like dragging the scrollbar, without a wheel or key event to unlock tracking.
    mock_page.locator(f"{HISTORY_CHAPTERS}[data-day='2026-11-11']").evaluate(
        "chapter => chapter.scrollIntoView({block: 'start', behavior: 'instant'})"
    )
    expect(_current_day(mock_page)).to_have_attribute("data-day", "2026-11-11")
    assert mock_page.evaluate("window.lastOrbitDay.day") == "2026-11-11"

    server["fail"] = lambda query: False
    if retry == "date":
        pending.click()
        expected = "2026-11-03"
    else:
        mock_page.locator("#memory-history-toc .history-older").click()
        expected = "2026-11-11"
    expect(mock_page.locator(HISTORY_CHAPTERS)).to_have_count(13)
    expect(mock_page.locator(f"{HISTORY_CHAPTERS}[data-day='{expected}'] .history-head")).to_be_in_viewport()
    expect(_current_day(mock_page)).to_have_attribute("data-day", expected)


@pytest.mark.frontend
def test_history_date_strip_keeps_its_place_when_loading_older_days(
    mock_page: Page, running_server: str, seed_memory_file: Path,
):
    mock_page.set_viewport_size({"width": 1280, "height": 720})
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    # Leave a fourth page for the older-days button after the initial three pages.
    rows = _history_days(*[(f"2026-11-{day:02d}", 14) for day in range(1, 29)])
    _serve_history(mock_page, {"测试猫娘": rows})
    _open_history(mock_page, running_server)

    toc = mock_page.locator("#memory-history-toc")
    expect(_current_day(mock_page)).to_have_attribute("data-day", "2026-11-28")
    expect(toc.locator('.history-older[aria-busy="false"]')).to_be_visible()
    toc.evaluate("el => el.scrollLeft = el.scrollWidth")
    # The strip snaps to date slots, so track the day next to the button rather than exact pixels.
    oldest = toc.locator(".history-day").last.get_attribute("data-day")
    anchor = toc.locator(f'.history-day[data-day="{oldest}"]')
    expect(anchor).to_be_in_viewport(ratio=0.9)
    expect(_current_day(mock_page)).not_to_be_in_viewport()
    toc.locator(".history-older").click()
    expect(mock_page.locator(HISTORY_DAYS)).to_have_count(28)
    expect(_current_day(mock_page)).to_have_attribute("data-day", "2026-11-28")
    expect(anchor).to_be_in_viewport(ratio=0.9)
    expect(_current_day(mock_page)).not_to_be_in_viewport()

    # Explicitly picking the same date in the calendar should bring it back into view.
    mock_page.locator("#memory-history-jump-btn").click()
    mock_page.locator('#memory-history-calendar [data-date="2026-11-28"]').click()
    expect(_current_day(mock_page)).to_have_attribute("data-day", "2026-11-28")
    expect(_current_day(mock_page)).to_be_in_viewport(ratio=0.9)


@pytest.mark.frontend
@pytest.mark.parametrize("dark", [False, True])
def test_history_selected_day_stays_visible_when_synced_days_precede_it(
    mock_page: Page, running_server: str, seed_memory_file: Path, dark: bool,
):
    mock_page.set_viewport_size({"width": 1280, "height": 720})
    if dark:
        _use_classic_layout(mock_page)
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    # The first page ends on Nov 9. The second inserts later dates ahead of Nov 10.
    rows = _history_days(*[(f"2026-11-{day:02d}", 1) for day in range(15, 29)],
                         ("2026-11-09", 1), ("2026-11-10", 99))
    _serve_history(mock_page, {"测试猫娘": rows})
    _open_history(mock_page, running_server)
    expect(mock_page.locator(HISTORY_DAYS)).to_have_count(16)
    expect(_current_day(mock_page)).to_have_attribute("data-day", "2026-11-10")
    expect(_current_day(mock_page)).to_be_in_viewport(ratio=0.9)


@pytest.mark.frontend
@pytest.mark.parametrize("start", ["away", "dark", "narrow"])
def test_history_reveals_selected_day_on_return_to_orbit(
    mock_page: Page, running_server: str, seed_memory_file: Path, start: str,
):
    mock_page.set_viewport_size({"width": 1000 if start == "narrow" else 1280, "height": 720})
    if start != "narrow":
        _use_classic_layout(mock_page)
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    rows = _history_days(*[(f"2026-11-{day:02d}", 3) for day in range(1, 29)])
    _serve_history(mock_page, {"测试猫娘": rows})
    _open_history(mock_page, running_server)
    mock_page.locator(f'{HISTORY_DAYS}[data-day="2026-11-07"]').click()
    expect(_current_day(mock_page)).to_have_attribute("data-day", "2026-11-07")
    if start == "away":
        mock_page.locator("#memory-tab-recent").click()
    if start == "narrow":
        mock_page.set_viewport_size({"width": 1280, "height": 720})
    else:
        mock_page.evaluate("document.documentElement.removeAttribute('data-theme')")
    if start == "away":
        mock_page.locator("#memory-tab-history").click()
    expect(mock_page.locator(".history-by-day .orbit-step").first).to_be_visible()
    expect(_current_day(mock_page)).to_have_attribute("data-day", "2026-11-07")
    expect(_current_day(mock_page)).to_be_in_viewport(ratio=0.9)


@pytest.mark.frontend
def test_history_reads_whole_days_and_the_directory_follows(mock_page: Page, running_server: str, seed_memory_file: Path):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    rows = _history_days(("2026-09-01", 10), ("2026-10-02", 90), ("2026-11-20", 230), ("2026-12-08", 40), ("2026-12-09", 12))
    server = _serve_history(mock_page, {"测试猫娘": rows})
    # hold the fourth page: the day at the bottom of the directory is then known, but not complete
    server["hold"] = lambda query: query.get("cursor") == "83"
    _open_history(mock_page, running_server)

    # Days from late to early, each with its own number of lines. A day longer than one answer is read to its end
    # before it is drawn or counted; the one that is still being read carries no number.
    expect(_current_day(mock_page)).to_have_attribute("data-day", "2026-12-09")
    expect(mock_page.locator(HISTORY_DAYS)).to_have_count(4)
    assert _toc(mock_page) == [
        "2026年12月", "2026-12-09 12", "2026-12-08 40", "2026年11月", "2026-11-20 230", "2026年10月", "2026-10-02", "继续往前翻",
    ]
    chapters = mock_page.locator(HISTORY_CHAPTERS)
    expect(chapters).to_have_count(3)
    assert chapters.evaluate_all("nodes => nodes.map(node => [node.dataset.day, node.querySelectorAll('.history-row').length])") == [
        ["2026-12-09", 12], ["2026-12-08", 40], ["2026-11-20", 230],
    ]
    feed = [query for query in server["requests"] if "day" not in query]
    assert {query["limit"] for query in feed} == {"100"} and {query["order"] for query in feed} == {"desc"}
    assert [query.get("cursor") for query in feed] == [None, "283", "183"]
    # Within a day from early to late; a name once per run of lines; the clock on the right, the full time on hover.
    first = chapters.first
    expect(first.locator(".history-head")).to_have_text("12月9日 周三")
    assert first.locator(".history-time").evaluate_all("nodes => nodes.slice(0, 3).map(node => node.textContent)") == ["08:00", "08:01", "08:02"]
    expect(first.locator(".history-time").first).to_have_attribute("title", "2026-12-09 08:00:30")

    # The mark in the directory follows the scroll; a click in it goes there.
    mock_page.locator("#memory-history-items").hover()
    for _ in range(40):
        if _current_day(mock_page).get_attribute("data-day") == "2026-12-08":
            break
        mock_page.mouse.wheel(0, 120)
        mock_page.wait_for_timeout(30)
    expect(_current_day(mock_page)).to_have_attribute("data-day", "2026-12-08")
    mock_page.locator(f"{HISTORY_DAYS}[data-day='2026-11-20']").click()
    expect(_current_day(mock_page)).to_have_attribute("data-day", "2026-11-20")
    expect(chapters.nth(2).locator(".history-head")).to_be_in_viewport()

    # Reaching the end fetches the next batch by itself; the day that was incomplete gets its number.
    mock_page.evaluate("() => { const box = document.getElementById('memory-history-items'); box.scrollTop = box.scrollHeight; }")
    mock_page.wait_for_function("() => document.querySelector('.history-older')?.getAttribute('aria-busy') === 'true'")
    server["hold"] = lambda query: False
    for route, query in server["held"]:
        server["answer"](route, query)
    expect(chapters).to_have_count(5)
    assert _toc(mock_page) == [
        "2026年12月", "2026-12-09 12", "2026-12-08 40", "2026年11月", "2026-11-20 230",
        "2026年10月", "2026-10-02 90", "2026年9月", "2026-09-01 10",
    ]
    expect(mock_page.locator(f"{HISTORY} .history-scroll > .history-status").first).to_have_text("都在这里了")


@pytest.mark.frontend
def test_history_asks_for_each_day_when_the_archive_is_interleaved(mock_page: Page, running_server: str, seed_memory_file: Path):
    """Conversations synced from another device are stored later than they happened: the stored order jumps back and forth."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    rows = [
        *_history_days(("2026-12-05", 3), ("2026-12-08", 4)),
        # synced on the 9th, between two local lines of that day
        *_history_days(("2026-12-09", 1), ("2026-12-05", 5), ("2026-12-08", 2), ("2026-12-09", 1), start=8),
        _history_row(99, "user", "", "一句没有时间的话"),
        # the very last one that came in is an old one again
        *_history_days(("2026-12-05", 1), start=100),
    ]
    server = _serve_history(mock_page, {"测试猫娘": rows})
    _open_history(mock_page, running_server)
    expect(mock_page.locator(f"{HISTORY} .history-scroll > .history-status").first).to_have_text("都在这里了")
    assert _toc(mock_page) == ["2026年12月", "2026-12-09 2", "2026-12-08 6", "2026-12-05 9", " 1".strip()]
    assert {query["day"] for query in server["requests"] if "day" in query} == {"2026-12-05", "2026-12-08", "2026-12-09"}
    assert mock_page.locator(HISTORY_CHAPTERS).evaluate_all("nodes => nodes.map(node => node.querySelector('h2').textContent)") == [
        "12月9日 周三", "12月8日 周二", "12月5日 周六", "没有写日子的话",
    ]
    clocks = mock_page.locator(f"{HISTORY_CHAPTERS}[data-day='2026-12-05'] .history-time").all_text_contents()
    assert clocks == sorted(clocks) and len(clocks) == 9

    # Read from the earliest on, "back to the latest" goes to the latest day, not to the day of the line stored last.
    _pick_history_option(mock_page, "order", "最早在前")
    expect(mock_page.locator(HISTORY_DAYS).first).to_have_attribute("data-day", "2026-12-05")
    mock_page.locator("#memory-history-jump-btn").click()
    with mock_page.expect_request("**/api/chat-history/messages*day=*") as jumped:
        mock_page.locator("#memory-history-calendar").get_by_role("button", name="回到最近").click()
    assert "day=2026-12-09" in jumped.value.url
    expect(_current_day(mock_page)).to_have_attribute("data-day", "2026-12-09")


@pytest.mark.frontend
@pytest.mark.parametrize("order", ["desc", "asc"])
def test_history_reads_on_from_a_picked_day_without_skipping_what_lies_inside_it(
    mock_page: Page, running_server: str, seed_memory_file: Path, order: str,
):
    """A day's first and last line can have another day's lines stored between them: reading on finds those as well."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    prefs = json.dumps({"order": order, "times": True})
    mock_page.add_init_script(f"localStorage.setItem('neko.memoryBrowser.historyPrefs', {json.dumps(prefs)})")
    inside = [
        *_history_days(("2026-12-03", 1), ("2026-12-02", 2), ("2026-12-03", 1)),
        *_history_days(("2026-12-03", 1), ("2026-12-04", 2), ("2026-12-03", 1), start=5),
    ]
    # far enough from both ends that the first pages do not reach it
    rows = [
        *_history_days(("2026-11-01", 300), ("2026-11-02", 300)),
        *[dict(row, id=row["id"] + 600) for row in inside],
        *_history_days(("2026-12-08", 300), ("2026-12-09", 300), start=609),
    ]
    _serve_history(mock_page, {"测试猫娘": rows})
    _open_history(mock_page, running_server)
    assert not any("2026-12-03" in line for line in _toc(mock_page))

    mock_page.locator("#memory-history-jump-btn").click()
    calendar = mock_page.locator("#memory-history-calendar")
    if order == "asc":  # the calendar opens on the month being read
        calendar.get_by_role("button", name="下个月").click()
    expect(calendar.locator(".history-cal-head b")).to_have_text("2026年12月")
    calendar.locator("[data-date='2026-12-03']").click()
    for day, count in (("2026-12-02", 2), ("2026-12-03", 4), ("2026-12-04", 2)):
        expect(mock_page.locator(f"{HISTORY_DAYS}[data-day='{day}'] .history-day-count")).to_have_text(str(count))
        expect(mock_page.locator(f"{HISTORY_CHAPTERS}[data-day='{day}'] .history-row")).to_have_count(count)
    expect(_current_day(mock_page)).to_have_attribute("data-day", "2026-12-03")


@pytest.mark.frontend
@pytest.mark.parametrize("missing", ["2026-12-05", "2026-12-04"])
def test_history_completes_a_day_that_looked_complete(
    mock_page: Page, running_server: str, seed_memory_file: Path, missing: str,
):
    """The interleaving can show only after a day was drawn: its number of lines is then wrong until it is read whole."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    rows = [
        *_history_days(("2026-12-05", 60), ("2026-12-09", 450)),
        # synced later; the newest answer holds the end of it and reads like a day that is over
        *_history_days(("2026-12-04", 120), ("2026-12-05", 5), start=511),
    ]
    server = _serve_history(mock_page, {"测试猫娘": rows})
    server["hold"] = lambda query: query.get("cursor") == "536"
    _open_history(mock_page, running_server)
    assert _toc(mock_page)[:3] == ["2026年12月", "2026-12-05 5", "2026-12-04"]
    # It cannot be read whole yet: what is there stays readable, but is not given out as all of it.
    server["hold"] = lambda query: False
    # (the same when its own answer came, and only the one for the next day did not)
    server["fail"] = lambda query: query.get("day") == missing
    for route, query in server["held"]:
        server["answer"](route, query)
    retry = mock_page.locator(f"{HISTORY} .history-scroll > .history-status").get_by_role("button", name="重试")
    expect(retry).to_be_visible()
    assert _toc(mock_page)[:4] == ["2026年12月", "2026-12-09", "2026-12-05", "2026-12-04"]
    expect(mock_page.locator(f"{HISTORY_DAYS}[data-day='2026-12-05']")).to_have_accessible_name("12月5日 周六")
    expect(mock_page.locator(f"{HISTORY_CHAPTERS}[data-day='2026-12-05'] .history-row")).to_have_count(5)
    server["fail"] = lambda query: False
    retry.click()
    expect(mock_page.locator(f"{HISTORY_DAYS}[data-day='2026-12-05'] .history-day-count")).to_have_text("65")
    assert _toc(mock_page)[:4] == ["2026年12月", "2026-12-09 450", "2026-12-05 65", "2026-12-04 120"]
    # the local lines of that day are far down and were not reached yet
    assert all(int(query.get("cursor", "999")) > 160 for query in server["requests"] if "day" not in query)


@pytest.mark.frontend
@pytest.mark.parametrize("then", [None, "2026-11-20"])
def test_history_goes_to_the_day_asked_for_last(mock_page: Page, running_server: str, seed_memory_file: Path, then: str | None):
    """A day still being read is gone to as soon as it is complete, unless another one was picked in the meantime."""
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    rows = _history_days(("2026-09-01", 10), ("2026-10-02", 90), ("2026-11-20", 230), ("2026-12-08", 40), ("2026-12-09", 12))
    rows.append(_history_row(383, "user", "", "一句没有时间的话"))
    server = _serve_history(mock_page, {"测试猫娘": rows})
    server["hold"] = lambda query: query.get("cursor") == "84"
    _open_history(mock_page, running_server)
    expect(mock_page.locator(HISTORY_CHAPTERS)).to_have_count(3)
    # lines without a day are complete only at the very end; until then nothing offers a way to them
    assert _toc(mock_page)[-2:] == ["2026-10-02", "继续往前翻"]
    mock_page.locator(f"{HISTORY_DAYS}[data-day='2026-10-02']").click()
    _wait_until(mock_page, lambda: server["held"])
    if then:
        mock_page.locator(f"{HISTORY_DAYS}[data-day='{then}']").click()
        expect(_current_day(mock_page)).to_have_attribute("data-day", then)
    server["hold"] = lambda query: False
    for route, query in server["held"]:
        server["answer"](route, query)
    expect(mock_page.locator(HISTORY_CHAPTERS)).to_have_count(6)
    expect(mock_page.locator(HISTORY_CHAPTERS).last.locator("h2")).to_have_text("没有写日子的话")
    mock_page.wait_for_timeout(150)
    expect(_current_day(mock_page)).to_have_attribute("data-day", then or "2026-10-02")
    # the page itself stands there, not only the mark in the directory
    expect(mock_page.locator(f"{HISTORY_CHAPTERS}[data-day='{then or '2026-10-02'}'] .history-head")).to_be_in_viewport()


@pytest.mark.frontend
def test_history_goes_on_with_what_is_under_way(mock_page: Page, running_server: str, seed_memory_file: Path):
    """Pressing the tab one is on changes nothing; leaving it and coming back asks for everything that was cut off."""
    _use_classic_layout(mock_page)
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    rows = _history_days(("2026-06-30", 45), *[(f"2026-08-{day:02d}", 60) for day in range(1, 11)], ("2026-12-09", 12))
    server = _serve_history(mock_page, {"测试猫娘": rows})
    # so high that a first page of hits leaves nothing to scroll
    mock_page.set_viewport_size({"width": 1240, "height": 4200})
    _open_history(mock_page, running_server)
    tab = mock_page.locator("#memory-tab-history")

    server["hold"] = lambda query: query.get("day") == "2026-06-30"
    mock_page.locator("#memory-history-jump-btn").click()
    for _ in range(6):
        mock_page.keyboard.press("PageUp")
    mock_page.locator("#memory-history-calendar [data-date='2026-06-30']").click()
    _wait_until(mock_page, lambda: server["held"])
    tab.click()
    server["hold"] = lambda query: False
    for route, query in server["held"]:
        server["answer"](route, query)
    expect(_current_day(mock_page)).to_have_attribute("data-day", "2026-06-30")
    expect(mock_page.locator(HISTORY_CHAPTERS)).to_have_count(1)

    server["held"].clear()
    server["hold"] = lambda query: "anchor" in query or ("q" in query and "cursor" in query)
    _search_history(mock_page, "2026-06-30")
    expect(mock_page.locator(HISTORY_HITS)).to_have_count(30)
    _wait_until(mock_page, lambda: len(server["held"]) == 2)
    mock_page.locator("#memory-tab-recent").click()
    server["hold"] = lambda query: False
    tab.click()
    expect(mock_page.locator(HISTORY_HITS)).to_have_count(45)
    expect(mock_page.locator(f"{HISTORY_CONTEXT} [data-history-id]").first).to_be_visible()


@pytest.mark.frontend
def test_history_calendar_jumps_to_a_day_and_back(mock_page: Page, running_server: str, seed_memory_file: Path):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    rows = _history_days(("2026-06-30", 8), *[(f"2026-08-{day:02d}", 60) for day in range(1, 11)], ("2026-12-09", 12))
    server = _serve_history(mock_page, {"测试猫娘": rows})
    _open_history(mock_page, running_server)
    opener, calendar = mock_page.locator("#memory-history-jump-btn"), mock_page.locator("#memory-history-calendar")
    day = lambda key: calendar.locator(f"[data-date='{key}']")  # noqa: E731

    opener.click()
    expect(opener).to_have_attribute("aria-expanded", "true")
    expect(calendar.locator(".history-cal-head b")).to_have_text("2026年12月")
    # the day being read is lit and has the keyboard; days already read are dotted; the future cannot be picked
    expect(day("2026-12-09")).to_be_focused()
    expect(day("2026-12-09")).to_have_attribute("aria-current", "date")
    expect(day("2026-12-09")).to_have_class(re.compile(r"\bis-known\b"))
    expect(day("2026-12-08")).not_to_have_class(re.compile(r"\bis-known\b"))
    expect(day("2026-12-11")).to_be_enabled()
    expect(day("2026-12-12")).to_be_disabled()
    expect(calendar.get_by_role("button", name="下个月")).to_be_disabled()

    # Arrows walk days and weeks, PageUp a month, End stops at today instead of walking into the future.
    mock_page.keyboard.press("End")
    expect(day("2026-12-11")).to_be_focused()
    mock_page.keyboard.press("ArrowRight")
    expect(day("2026-12-11")).to_be_focused()
    mock_page.keyboard.press("ArrowUp")
    mock_page.keyboard.press("ArrowLeft")
    expect(day("2026-12-03")).to_be_focused()
    # a day nobody talked on: the stage says so, the directory stays, one press leads back
    mock_page.keyboard.press("Enter")
    expect(calendar).to_be_hidden()
    note = mock_page.locator("#memory-history-note")
    expect(note).to_contain_text("12月3日 周四")
    expect(note).to_contain_text("这一天没有聊过")
    expect(_current_day(mock_page)).to_have_count(0)
    note.get_by_role("button", name="回到最近").click()
    expect(_current_day(mock_page)).to_have_attribute("data-day", "2026-12-09")
    expect(note).to_be_hidden()

    # A day that was never read: only that day is fetched, then the reading goes on from there into the past.
    opener.click()
    mock_page.keyboard.press("Escape")
    expect(calendar).to_be_hidden()
    expect(opener).to_be_focused()
    seen = len(server["requests"])
    opener.click()
    for _ in range(6):
        mock_page.keyboard.press("PageUp")
    expect(calendar.locator(".history-cal-head b")).to_have_text("2026年6月")
    day("2026-06-30").click()
    expect(mock_page.locator(HISTORY_CHAPTERS)).to_have_count(1)
    expect(mock_page.locator(HISTORY_ROWS)).to_have_count(8)
    asked = server["requests"][seen:]
    assert asked[0]["day"] == "2026-06-30"
    # reading on starts at the end of that day stored last, so that nothing stored in between is passed over
    assert all(query.get("cursor") == "8" for query in asked if "day" not in query)
    assert _toc(mock_page) == ["回到最近", "2026年6月", "2026-06-30 8"]
    mock_page.locator("#memory-history-toc").get_by_role("button", name="回到最近").click()
    expect(_current_day(mock_page)).to_have_attribute("data-day", "2026-12-09")

    # Earliest first: the days run the other way, a day still runs from morning to night, and "latest" still means the latest.
    _pick_history_option(mock_page, "order", "最早在前")
    expect(mock_page.locator(HISTORY_CHAPTERS).first).to_have_attribute("data-day", "2026-06-30")
    mock_page.keyboard.press("Escape")
    clocks = mock_page.locator(HISTORY_CHAPTERS).first.locator(".history-time").all_text_contents()
    assert clocks == sorted(clocks)
    opener.click()
    calendar.get_by_role("button", name="回到最近").click()
    expect(mock_page.locator(HISTORY_CHAPTERS).first).to_have_attribute("data-day", "2026-12-09")
    expect(_current_day(mock_page)).to_have_attribute("data-day", "2026-12-09")


@pytest.mark.frontend
def test_history_search_lists_hits_beside_their_context_and_returns_to_the_page(
    mock_page: Page, running_server: str, seed_memory_file: Path
):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    rows = _history_days(*[(f"2026-12-0{day}", 40) for day in range(1, 10)])
    for at, text in ((5, "实验室停电了"), (170, "去实验室跑数据"), (171, "在实验室别待太晚"), (355, "很长的一段话" * 12 + "最后才说到实验室")):
        rows[at]["text"] = text
    server = _serve_history(mock_page, {"测试猫娘": rows})
    _open_history(mock_page, running_server)
    scroller = mock_page.locator("#memory-history-items")
    # The handwriting font can change row heights and Chromium's scroll anchor.
    mock_page.evaluate("document.fonts.ready")
    mock_page.evaluate("document.getElementById('memory-history-items').scrollTop = 900")
    mock_page.wait_for_timeout(100)
    reading = _current_day(mock_page).get_attribute("data-day")

    # nothing is asked while typing; Enter searches
    seen = len(server["requests"])
    mock_page.locator("#memory-history-search-input").press_sequentially("实验室")
    mock_page.wait_for_timeout(150)
    assert len(server["requests"]) == seen
    mock_page.keyboard.press("Enter")
    hits = mock_page.locator(HISTORY_HITS)
    expect(hits).to_have_count(4)
    expect(mock_page.locator(f"{HISTORY} .history-results-head b")).to_have_text("4 句")
    expect(mock_page.locator(f"{HISTORY_HITS} mark")).to_have_text(["实验室"] * 4)
    # a word far into a long line is still in view: the line is shown from a little before it
    expect(hits.first.locator(".history-hit-text")).to_have_text(re.compile(r"^….{12}实验室$"))
    expect(hits.first.locator("mark")).to_be_in_viewport()

    # the first one is picked; picking another changes the right side only
    context = mock_page.locator(HISTORY_CONTEXT)
    expect(hits.first).to_have_attribute("aria-current", "true")
    expect(context.locator(".history-row.is-hit")).to_have_attribute("data-history-id", "356")
    expect(context.locator(".history-row.is-hit")).to_be_in_viewport()
    expect(scroller).to_be_hidden()
    hits.first.focus()
    mock_page.keyboard.press("ArrowDown")
    expect(hits.nth(1)).to_be_focused()
    # until its lines are here the ones before stay, and "read the whole day" cannot be pressed: it would go to the other day
    server["hold"] = lambda query: query.get("anchor") == "172"
    whole_day = mock_page.locator("#memory-history-whole-day-btn")
    expect(whole_day).to_be_enabled()
    mock_page.keyboard.press("Enter")
    expect(hits.nth(1)).to_have_attribute("aria-current", "true")
    _wait_until(mock_page, lambda: server["held"])
    expect(context.locator(".history-head h2")).to_have_text("12月9日 周三")
    expect(whole_day).to_be_disabled()
    server["hold"] = lambda query: False
    server["answer"](*server["held"].pop())
    expect(hits.nth(1)).to_be_focused()
    expect(context.locator(".history-head h2")).to_have_text("12月5日 周六")
    expect(whole_day).to_be_enabled()
    expect(context.locator(".history-row.is-hit mark")).to_have_text("实验室")
    expect(hits).to_have_count(4)
    # the line above the hit by the same speaker keeps its own name, so does the hit
    expect(context.locator(".history-row.is-hit .history-name")).not_to_be_empty()

    # who said it stands on top of the hits
    mock_page.get_by_role("radio", name="你", exact=True).click()
    expect(mock_page.get_by_role("radio", name="你", exact=True)).to_have_attribute("aria-checked", "true")
    assert server["requests"][-1].get("role", "") == "user" or any(query.get("role") == "user" for query in server["requests"][-3:])
    mock_page.locator("#memory-history-more-btn").click()
    expect(mock_page.locator("#memory-history-role-select")).to_be_hidden()
    mock_page.keyboard.press("Escape")

    # Cleared, the page is back where it was being read, and nothing is read a second time for it.
    expect(hits).to_have_count(1)
    mock_page.wait_for_timeout(150)
    asked = len(server["requests"])
    mock_page.locator("#memory-history-clear-search-btn").click()
    expect(hits).to_have_count(0)
    expect(scroller).to_be_visible()
    assert mock_page.evaluate("document.getElementById('memory-history-items').scrollTop") == 900
    assert _current_day(mock_page).get_attribute("data-day") == reading
    expect(mock_page.locator("#memory-history-search-input")).to_have_value("")
    mock_page.wait_for_timeout(150)
    assert len(server["requests"]) == asked

    # "Read the whole day" goes to that day, with the line it came from in view and under the keyboard.
    _search_history(mock_page, "停电")
    expect(context.locator(".history-row.is-hit")).to_have_attribute("data-history-id", "6")
    mock_page.locator("#memory-history-whole-day-btn").click()
    expect(_current_day(mock_page)).to_have_attribute("data-day", "2026-12-01")
    row = mock_page.locator(f"{HISTORY_ROWS}[data-history-id='6']")
    expect(row).to_be_in_viewport()
    expect(row).to_be_focused()
    expect(mock_page.locator(f"{HISTORY_CHAPTERS}[data-day='2026-12-01'] .history-row")).to_have_count(40)

    _search_history(mock_page, "草莓大福")
    expect(mock_page.locator("#memory-history-results")).to_contain_text("没有搜到「草莓大福」")
    # with no hit to show, the right side keeps the day that was being read
    expect(scroller).to_be_visible()

    # More hits coming in leave an open list of the small menu open, with the keyboard where it was in it.
    _search_history(mock_page, "的第")
    expect(hits).to_have_count(30)
    expect(context.locator(".history-row.is-hit")).to_be_visible()
    server["hold"] = lambda query: "cursor" in query
    mock_page.evaluate("() => { const box = document.getElementById('memory-history-hits'); box.scrollTop = box.scrollHeight; }")
    _wait_until(mock_page, lambda: server["held"])
    mock_page.locator("#memory-history-more-btn").click()
    mock_page.locator("#memory-history-order-select").click()
    mock_page.keyboard.press("ArrowDown")
    earliest = mock_page.locator(".nk-select__menu:not([inert]) .nk-select__option").nth(1)
    expect(earliest).to_be_focused()
    server["answer"](*server["held"].pop())
    expect(hits).to_have_count(60)
    expect(earliest).to_be_focused()


@pytest.mark.frontend
def test_history_drops_answers_that_arrive_too_late(mock_page: Page, running_server: str, seed_memory_file: Path):
    _install_ready_memory_browser_routes(
        mock_page, seed_memory_file, recent_files=["recent_测试猫娘.json", "recent_另一位.json"], current_catgirl="测试猫娘",
    )
    server = _serve_history(mock_page, {
        "测试猫娘": [_history_row(1, "user", "2026-12-01 08:00:00", "第一位的话，有暗号")],
        "另一位": [_history_row(1, "user", "2026-11-01 08:00:00", "第二位的话，有暗号")],
    })

    def held_back(**wanted) -> None:
        """The request that is going to be late has been sent, and it is the one that was meant."""
        _wait_until(mock_page, lambda: server["held"])
        assert [{key: query.get(key) for key in wanted} for _route, query in server["held"]] == [wanted]

    def release() -> None:
        held, server["held"] = server["held"], []
        assert held
        for route, query in held:
            server["answer"](route, query)
        mock_page.wait_for_timeout(150)

    # the first role's days are still on their way when the other role is picked
    server["hold"] = lambda query: query["character"] == "测试猫娘"
    mock_page.clock.set_fixed_time("2026-12-11T12:00:00")
    mock_page.goto(f"{running_server}/memory_browser?tab=history")
    mock_page.wait_for_function("() => document.querySelector('.history-shell')?.dataset.historyState === 'loading'")
    held_back(character="测试猫娘")
    _open_role_list(mock_page)
    mock_page.locator("#memory-file-list .cat-btn", has_text="另一位").click()
    expect(mock_page.locator(HISTORY_ROWS)).to_have_count(1)
    release()
    expect(mock_page.locator(HISTORY_ROWS)).to_have_text([re.compile("第二位的话")])

    # an earlier search answers after a later one
    server["hold"] = lambda query: query.get("q") == "第二位"
    _search_history(mock_page, "第二位")
    held_back(q="第二位")
    _search_history(mock_page, "暗号")
    expect(mock_page.locator(HISTORY_HITS)).to_have_count(1)
    expect(mock_page.locator(f"{HISTORY_HITS} mark")).to_have_text("暗号")
    release()
    expect(mock_page.locator(f"{HISTORY_HITS} mark")).to_have_text("暗号")

    # the same when its answer was all in already, and only the page's turn to go on with it comes too late
    server["hold"] = lambda query: False
    mock_page.evaluate("""() => {
        const read = Response.prototype.json;
        window.__lateAnswers = [];
        Response.prototype.json = function () {
            const answer = read.call(this);
            return new URL(this.url).searchParams.get('q') !== '第二位' ? answer
                : answer.then(data => new Promise(done => window.__lateAnswers.push(() => done(data))));
        };
    }""")
    _search_history(mock_page, "第二位")
    mock_page.wait_for_function("window.__lateAnswers.length === 1")
    _search_history(mock_page, "暗号")
    expect(mock_page.locator(f"{HISTORY_HITS} mark")).to_have_text("暗号")
    mock_page.evaluate("window.__lateAnswers.forEach(go => go())")
    mock_page.wait_for_timeout(150)
    expect(mock_page.locator(f"{HISTORY_HITS} mark")).to_have_text(["暗号"])

    # leaving the tab gives up on what is under way; coming back asks again
    server["hold"] = lambda query: query.get("q") == "话"
    _search_history(mock_page, "话")
    expect(mock_page.locator("#memory-history-results")).to_contain_text("正在找…")
    held_back(q="话")
    mock_page.locator("#memory-tab-recent").click()
    release()
    expect(mock_page.locator(HISTORY_HITS)).to_have_count(0)
    server["hold"] = lambda query: False
    mock_page.locator("#memory-tab-history").click()
    expect(mock_page.locator(HISTORY_HITS)).to_have_count(1)
    expect(mock_page.locator(f"{HISTORY_HITS} mark")).to_have_text("话")


@pytest.mark.frontend
def test_history_of_a_role_without_recent_file_says_whose_it_is(mock_page: Page, running_server: str, seed_memory_file: Path):
    _install_ready_memory_browser_routes(
        mock_page, seed_memory_file, recent_files=["recent_测试猫娘.json", "recent_另一位.json"], current_catgirl="测试猫娘",
    )
    server = _serve_history(mock_page, {
        "测试猫娘": _history_days(("2026-12-09", 3)), "另一位": _history_days(("2026-12-08", 3)), "只剩历史的": _history_days(("2026-08-14", 5)),
    })
    _open_history(mock_page, running_server)
    other = mock_page.locator("#memory-history-other")
    expect(other).to_be_hidden()
    mock_page.locator("#memory-history-more-btn").click()
    mock_page.locator("#memory-history-character-select").click()
    # the role picked in the page header, and those the header cannot offer; the others are switched up there
    expect(mock_page.locator(".nk-select__option")).to_have_text(["测试猫娘", "只剩历史的"])
    server["hold"] = lambda query: query["character"] == "只剩历史的"
    mock_page.locator(".nk-select__option", has_text="只剩历史的").click()
    expect(other).to_contain_text("现在翻的是 只剩历史的 的")
    # the way back is there before the days are, and keeps the keyboard while they come in
    back = other.get_by_role("button", name="回到测试猫娘")
    back.focus()
    _wait_until(mock_page, lambda: server["held"])
    server["hold"] = lambda query: False
    server["answer"](*server["held"].pop())
    expect(mock_page.locator(HISTORY_ROWS)).to_have_count(5)
    expect(back).to_be_focused()
    expect(mock_page.locator(f"{HISTORY_ROWS}[data-role='assistant'] .history-name").first).to_have_text("只剩历史的")
    expect(mock_page.locator("#memory-compact-current-role-name")).to_have_text("测试猫娘")
    back.press("Enter")
    expect(mock_page.locator(HISTORY_ROWS)).to_have_count(3)
    expect(other).to_be_hidden()

    # switching in the header leads here as well
    _pick_history_option(mock_page, "character", "只剩历史的")
    expect(other).to_be_visible()
    _open_role_list(mock_page)
    mock_page.locator("#memory-file-list .cat-btn", has_text="另一位").click()
    expect(other).to_be_hidden()
    expect(_current_day(mock_page)).to_have_attribute("data-day", "2026-12-08")


@pytest.mark.frontend
def test_history_without_any_line_offers_a_way_on(mock_page: Page, running_server: str, seed_memory_file: Path):
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    _serve_history(mock_page, {"只剩历史的": _history_days(("2026-08-14", 5))})
    mock_page.goto(f"{running_server}/memory_browser?tab=history")
    note = mock_page.locator("#memory-history-note")
    expect(note).to_contain_text("还没有可以翻的旧对话", timeout=10000)
    expect(mock_page.locator(f"{HISTORY} .history-side")).to_be_hidden()
    note.get_by_role("button", name="翻翻别的角色的").click()
    note.get_by_role("button", name="只剩历史的").click()
    expect(mock_page.locator(HISTORY_ROWS)).to_have_count(5)
    assert not _has_focus(mock_page, "body")
    mock_page.locator("#memory-history-other").get_by_role("button", name="回到测试猫娘").click()
    expect(note).to_contain_text("还没有可以翻的旧对话")


@pytest.mark.frontend
def test_history_fits_narrow_and_low_windows(mock_page: Page, running_server: str, seed_memory_file: Path):
    mock_page.set_viewport_size({"width": 720, "height": 440})
    _install_ready_memory_browser_routes(mock_page, seed_memory_file)
    rows = _history_days(("2026-11-30", 40), ("2026-12-08", 30), ("2026-12-09", 12))
    rows[75]["text"] = "今天实验室停电了"
    rows[40]["text"] = "去实验室跑数据"
    _serve_history(mock_page, {"测试猫娘": rows})
    _open_history(mock_page, running_server)

    # at least four lines of the day are readable in the lowest window, under one row of days
    fully = mock_page.locator("#memory-history-items").evaluate("""box => {
        const seen = box.getBoundingClientRect();
        const top = Math.max(0, seen.top);
        // the lowest strip is where the lines fade out
        const bottom = Math.min(innerHeight, seen.bottom) - 24;
        return [...box.querySelectorAll('.history-row')].filter(row => {
            const r = row.getBoundingClientRect();
            return r.height && r.top >= top && r.bottom <= bottom;
        }).length;
    }""")
    assert fully >= 4, fully
    expect(mock_page.locator(f"{HISTORY} .history-day-full").first).to_have_text("12月9日")
    for selector in ("#memory-history-jump-btn", "#memory-history-search-btn", "#memory-history-more-btn"):
        expect(mock_page.locator(selector)).to_be_in_viewport(ratio=1)
    for opener, pop in (("#memory-history-jump-btn", "#memory-history-calendar"), ("#memory-history-more-btn", "#memory-history-menu")):
        mock_page.locator(opener).click()
        box = mock_page.locator(pop).bounding_box()
        assert box["y"] + box["height"] <= 440 and box["x"] >= 0 and box["x"] + box["width"] <= 720, pop
        mock_page.keyboard.press("Escape")
        expect(mock_page.locator(pop)).to_be_hidden()

    # the magnifier opens the box; given up empty, it folds away again
    field = mock_page.locator("#memory-history-search-input")
    expect(field).to_be_hidden()
    mock_page.locator("#memory-history-search-btn").click()
    expect(field).to_be_focused()
    mock_page.keyboard.press("Tab")
    expect(field).to_be_hidden()
    mock_page.locator("#memory-history-search-btn").click()
    _search_history(mock_page, "实验室")
    # one column: the picked hit unfolds in place
    context = mock_page.locator(f"{HISTORY} .history-hits li.is-open {HISTORY_CONTEXT}")
    expect(context.locator(".history-row.is-hit")).to_contain_text("今天实验室停电了")
    second = mock_page.locator(HISTORY_HITS).nth(1)
    second.focus()
    mock_page.keyboard.press("Enter")
    expect(context.locator(".history-row.is-hit")).to_contain_text("去实验室跑数据")
    expect(context).to_be_focused()
    assert mock_page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    # wide again, the same hit stands on the stage
    mock_page.set_viewport_size({"width": 1240, "height": 700})
    expect(mock_page.locator(f"{HISTORY} .history-hit-scroll .history-row.is-hit")).to_contain_text("去实验室跑数据")
    mock_page.set_viewport_size({"width": 720, "height": 440})
    mock_page.locator("#memory-history-clear-search-btn").click()
    expect(field).to_be_hidden()
    expect(mock_page.locator("#memory-history-search-btn")).to_be_focused()
