"""Exercise the two crop entry points against real canvas pixels, with synthetic images only."""

from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from tests.static_app_parts import add_migrated_domain_bundle

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.frontend


def _drag(page: Page, x: int, y: int, width: int, height: int) -> None:
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + width, y + height, steps=4)
    page.mouse.up()


@pytest.mark.parametrize("standalone", [True, False], ids=["desktop-overlay", "app-shell"])
def test_crop_recapture_annotation_and_pin(page: Page, standalone: bool) -> None:
    page.set_viewport_size({"width": 800, "height": 600})
    page.set_content("<!doctype html><meta charset='utf-8'><body></body>")
    page.add_style_tag(path=str(ROOT / "static/css/index.css"))
    # index.css pulls this in with @import, which an inlined style tag cannot resolve.
    page.add_style_tag(path=str(ROOT / "static/css/crop-overlay.css"))
    if standalone:
        page.add_script_tag(path=str(ROOT / "static/dist/app-shell/neko-crop-overlay.iife.js"))
    else:
        add_migrated_domain_bundle(page, "app-crop")

    page.evaluate("""() => {
        const source = document.createElement('canvas');
        source.width = 800;
        source.height = 600;
        const context = source.getContext('2d');
        const frame = color => {
            context.fillStyle = color;
            context.fillRect(0, 0, source.width, source.height);
            return source.toDataURL();
        };
        window.t = key => 'test-' + key;
        window.cropResult = window.appCrop.cropImage(frame('black'), {
            allowPin: true,
            copyToClipboard: false,
            recaptureFn: async () => frame('lime'),
            onRecaptureImageReady: () => { window.recaptureReady = true; },
        });
    }""")
    page.wait_for_function("document.querySelector('.crop-bg-image').naturalWidth === 800")
    page.locator(".crop-tab").nth(1).click()
    page.wait_for_function("window.recaptureReady === true")

    _drag(page, 100, 100, 320, 240)
    expect(page.locator(".crop-selection-badge")).to_have_text("320 × 240")
    page.locator('[title="test-chat.cropToolRect"]').click()
    _drag(page, 150, 150, 160, 120)
    pixel = "document.querySelector('.crop-canvas').getContext('2d').getImageData(150, 175, 1, 1).data"
    page.wait_for_function(f"{pixel}[0] === 255")
    page.keyboard.press("Control+z")
    page.wait_for_function(f"{pixel}[3] === 0")
    page.keyboard.press("Control+y")
    page.wait_for_function(f"{pixel}[0] === 255")

    page.locator(".crop-tool-pin").click()
    result = page.evaluate("""async () => {
        const {action, dataUrl} = await window.cropResult;
        const image = new Image();
        image.src = dataUrl;
        await image.decode();
        const output = document.createElement('canvas');
        output.width = image.width;
        output.height = image.height;
        const context = output.getContext('2d');
        context.drawImage(image, 0, 0);
        const rgb = (x, y) => Array.from(context.getImageData(x, y, 1, 1).data).slice(0, 3);
        return {action, size: [image.width, image.height], background: rgb(5, 5), stroke: rgb(50, 75)};
    }""")
    assert result == {
        "action": "pin",
        "size": [320, 240],
        "background": [0, 255, 0],
        "stroke": [255, 59, 48],
    }
    expect(page.locator("#crop-overlay")).to_be_hidden()
