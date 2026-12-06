"""Notices anchored to the Pet viewport remain visible when its window is cropped."""

from pathlib import Path

import pytest
from playwright.sync_api import Page, expect


STATIC = Path(__file__).resolve().parents[2] / "static"
DISPLAY_WIDTH, DISPLAY_HEIGHT = 1280, 800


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
    page.add_style_tag(path=str(STATIC / "css" / "index.css"))
    page.add_script_tag(path=str(STATIC / "feedback-upgrade-notice.js"))
    page.add_script_tag(path=str(STATIC / "mmd" / "mmd-ui-debug.js"))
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
