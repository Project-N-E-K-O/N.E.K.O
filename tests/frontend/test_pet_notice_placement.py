"""Notices anchored to the Pet viewport remain visible when its window is cropped."""

import json
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from tests.helpers.flat_domain_source import flat_domain_source


STATIC = Path(__file__).resolve().parents[2] / "static"
DISPLAY_WIDTH, DISPLAY_HEIGHT = 1280, 800


def _show_feedback_notice(page: Page, crop_x: int, crop_y: int, width: int, height: int):
    page.set_viewport_size({"width": width, "height": height})
    page.set_content("<style>html { overflow: hidden } body { margin: 0 }</style>")
    if (width, height) != (DISPLAY_WIDTH, DISPLAY_HEIGHT):
        page.evaluate(
            """({x, y, width, height}) => {
                const root = document.documentElement;
                root.classList.add('neko-niri-pet-physical-crop');
                root.style.setProperty('--neko-niri-pet-crop-offset-x', x);
                root.style.setProperty('--neko-niri-pet-crop-offset-y', y);
                root.style.setProperty('--neko-niri-pet-virtual-width', width + 'px');
                root.style.setProperty('--neko-niri-pet-virtual-height', height + 'px');
                Object.assign(document.body.style, {
                    width: width + 'px',
                    height: height + 'px',
                    transform: 'translate(' + -x + 'px, ' + -y + 'px)'
                });
            }""",
            {"x": crop_x, "y": crop_y, "width": DISPLAY_WIDTH, "height": DISPLAY_HEIGHT},
        )
    for sheet in ("index.css", "neko-ui.css", "neko-notices.css", "home-notices.css"):
        page.add_style_tag(path=str(STATIC / "css" / sheet))
    page.add_script_tag(path=str(STATIC / "feedback-upgrade-notice.js"))
    page.evaluate("""() => {
        window.dispatchEvent(new Event('neko:feedback-upgrade-required'));
        document.addEventListener('click', event => {
            const link = event.target.closest('#neko-feedback-upgrade-notice a');
            if (link) {
                event.preventDefault();
                document.body.dataset.followedLink = link.href;
            }
        });
    }""")


@pytest.mark.frontend
@pytest.mark.parametrize(
    ("crop_x", "crop_y", "width", "height"),
    [
        (0, 0, DISPLAY_WIDTH, DISPLAY_HEIGHT),
        (440, 330, 300, 240),
        (-45, -25, 300, 240),
        (1050, 630, 300, 240),
    ],
    ids=["web", "crop", "top-left-overhang", "bottom-right-overhang"],
)
def test_feedback_and_mmd_notices_fit_the_visible_pet_window(
    page: Page, crop_x: int, crop_y: int, width: int, height: int
):
    _show_feedback_notice(page, crop_x, crop_y, width, height)
    page.add_script_tag(path=str(STATIC / "mmd" / "mmd-ui-debug.js"))

    visible_left = max(0, -crop_x)
    visible_top = max(0, -crop_y)
    visible_right = min(width, DISPLAY_WIDTH - crop_x)
    visible_bottom = min(height, DISPLAY_HEIGHT - crop_y)

    def assert_in_view(locator):
        box = locator.bounding_box()
        assert box is not None
        assert visible_left <= box["x"] < box["x"] + box["width"] <= visible_right
        assert visible_top <= box["y"] < box["y"] + box["height"] <= visible_bottom
        return box

    notice = page.get_by_role("status")
    assert_in_view(notice)
    link = notice.get_by_role("link", name="Get the update")
    assert_in_view(link)
    link.click()
    expect(page.locator("body")).to_have_attribute(
        "data-followed-link", "https://github.com/Project-N-E-K-O/N.E.K.O/releases"
    )

    page.evaluate("showMMDDebugToast('Settings saved')")
    toast = page.locator("#mmd-debug-toast.show")
    expect(toast).to_have_text("Settings saved")
    box = assert_in_view(toast)
    assert abs(box["x"] + box["width"] / 2 - (visible_left + visible_right) / 2) <= 1


@pytest.mark.frontend
def test_short_feedback_notice_scrolls_to_the_update_link(page: Page):
    visible_height = 60
    _show_feedback_notice(page, 440, DISPLAY_HEIGHT - visible_height, 300, 240)
    notice = page.get_by_role("status")
    link = notice.get_by_role("link", name="Get the update")
    assert notice.evaluate("el => el.scrollHeight > el.clientHeight")
    assert link.evaluate("el => el.getBoundingClientRect().top >= el.closest('aside').getBoundingClientRect().bottom")

    notice.hover()
    page.mouse.wheel(0, 300)
    page.wait_for_function("document.getElementById('neko-feedback-upgrade-notice').scrollTop > 0")
    box = link.bounding_box()
    assert box is not None
    assert 0 <= box["y"] < box["y"] + box["height"] <= visible_height
    link.click()
    expect(page.locator("body")).to_have_attribute(
        "data-followed-link", "https://github.com/Project-N-E-K-O/N.E.K.O/releases"
    )


@pytest.mark.frontend
@pytest.mark.parametrize(("crop_x", "crop_y", "width", "height"), [(0, 0, DISPLAY_WIDTH, DISPLAY_HEIGHT), (440, 330, 300, 240)])
def test_blocked_memory_deletion_notice_opens_its_question(page: Page, crop_x: int, crop_y: int, width: int, height: int):
    """It takes the place of the update notice, and its buttons can be reached in a cropped Pet window."""
    _show_feedback_notice(page, crop_x, crop_y, width, height)
    page.evaluate("""() => {
        window.t = (key, values) => values && values.name ? key + ':' + values.name : key;
        window.lanlan_config = {lanlan_name: 'Neko'};
        window.live2dManager = {}; window.handleModelReload = async () => {};
        window.fetch = async path => ({ok: true, json: async () => path.endsWith('/status') ? {characters: [{
            displayName: 'Neko', characterSyncId: 'c'.repeat(32), binding: {enabled: true, channelStatus: {},
                longTermWipe: {bindingId: 'd'.repeat(32), generation: 1, revision: 2, completedAt: 3, choice: null}}
        }]} : {}});
    }""")
    page.add_script_tag(content=flat_domain_source("static/app/app-chat-sync.js"))
    page.evaluate("window.nekoChatSync.notifyMediaChanged()")
    notice = page.locator("#neko-memory-sync-notice")
    expect(notice).to_be_visible()
    expect(page.locator("#neko-feedback-upgrade-notice")).to_be_hidden()
    box = notice.bounding_box()
    assert box is not None and 0 <= box["x"] and box["x"] + box["width"] <= width
    assert 0 <= box["y"] and box["y"] + box["height"] <= height

    notice.get_by_role("button", name="chatSync.wipeNoticeOpen").click()
    dialog = page.locator("#chat-sync-dialog")
    expect(dialog).to_be_visible()
    dialog.get_by_role("button", name="chatSync.close").click()
    notice.get_by_role("button", name="chatSync.close").click()
    expect(notice).to_have_count(0)
    expect(page.locator("#neko-feedback-upgrade-notice")).to_be_visible()


@pytest.mark.frontend
@pytest.mark.parametrize("choice", ["keep", "apply"])
@pytest.mark.parametrize(("language", "width", "height"), [("en", 300, 240), ("ru", 300, 300), ("ru", 400, 300), ("ru", 400, 420)])
def test_a_short_pet_window_still_reaches_both_answers(page: Page, language: str, width: int, height: int, choice: str):
    labels = json.loads((STATIC / "locales" / f"{language}.json").read_text(encoding="utf-8"))["chatSync"]
    _show_feedback_notice(page, 440, 330, width, height)
    page.add_style_tag(path=str(STATIC / "css" / "chat_sync.css"))
    page.evaluate("""labels => {
        window.t = (key, values = {}) => (labels[key.replace('chatSync.', '')] || key).replace(/{{(.*?)}}/g, (_, name) => values[name]);
        window.lanlan_config = {lanlan_name: 'Neko'}; window.posts = [];
        window.fetch = async (path, options) => {
            if (options && options.method === 'POST') {
                window.posts.push(JSON.parse(options.body));
                if (window.posts.length === 1) return {ok: false, json: async () => ({detail: 'chat_sync_unavailable'})};
            }
            return {ok: true, json: async () => path.endsWith('/status') ? {characters: [{
                displayName: 'Neko', characterSyncId: 'c'.repeat(32), binding: {enabled: true, channelStatus: {long_term: {status: 'waiting'}},
                    localMemoryDiagnostics: ['long_term_memory_wipe_blocked'],
                    longTermWipe: {bindingId: 'd'.repeat(32), generation: 1, revision: 2, completedAt: 3, choice: null}}
            }]} : {}};
        };
    }""", labels)
    page.add_script_tag(content=flat_domain_source("static/app/app-chat-sync.js"))
    page.evaluate("window.nekoChatSync.openSettings('Neko')")
    # A real click: it scrolls as a user would and fails when the button stays out of the window.
    answer = page.get_by_role("button", name=labels["wipeKeep" if choice == "keep" else "wipeApply"])
    answer.click(timeout=5000)
    # The first answer could not be saved. The reason is on screen, not cut off, next to buttons that still work.
    problem = page.locator("#chat-sync-dialog .chat-sync-notes")
    expect(problem).to_contain_text("chat_sync_unavailable")
    assert problem.evaluate("""node => {
        const box = node.getBoundingClientRect();
        return box.height >= 18 && node.contains(document.elementFromPoint(box.x + box.width / 2, box.y + 9));
    }""")
    answer.click(timeout=5000)
    assert [post["choice"] for post in page.evaluate("window.posts")] == [choice, choice]
