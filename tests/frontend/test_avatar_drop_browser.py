"""File drops use the same coordinates as the active model in a cropped Pet window."""

from pathlib import Path

import pytest
from playwright.sync_api import Page


AVATAR_SCRIPTS = Path(__file__).resolve().parents[2] / "static" / "avatar"


@pytest.mark.frontend
@pytest.mark.parametrize(
    ("host", "model", "png_bounds"),
    [
        ("web", "live2d", None),
        ("power-save", "live2d", None),
        ("power-save", "vrm", None),
        ("power-save", "mmd", None),
        ("power-save", "pngtuber", "virtual"),
        ("power-save", "pngtuber", "local"),
        ("niri", "live2d", None),
        ("niri", "vrm", None),
    ],
)
def test_file_drop_reaches_avatar_and_keeps_hint_in_view(page: Page, tmp_path, host, model, png_bounds):
    page.set_viewport_size({"width": 320, "height": 300})
    page.set_content('<style>html { overflow: hidden } body { margin: 0 }</style>')
    page.evaluate(
        """({host, model, pngBounds}) => {
            const offset = host === 'web' ? {x: 0, y: 0} : {x: 580, y: 340};
            if (host !== 'web') {
                document.documentElement.style.setProperty('--neko-niri-pet-crop-offset-x', offset.x);
                document.documentElement.style.setProperty('--neko-niri-pet-crop-offset-y', offset.y);
                Object.assign(document.body.style, {
                    width: '1280px',
                    height: '800px',
                    transform: 'translate(' + -offset.x + 'px, ' + -offset.y + 'px)'
                });
                Object.defineProperty(window, 'innerWidth', {value: 1280});
                Object.defineProperty(window, 'innerHeight', {value: 800});
                window.__nekoNiriPetPhysicalCrop = {
                    getLayoutState: () => ({enabled: true, source: host + ':test'}),
                    toLayoutVirtualPoint: ({x, y}) => ({x: x + offset.x, y: y + offset.y})
                };
            }
            if (model === 'pngtuber') {
                // A layered PNGTuber has a hidden image before the visible canvas.
                document.body.innerHTML = '<div id="pngtuber-container">'
                    + '<img class="pngtuber-image" hidden>'
                    + '<canvas class="pngtuber-image"></canvas></div>';
                const canvas = document.querySelector('canvas');
                canvas.style.cssText = 'position:fixed;width:236px;height:200px;'
                    + 'left:' + (64 + offset.x) + 'px;top:' + (60 + offset.y) + 'px';
                if (pngBounds === 'virtual') {
                    // The desktop preload can report this canvas in virtual coordinates.
                    HTMLCanvasElement.prototype.getBoundingClientRect = function () {
                        const rect = Element.prototype.getBoundingClientRect.call(this);
                        return new DOMRect(rect.x + offset.x, rect.y + offset.y, rect.width, rect.height);
                    };
                }
            } else {
                const virtual = model === 'live2d' || host === 'power-save';
                window.avatarReactionBubble = {
                    getActiveAvatarBubbleAnchor: () => ({
                        type: model,
                        bounds: {
                            left: 64 + (virtual ? offset.x : 0),
                            top: 60 + (virtual ? offset.y : 0),
                            width: 236,
                            height: 200
                        }
                    })
                };
            }
            window.droppedFiles = [];
            window.appButtons = {
                sendAvatarDropPayload: async (payload) => {
                    window.droppedFiles.push(payload);
                    return true;
                }
            };
        }""",
        {"host": host, "model": model, "pngBounds": png_bounds},
    )
    for name in ("avatar-drop-parser.js", "avatar-drop-intake.js"):
        page.add_script_tag(path=str(AVATAR_SCRIPTS / name))

    file = tmp_path / "test-note.txt"
    file.write_text("A note for the avatar.", encoding="utf-8")
    session = page.context.new_cdp_session(page)
    drag_data = {"items": [], "files": [str(file)], "dragOperationsMask": 1}

    def dispatch(kind, x=292):
        session.send("Input.dispatchDragEvent", {"type": kind, "x": x, "y": 140, "data": drag_data})

    dispatch("dragEnter", x=8)
    dispatch("dragOver", x=8)
    hint = page.locator("#neko-avatar-drop-overlay.is-visible")
    assert hint.count() == 0

    # Chromium can spend the first update entering the canvas drag target.
    dispatch("dragOver")
    dispatch("dragOver")
    assert hint.text_content(timeout=1500) == "Release to hand over files"
    rect = hint.bounding_box()
    assert 0 < rect["x"] < rect["x"] + rect["width"] <= 320
    assert 0 < rect["y"] < rect["y"] + rect["height"] <= 300

    dispatch("drop")
    page.wait_for_function("window.droppedFiles.length === 1")
    payload = page.evaluate("window.droppedFiles[0]")
    assert payload["targetType"] == model
    assert payload["rejected"] == []
    assert len(payload["items"]) == 1
    assert payload["items"][0]["name"] == file.name
    assert payload["items"][0]["content"] == "A note for the avatar."
