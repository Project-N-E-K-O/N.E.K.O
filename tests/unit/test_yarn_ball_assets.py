"""The chat yarn ball images match their source drawing and the shared tail curve.

Every file under static/assets/neko-idle/chat-minimized-yarn-ball* is produced by
scripts/generate_yarn_ball_assets.py from one body drawing plus the tail SPEC in
static/app/app-react-chat-window/yarn-ball.js. The desktop shell reads these files
by name, frame count and frame size, and the cat / playground code measures the
ball inside them, so those numbers are pinned here too.
"""
import re
from pathlib import Path

import pytest

PIL = pytest.importorskip("PIL")
from PIL import Image, ImageChops  # noqa: E402

from scripts import generate_yarn_ball_assets as gen  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
ASSETS = ROOT / "static" / "assets" / "neko-idle"
CORE_JS = ROOT / "static" / "avatar" / "avatar-ui-buttons" / "core.js"


def _open(name):
    return Image.open(ASSETS / name).convert("RGBA")


def _frame(strip, index, size):
    return strip.crop((index * size, 0, (index + 1) * size, size))


def _same(a, b, peak=24):
    diff = ImageChops.difference(a, b)
    return max(ch[1] for ch in diff.getextrema()) <= peak


def _opaque_box(im, threshold=128):
    return im.getchannel("A").point(lambda v: 255 if v > threshold else 0).getbbox()


def test_committed_images_are_what_the_source_and_spec_give():
    # Regenerates everything in memory and compares; also enforces the desktop outline.
    assert gen.main(["--check"]) == 0


@pytest.mark.parametrize(
    "name,width,height",
    [
        ("chat-minimized-yarn-ball-116.png", 116, 116),
        ("chat-minimized-yarn-ball-232.png", 232, 232),
        ("chat-minimized-yarn-ball-window-appear-1x.png", 58 * 24, 58),
        ("chat-minimized-yarn-ball-window-appear-2x.png", 116 * 24, 116),
        ("chat-minimized-yarn-ball-window-bounce-1x.png", 58 * 36, 58),
        ("chat-minimized-yarn-ball-window-bounce-2x.png", 116 * 36, 116),
        ("chat-minimized-yarn-ball-playground.png", 512, 512),
        ("chat-minimized-yarn-ball.png", 963, 930),
        ("chat-minimized-yarn-ball-body.png", 128, 128),
    ],
)
def test_file_names_and_canvases_the_shell_reads_stay(name, width, height):
    assert _open(name).size == (width, height)


@pytest.mark.parametrize("suffix,size", [("1x", 58), ("2x", 116)])
def test_desktop_rest_pose_is_one_drawing(suffix, size):
    # The ball window shows bounce frame 0 at rest, so the appear strip must end on it.
    appear = _open(f"chat-minimized-yarn-ball-window-appear-{suffix}.png")
    bounce = _open(f"chat-minimized-yarn-ball-window-bounce-{suffix}.png")
    assert _same(_frame(appear, 23, size), _frame(bounce, 0, size))
    if suffix == "2x":
        assert _same(_open("chat-minimized-yarn-ball-116.png"), _frame(bounce, 0, size))


def test_appear_starts_without_a_tail_and_bounce_ends_without_one():
    # The chat window hands over a ball whose tail is reeled in; the tail flicks out in the
    # appear strip and is reeled back in during the bounce while the chat window pulls it out.
    appear = _open("chat-minimized-yarn-ball-window-appear-2x.png")
    bounce = _open("chat-minimized-yarn-ball-window-bounce-2x.png")
    rest = _opaque_box(_frame(bounce, 0, 116))
    first = _opaque_box(_frame(appear, 0, 116))
    last = _opaque_box(_frame(bounce, 35, 116))
    # with the tail hanging the drawing reaches further right and down than the body alone
    assert rest[2] > first[2] + 10 and rest[3] > first[3] + 10
    assert abs(last[2] - first[2]) <= 2 and abs(last[3] - first[3]) <= 2


def _core_constant(name):
    from tests.unit.avatar_ui_buttons_source import read_avatar_ui_buttons_source

    m = re.search(rf"const {name} = (\d+);", read_avatar_ui_buttons_source())
    assert m, name
    return int(m.group(1))


def test_body_sits_where_the_cat_contact_math_expects_it():
    # core.js measures the body's left/right edge inside the 116 image to stand the cat beside it.
    left = _core_constant("_NEKO_IDLE_CAT1_NATIVE_YARN_BODY_LEFT_PX")
    right = _core_constant("_NEKO_IDLE_CAT1_NATIVE_YARN_BODY_RIGHT_PX")
    body = _open("chat-minimized-yarn-ball-116.png").crop((0, 0, 116, 80))  # above the tail
    box = _opaque_box(body)
    assert abs(box[0] - left) <= 2
    assert abs(box[2] - right) <= 2


def test_playground_ball_fills_the_inset_circle_the_physics_uses():
    # core.js: visible yarn circle = 512 canvas inset 62 on every side. The drawing is about
    # 3% taller than wide, so its left/right edges sit a few pixels inside the circle.
    box = _opaque_box(_open("chat-minimized-yarn-ball-playground.png"))
    for edge, want in zip(box, (62, 62, 450, 450)):
        assert abs(edge - want) <= 6


def test_spec_block_is_plain_json_in_the_page_script():
    spec = gen.load_spec()
    assert spec["tail"]["segments"] and spec["pose"]["hang"]["curl"] == 1
