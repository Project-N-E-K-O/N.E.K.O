#!/usr/bin/env python3
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Export every chat yarn ball image from one source drawing.

The ball body comes from docs/design/ui-overhaul/yarn-ball/yarn-ball-body.png
(no tail). The tail is never painted by hand: it is the same vector curve the
web page draws (frontend/app-shell/src/chat-host/yarn-ball.ts, SPEC block),
rasterised here, so the desktop frames and the page agree on its shape.

File names, canvases and frame counts stay the ones the desktop shell reads
(appear 24 frames, bounce 36 frames, 58px frames with 2x strips, the 116/232
static ball, the 512 playground ball, the 963x930 large ball). The desktop
ball window shows only pixels inside a fixed outline on Windows/X11
(DESKTOP_OUTLINE below), so every desktop image is checked against it.

Usage:
    python scripts/generate_yarn_ball_assets.py           # write the images
    python scripts/generate_yarn_ball_assets.py --check   # compare with the committed files
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
SOURCE_BODY = ROOT / "docs" / "design" / "ui-overhaul" / "yarn-ball" / "yarn-ball-body.png"
SPEC_JS = ROOT / "frontend" / "app-shell" / "src" / "chat-host" / "yarn-ball.ts"
OUT_DIR = ROOT / "static" / "assets" / "neko-idle"

SS = 4  # supersampling for the tail strokes

# Outline the desktop ball window keeps on Windows/X11, in 58px frame units:
# (x, y, width, height). Pixels outside it are not shown, so nothing may be drawn there.
DESKTOP_OUTLINE = [
    (14, 0, 30, 5),
    (8, 5, 42, 7),
    (4, 12, 50, 9),
    (1, 21, 56, 17),
    (4, 38, 50, 8),
    (8, 46, 48, 6),
    (14, 52, 36, 4),
    (43, 50, 15, 8),
]


OUTLINE_SLACK_PER_1X_PIXEL = 5


def load_spec() -> dict:
    text = SPEC_JS.read_text(encoding="utf-8")
    m = re.search(
        r"/\* yarn-spec:begin \*/\s*(?:export\s+)?(?:const|var)\s+SPEC(?:\s*:[^=]+)?\s*=\s*(\{.*?\});\s*/\* yarn-spec:end \*/",
        text,
        re.S,
    )
    if not m:
        raise SystemExit(f"SPEC block not found in {SPEC_JS}")
    return json.loads(m.group(1))


SPEC = load_spec()
UNIT = SPEC["unit"]
VISIBLE_RATIO = SPEC["visibleRatio"]


# ---------------------------------------------------------------- tail curve (mirrors yarn-ball.ts)

def root_point() -> tuple[float, float]:
    r = SPEC["root"]
    half = UNIT / 2
    return half + r["radius"] * math.cos(r["angle"]), half + r["radius"] * math.sin(r["angle"])


def build_tail(length: float, ang_deg: float, curl: float) -> list[tuple[float, float]]:
    tail = SPEC["tail"]
    x, y = root_point()
    pts = [(x, y)]
    th = math.radians(ang_deg)
    u = 0.0
    for si, (n, span) in enumerate(tail["segments"]):
        du = span / n
        for _ in range(n):
            um = u + du / 2
            if si == 0:
                kap = tail["leadBend"] if um < tail["leadBendUntil"] else tail["leadBack"]
            elif si == 1:
                kap = -2 * math.pi / tail["segments"][1][1]
            else:
                kap = tail["endBend"]
            th += kap * curl * du * length
            x += math.cos(th) * tail["length"] * du * length
            y += math.sin(th) * tail["length"] * du * length
            pts.append((x, y))
            u += du
    return pts


def smooth(pts: list[tuple[float, float]], steps: int = 6) -> list[tuple[float, float]]:
    """Same curve as smoothPath() in yarn-ball.js, sampled into a dense polyline."""
    out = [pts[0]]
    cur = pts[0]
    for i in range(1, len(pts) - 1):
        c = pts[i]
        n = pts[i + 1]
        end = ((c[0] + n[0]) / 2, (c[1] + n[1]) / 2)
        for s in range(1, steps + 1):
            t = s / steps
            a = 1 - t
            out.append((a * a * cur[0] + 2 * a * t * c[0] + t * t * end[0],
                        a * a * cur[1] + 2 * a * t * c[1] + t * t * end[1]))
        cur = end
    out.append(pts[-1])
    return out


def hex_rgba(value: str, alpha: float = 1.0) -> tuple[int, int, int, int]:
    value = value.lstrip("#")
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16), round(255 * alpha)


def stroke_layer(size: tuple[int, int], poly: list[tuple[float, float]], width: float,
                 color: tuple[int, int, int, int]) -> Image.Image:
    """Round-capped, round-joined stroke drawn at SS times the size, opaque in its own layer."""
    w, h = size
    layer = Image.new("L", (w * SS, h * SS), 0)
    draw = ImageDraw.Draw(layer)
    r = width * SS / 2
    scaled = [(x * SS, y * SS) for x, y in poly]
    draw.line(scaled, fill=255, width=max(1, round(width * SS)))
    for x, y in scaled:
        draw.ellipse((x - r, y - r, x + r, y + r), fill=255)
    mask = layer.resize((w, h), Image.LANCZOS)
    if color[3] < 255:
        mask = mask.point(lambda v: v * color[3] // 255)
    out = Image.new("RGBA", (w, h), color[:3] + (0,))
    out.putalpha(mask)
    return out


def draw_tail(canvas: Image.Image, pts_canvas: list[tuple[float, float]], k: float) -> None:
    if len(pts_canvas) < 2:
        return
    poly = smooth(pts_canvas)
    st = SPEC["stroke"]
    col = SPEC["color"]
    for width, color in ((st["edge"], hex_rgba(col["edge"])),
                         (st["fill"], hex_rgba(col["fill"])),
                         (st["core"], hex_rgba(col["core"], col["coreOpacity"]))):
        canvas.alpha_composite(stroke_layer(canvas.size, poly, width * k, color))


# ---------------------------------------------------------------- body

_BODY_CACHE: dict[str, Image.Image] = {}


def body_square() -> Image.Image:
    """Source body cropped to a square around its opaque part (2% pad each side), like the design page."""
    if "sq" not in _BODY_CACHE:
        im = Image.open(SOURCE_BODY).convert("RGBA")
        a = im.getchannel("A").point(lambda v: 0 if v < 24 else v)  # drop the faint white fringe
        im.putalpha(a)
        left, top, right, bottom = a.point(lambda v: 255 if v > 160 else 0).getbbox()
        cx, cy = (left + right) / 2, (top + bottom) / 2
        side = max(right - left, bottom - top)
        half = side / 2 / VISIBLE_RATIO
        box = (round(cx - half), round(cy - half), round(cx + half), round(cy + half))
        _BODY_CACHE["sq"] = im.crop(box)
    return _BODY_CACHE["sq"]


def body_image(box_px: float, spin_deg: float = 0.0, sx: float = 1.0, sy: float = 1.0) -> Image.Image:
    src = body_square()
    if spin_deg:
        src = src.rotate(-spin_deg, resample=Image.BICUBIC)
    w = max(1, round(box_px * sx))
    h = max(1, round(box_px * sy))
    return src.resize((w, h), Image.LANCZOS)


def paste_center(canvas: Image.Image, im: Image.Image, cx: float, cy: float) -> None:
    """Paste `im` centred at (cx, cy) with sub-pixel placement."""
    x0 = cx - im.width / 2
    y0 = cy - im.height / 2
    ix, iy = math.floor(x0), math.floor(y0)
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    layer.paste(im, (ix, iy), im)
    fx, fy = x0 - ix, y0 - iy
    if fx > 1e-3 or fy > 1e-3:
        layer = layer.transform(layer.size, Image.AFFINE, (1, 0, -fx, 0, 1, -fy), resample=Image.BICUBIC)
    canvas.alpha_composite(layer)


# ---------------------------------------------------------------- one ball

def render_ball(size: tuple[int, int], center: tuple[float, float], visible: float, *,
                tail: tuple[float, float, float] | None = None,
                spin: float = 0.0, sx: float = 1.0, sy: float = 1.0, dy: float = 0.0) -> Image.Image:
    """Ball with its body's visible circle `visible` px wide centred at `center`.

    tail = (len, angle, curl) or None. sx/sy squash the ball about its bottom (tail included);
    dy lifts it (negative = up).
    """
    box = visible / VISIBLE_RATIO
    k = box / UNIT
    cx, cy = center
    bottom = cy + box / 2
    ccy = bottom - (box / 2) * sy + dy  # squash keeps the bottom on the ground
    canvas = Image.new("RGBA", size, (0, 0, 0, 0))
    paste_center(canvas, body_image(box, spin, sx, sy), cx, ccy)
    if tail and tail[0] > 0.01:
        pts = build_tail(*tail)
        mapped = [(cx + (x - UNIT / 2) * k * sx, ccy + (y - UNIT / 2) * k * sy) for x, y in pts]
        draw_tail(canvas, mapped, k)
    return canvas


def hang_pose() -> tuple[float, float, float]:
    p = SPEC["pose"]["hang"]
    return 1.0, float(p["angle"]), float(p["curl"])


# ---------------------------------------------------------------- the image set

DESK = SPEC["desktop"]


def desk_frame(scale: int, **kw) -> Image.Image:
    f = DESK["frame"] * scale
    c = (DESK["bodyCenter"][0] * scale, DESK["bodyCenter"][1] * scale)
    return render_ball((f, f), c, DESK["bodyVisible"] * scale, **kw)


def ease_out(t: float) -> float:
    return 1 - (1 - t) ** 3


def ease_in_out(t: float) -> float:
    return t * t * (3 - 2 * t)


def clamp01(v: float) -> float:
    return max(0.0, min(1.0, v))


def appear_pose(i: int, n: int = 24) -> dict:
    """Tail-less ball (what the chat window leaves behind) -> the tail flicks out and hangs."""
    hang = SPEC["pose"]["hang"]
    if i == 0:
        return {"tail": None}
    if i >= n - 1:
        return {"tail": hang_pose()}
    t = i / (n - 1)
    length = ease_out(clamp01(t / 0.45))
    # comes out pointing down-right, swings a little past the resting angle and settles
    s = clamp01(t / 0.9)
    ang = hang["angle"] + (36 - hang["angle"]) * math.exp(-3.6 * s) * math.cos(4.6 * s)
    curl = 0.72 + 0.28 * ease_in_out(clamp01((t - 0.1) / 0.6))
    spin = 14 * math.sin(math.pi * clamp01(t / 0.6))
    return {"tail": (length, ang, curl), "spin": spin}


def bounce_pose(i: int, n: int = 36) -> dict:
    """Clicked: the ball dips, hops, and reels its tail in while it turns once (the chat window pulls the line out)."""
    hang = SPEC["pose"]["hang"]
    if i == 0:
        return {"tail": hang_pose()}
    t = i / (n - 1)
    press = math.sin(math.pi * clamp01(t / 0.12))            # dip
    hop = math.sin(math.pi * clamp01((t - 0.08) / 0.34))     # up and down
    land = math.sin(math.pi * clamp01((t - 0.42) / 0.14))    # small landing squash
    sq = 0.04 * press + 0.025 * land - 0.015 * hop
    reel = ease_in_out(clamp01((t - 0.03) / 0.34))
    length = 1 - reel
    tail = None
    if length > 0.01:
        tail = (length, hang["angle"] + 10 * reel, hang["curl"])
    return {"tail": tail, "sx": 1 + sq, "sy": 1 - sq, "dy": -1.4 * hop, "spin": -360 * reel}


def strip(frames: list[Image.Image]) -> Image.Image:
    w, h = frames[0].size
    out = Image.new("RGBA", (w * len(frames), h), (0, 0, 0, 0))
    for i, f in enumerate(frames):
        out.alpha_composite(f, (i * w, 0))
    return out


def build_all() -> dict[str, Image.Image]:
    images: dict[str, Image.Image] = {}
    # body only: the page draws the ball in the bar and the minimized ball from this (tail is vector)
    images["chat-minimized-yarn-ball-body.png"] = body_image(128)
    # static ball with its tail (page fallback ball, Linux self-ball, legacy entry icons)
    for name, scale in (("chat-minimized-yarn-ball-116.png", 2), ("chat-minimized-yarn-ball-232.png", 4)):
        images[name] = desk_frame(scale, tail=hang_pose())
    # desktop ball window strips: rest pose = bounce frame 0 = appear last frame
    for scale, suffix in ((1, "1x"), (2, "2x")):
        images[f"chat-minimized-yarn-ball-window-appear-{suffix}.png"] = strip(
            [desk_frame(scale, **appear_pose(i)) for i in range(24)])
        images[f"chat-minimized-yarn-ball-window-bounce-{suffix}.png"] = strip(
            [desk_frame(scale, **bounce_pose(i)) for i in range(36)])
    # playground: no tail, visible circle = canvas inset on all four sides
    pg = SPEC["playground"]
    images["chat-minimized-yarn-ball-playground.png"] = render_ball(
        (pg["canvas"], pg["canvas"]), (pg["canvas"] / 2, pg["canvas"] / 2), pg["canvas"] - 2 * pg["inset"], tail=None)
    # large ball (visit background, preload)
    images["chat-minimized-yarn-ball.png"] = render_ball((963, 930), (390, 400), 700, tail=hang_pose())
    return images


# ---------------------------------------------------------------- checks

DESKTOP_FILES = {
    "chat-minimized-yarn-ball-116.png": (2, 1),
    "chat-minimized-yarn-ball-232.png": (4, 1),
    "chat-minimized-yarn-ball-window-appear-1x.png": (1, 24),
    "chat-minimized-yarn-ball-window-appear-2x.png": (2, 24),
    "chat-minimized-yarn-ball-window-bounce-1x.png": (1, 36),
    "chat-minimized-yarn-ball-window-bounce-2x.png": (2, 36),
}


def outline_mask(scale: int) -> Image.Image:
    f = DESK["frame"] * scale
    m = Image.new("L", (f, f), 0)
    d = ImageDraw.Draw(m)
    for x, y, w, h in DESKTOP_OUTLINE:
        d.rectangle((x * scale, y * scale, (x + w) * scale - 1, (y + h) * scale - 1), fill=255)
    return m


def pixels_outside_outline(im: Image.Image, scale: int, frames: int) -> int:
    """Most mostly-opaque pixels any one frame draws outside the desktop outline."""
    f = DESK["frame"] * scale
    inv = ImageChops.invert(outline_mask(scale))
    worst = 0
    for i in range(frames):
        a = im.crop((i * f, 0, (i + 1) * f, f)).getchannel("A").point(lambda v: 255 if v > 128 else 0)
        worst = max(worst, ImageChops.multiply(a, inv).histogram()[255])
    return worst


def compare(a: Image.Image, b: Image.Image) -> tuple[float, int]:
    if a.size != b.size:
        return float("inf"), 255
    diff = ImageChops.difference(a.convert("RGBA"), b.convert("RGBA"))
    hist = diff.histogram()
    total = sum(v * (i % 256) for i, v in enumerate(hist))
    mean = total / (a.width * a.height * 4)
    return mean, max(ch[1] for ch in diff.getextrema())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="compare with the committed images, write nothing")
    parser.add_argument("--out", type=Path, default=OUT_DIR, help="where to write (default: static/assets/neko-idle)")
    args = parser.parse_args(argv)
    images = build_all()
    failures: list[str] = []
    for name, (scale, frames) in DESKTOP_FILES.items():
        worst = pixels_outside_outline(images[name], scale, frames)
        # a few anti-aliased edge pixels may touch the steps of the outline (the old drawing did too)
        if worst > OUTLINE_SLACK_PER_1X_PIXEL * scale * scale:
            failures.append(f"{name}: {worst} pixels outside the desktop ball outline")
    if args.check:
        for name, im in images.items():
            path = OUT_DIR / name
            if not path.exists():
                failures.append(f"{name}: missing")
                continue
            mean, peak = compare(im, Image.open(path))
            if mean > 0.5 or peak > 48:
                failures.append(f"{name}: differs from what the source and SPEC give (mean {mean:.2f}, peak {peak})")
    else:
        for name, im in images.items():
            im.save(args.out / name, optimize=True)
            print(f"wrote {name} {im.size[0]}x{im.size[1]}")
    for f in failures:
        print("FAIL", f, file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
