#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Neko ID card renderer.

Draws the front and back of a catgirl ID card with Pillow only: no model call,
no network. Also runnable standalone for previews.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import os
import random
import secrets
from typing import Optional

from PIL import Image, ImageDraw, ImageFilter, ImageFont

# ---------------------------------------------------------------- 字体
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 仓库自带的字体，装了就有中文，不依赖系统
_BUNDLED_FONTS = [
    # 桌面端打包后，前端构建产物会落到 static/react/neko-chat/
    os.path.join(
        _PROJECT_ROOT, "static", "react", "neko-chat", "assets", "Yozai-Medium.ttf"
    ),
    # 源码树里前端原始资源位置
    os.path.join(
        _PROJECT_ROOT, "frontend", "react-neko-chat", "public", "assets", "Yozai-Medium.ttf"
    ),
]

# 跨平台常见中文字体，给没有自带字体的环境兵底
_CROSS_PLATFORM_FONTS = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
]

FONT_CANDIDATES = {
    "bold": [
        "/usr/share/fonts/HarmonyFont/Harmony-Bold.ttf",
        "/usr/share/fonts/SubSetSourceHanSans/SourceHanSansSC-Bold.otf",
        "/usr/share/fonts/google-droid-fonts/DroidSansFallback.ttf",
    ],
    "medium": [
        "/usr/share/fonts/HarmonyFont/Harmony-Medium.ttf",
        "/usr/share/fonts/SubSetSourceHanSans/SourceHanSansSC-Medium.otf",
        "/usr/share/fonts/google-droid-fonts/DroidSansFallback.ttf",
    ],
    "regular": [
        "/usr/share/fonts/HarmonyFont/Harmony-Regular.ttf",
        "/usr/share/fonts/SubSetSourceHanSans/SourceHanSansSC-Regular.otf",
        "/usr/share/fonts/google-droid-fonts/DroidSansFallback.ttf",
    ],
}


_FONT_CACHE: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}


def _font(weight: str, size: int) -> ImageFont.FreeTypeFont:
    """Return a font that can render CJK text, or fail loudly if none exists."""
    key = (weight, size)
    cached = _FONT_CACHE.get(key)
    if cached is not None:
        return cached
    candidates = (
        list(_BUNDLED_FONTS)
        + list(FONT_CANDIDATES.get(weight, FONT_CANDIDATES["regular"]))
        + list(_CROSS_PLATFORM_FONTS)
    )
    for path in candidates:
        if not os.path.exists(path):
            continue
        try:
            font = ImageFont.truetype(path, size)
        except OSError:
            continue
        _FONT_CACHE[key] = font
        return font
    raise RuntimeError(
        "找不到可用的中文字体：请安装 Noto Sans CJK，或确认 "
        "frontend/react-neko-chat/public/assets/Yozai-Medium.ttf 存在"
    )


def _fit_font(
    draw: ImageDraw.ImageDraw,
    text: str,
    weight: str,
    size: int,
    max_width: int,
    min_size: int = 12,
) -> ImageFont.FreeTypeFont:
    """Shrink the font size until the text fits, keeping short values untouched."""
    while size > min_size:
        font = _font(weight, size)
        if draw.textlength(text, font=font) <= max_width:
            return font
        size -= 2
    return _font(weight, min_size)


def _split_for_width(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_width: int,
) -> list[str]:
    """Split over-wide text into two lines, ellipsizing the tail if needed."""
    limit = int(max_width * 0.88)
    first = ""
    cut = 0
    for index, char in enumerate(text):
        if draw.textlength(first + char, font=font) <= limit:
            first += char
            cut = index + 1
        else:
            break
    rest = text[cut:]
    if not rest:
        return [first]
    second = ""
    for char in rest:
        if draw.textlength(second + char, font=font) <= limit:
            second += char
        else:
            second = (second[:-1] if second else "") + "…"
            break
    if not second:
        second = "…"
    return [first, second]


# ---------------------------------------------------------------- 调色
INK = (38, 38, 52)
SUB = (120, 118, 136)
PINK = (255, 138, 170)
PINK_DARK = (226, 92, 132)
BLUE = (126, 170, 255)
PAPER = (255, 250, 252)
LINE = (232, 224, 232)

W, H = 900, 560


def _rounded_mask(size, radius):
    m = Image.new("L", size, 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius, fill=255)
    return m


def _gradient(size, top, bottom):
    w, h = size
    base = Image.new("RGB", (1, h))
    d = ImageDraw.Draw(base)
    for y in range(h):
        t = y / max(1, h - 1)
        d.point((0, y), tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3)))
    return base.resize((w, h))


def _draw_avatar(draw: ImageDraw.ImageDraw, box, seed: str):
    """Draw a catgirl silhouette avatar when no photo is supplied."""
    x0, y0, x1, y1 = box
    cx = (x0 + x1) / 2
    cy = (y0 + y1) / 2
    r = min(x1 - x0, y1 - y0) * 0.30
    rnd = random.Random(seed)

    # 耳朵
    ear = r * 0.95
    for sx in (-1, 1):
        px = cx + sx * r * 0.62
        py = cy - r * 0.72
        draw.polygon(
            [(px - ear * 0.42, py + ear * 0.55), (px + ear * 0.42, py + ear * 0.55), (px + sx * ear * 0.12, py - ear * 0.55)],
            fill=PINK,
            outline=PINK_DARK,
        )
        draw.polygon(
            [(px - ear * 0.22, py + ear * 0.42), (px + ear * 0.22, py + ear * 0.42), (px + sx * ear * 0.05, py - ear * 0.28)],
            fill=(255, 205, 220),
        )
    # 脸
    draw.ellipse((cx - r, cy - r * 0.92, cx + r, cy + r * 1.02), fill=(255, 246, 242), outline=PINK_DARK, width=3)
    # 刘海
    draw.chord((cx - r * 0.98, cy - r * 1.05, cx + r * 0.98, cy + r * 0.55), 180, 360, fill=PINK)
    # 眼睛
    eye_y = cy - r * 0.02
    for sx in (-1, 1):
        ex = cx + sx * r * 0.38
        draw.ellipse((ex - r * 0.115, eye_y - r * 0.16, ex + r * 0.115, eye_y + r * 0.16), fill=INK)
        draw.ellipse((ex - r * 0.045, eye_y - r * 0.10, ex + r * 0.02, eye_y - r * 0.03), fill=(255, 255, 255))
    # 腮红
    for sx in (-1, 1):
        bx = cx + sx * r * 0.60
        draw.ellipse((bx - r * 0.14, eye_y + r * 0.24, bx + r * 0.14, eye_y + r * 0.40), fill=(255, 190, 205))
    # 嘴
    my = eye_y + r * 0.42
    draw.arc((cx - r * 0.10, my - r * 0.06, cx + r * 0.10, my + r * 0.12), 20, 160, fill=PINK_DARK, width=3)
    # 胡须
    for sx in (-1, 1):
        for i, dy in enumerate((-6, 6)):
            draw.line(
                [(cx + sx * r * 0.30, my - 2 + dy * 0.3), (cx + sx * r * 0.95, my - 14 + dy)],
                fill=(210, 200, 210),
                width=2,
            )
    _ = rnd  # 预留随机点缀


def _id_number(name: str, age: str = "15", issue_date: str = "", nonce: str | None = None) -> str:
    """Build an 18-digit ID number.

    Layout: 6-digit virtual region code, 8-digit birthday, 3-digit sequence and
    a checksum. The birthday is derived from name and age, so it stays stable
    for one catgirl; the sequence is random, so each card differs. The checksum
    follows ISO 7064 MOD 11-2 and may end with X.
    """
    today = _dt.date.today()
    issue = today
    if issue_date:
        for fmt in ("%Y.%m.%d", "%Y-%m-%d"):
            try:
                issue = _dt.datetime.strptime(issue_date, fmt).date()
                break
            except ValueError:
                continue
    try:
        age_i = int(str(age).strip().rstrip("岁"))
    except (TypeError, ValueError):
        age_i = 15
    birth_year = max(1900, issue.year - age_i)

    h = hashlib.sha256(f"{name}|{age}".encode("utf-8")).digest()
    month = h[0] % 12 + 1
    day = h[1] % 28 + 1

    if nonce is None:
        nonce = str(secrets.randbelow(10**12))
    seq = int.from_bytes(
        hashlib.sha256(f"{name}|{age}|{nonce}".encode("utf-8")).digest()[:4], "big"
    ) % 1000

    base = f"990101{birth_year:04d}{month:02d}{day:02d}{seq:03d}"
    weights = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
    check_map = "10X98765432"
    checksum = sum(int(c) * w for c, w in zip(base, weights)) % 11
    return base + check_map[checksum]


def _serial(seed: str) -> str:
    """Legacy helper: build an 18-digit number from a seed string."""
    name, _, age = seed.partition("|")
    return _id_number(name or seed, age or "15", "")


def generate_card_no(
    name: str, age: str = "15", issue_date: Optional[str] = None
) -> tuple[str, str]:
    """Generate one card number and issue date so both sides can share them."""
    issue = issue_date or _dt.date.today().strftime("%Y.%m.%d")
    return _id_number(name, age, issue), issue


def render_card(
    name: str = "YUI",
    race: str = "猫娘",
    age: str = "15",
    self_call: str = "本喵",
    avatar_path: Optional[str] = None,
    issue_date: Optional[str] = None,
    card_no: Optional[str] = None,
    out_path: str = "neko_id_card.png",
) -> str:
    issue_date = issue_date or _dt.date.today().strftime("%Y.%m.%d")
    card_no = card_no or _id_number(name, age, issue_date)

    img = _gradient((W, H), (255, 248, 251), (238, 244, 255)).convert("RGBA")

    # 防伪斜纹
    pattern = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    pd = ImageDraw.Draw(pattern)
    for x in range(-H, W, 26):
        pd.line([(x, H), (x + H, 0)], fill=(255, 138, 170, 10), width=6)
    img.alpha_composite(pattern)

    draw = ImageDraw.Draw(img)

    # 外框
    draw.rounded_rectangle((18, 18, W - 18, H - 18), 26, outline=(255, 255, 255), width=3)
    draw.rounded_rectangle((22, 22, W - 22, H - 22), 22, outline=(240, 220, 232), width=1)

    # 顶部色带
    draw.rounded_rectangle((22, 22, W - 22, 116), 22, fill=INK)
    draw.rectangle((22, 92, W - 22, 116), fill=INK)
    draw.text((52, 40), "猫 娘 身 份 证", font=_font("bold", 40), fill=(255, 255, 255))
    draw.text((54, 86), "NEKO IDENTITY CARD  ·  PROJECT N.E.K.O.", font=_font("medium", 15), fill=(196, 196, 214))

    # 照片框
    px0, py0, px1, py1 = 52, 150, 302, 460
    photo = Image.new("RGBA", (px1 - px0, py1 - py0), (255, 244, 248, 255))
    pdraw = ImageDraw.Draw(photo)
    _draw_avatar(pdraw, (0, 0, px1 - px0, py1 - py0), seed=f"{name}{age}")
    if avatar_path and os.path.exists(avatar_path):
        try:
            src = Image.open(avatar_path).convert("RGBA")
            sw, sh = src.size
            scale = max((px1 - px0) / sw, (py1 - py0) / sh)
            src = src.resize((int(sw * scale), int(sh * scale)), Image.LANCZOS)
            left = (src.width - (px1 - px0)) // 2
            top = (src.height - (py1 - py0)) // 2
            photo = src.crop((left, top, left + (px1 - px0), top + (py1 - py0)))
        except Exception:
            pass
    photo.putalpha(_rounded_mask(photo.size, 18))
    img.alpha_composite(photo, (px0, py0))
    draw.rounded_rectangle((px0, py0, px1, py1), 18, outline=(255, 255, 255), width=3)

    # 字段
    fields = [
        ("姓　名", name),
        ("种　族", race),
        ("年　龄", f"{age} 岁"),
        ("自　称", self_call),
    ]
    x = 344
    y = 146
    for label, value in fields:
        draw.text((x, y + 8), label, font=_font("regular", 17), fill=SUB)
        text = str(value)
        max_width = W - 56 - (x + 92)
        value_font = _fit_font(draw, text, "bold", 30, max_width)
        if draw.textlength(text, font=value_font) <= max_width:
            draw.text((x + 92, y), text, font=value_font, fill=INK)
        else:
            for line_index, line in enumerate(_split_for_width(draw, text, value_font, max_width)):
                draw.text(
                    (x + 92, y + line_index * (value_font.size + 4)),
                    line,
                    font=value_font,
                    fill=INK,
                )
        y += 62

    # 分隔线
    draw.line([(x, y + 4), (W - 56, y + 4)], fill=LINE, width=2)

    # 证件号
    draw.text((x, y + 20), "证件号码", font=_font("regular", 16), fill=SUB)
    draw.text((x, y + 42), card_no, font=_font("medium", 21), fill=PINK_DARK)

    # 底部
    draw.text((x, y + 84), f"签发日期  {issue_date}", font=_font("regular", 15), fill=SUB)
    draw.text((x, y + 106), "有效期限  永久（只要你还记得她）", font=_font("regular", 15), fill=SUB)

    # 右侧竖排装饰
    badge = Image.new("RGBA", (120, 120), (0, 0, 0, 0))
    bd = ImageDraw.Draw(badge)
    bd.ellipse((6, 6, 114, 114), fill=(255, 255, 255, 210), outline=PINK, width=4)
    bd.text((34, 30), "NEKO", font=_font("bold", 20), fill=PINK_DARK)
    bd.text((30, 58), "ID CARD", font=_font("medium", 13), fill=SUB)
    bd.text((44, 76), "· · ·", font=_font("bold", 16), fill=PINK_DARK)
    badge = badge.rotate(-12, expand=True, resample=Image.BICUBIC)
    img.alpha_composite(badge, (W - 190, H - 190))

    # 印章
    seal = Image.new("RGBA", (150, 150), (0, 0, 0, 0))
    sd = ImageDraw.Draw(seal)
    sd.ellipse((4, 4, 146, 146), outline=(226, 92, 132, 150), width=4)
    sd.ellipse((16, 16, 134, 134), outline=(226, 92, 132, 90), width=1)
    sd.text((34, 44), "猫娘计划", font=_font("bold", 22), fill=(226, 92, 132, 160))
    sd.text((50, 76), "认证专用", font=_font("regular", 16), fill=(226, 92, 132, 140))
    seal = seal.rotate(14, expand=True, resample=Image.BICUBIC)
    img.alpha_composite(seal, (W - 250, 130))

    # 轻微暗角
    vig = Image.new("L", (W, H), 0)
    vd = ImageDraw.Draw(vig)
    vd.ellipse((-W * 0.25, -H * 0.25, W * 1.25, H * 1.25), fill=255)
    vig = vig.filter(ImageFilter.GaussianBlur(80))
    dark = Image.new("RGBA", (W, H), (60, 40, 60, 26))
    img = Image.composite(img, Image.alpha_composite(img, dark), vig)

    os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)
    img.convert("RGB").save(out_path, "PNG")
    return out_path


def render_back(
    name: str = "YUI",
    card_no: Optional[str] = None,
    issue_date: Optional[str] = None,
    age: str = "15",
    authority: str = "猫娘计划 · Project N.E.K.O.",
    out_path: str = "neko_id_card_back.png",
) -> str:
    """Card back: issuing authority, validity, notes and stamp."""
    issue_date = issue_date or _dt.date.today().strftime("%Y.%m.%d")
    card_no = card_no or _id_number(name, age, issue_date)

    img = _gradient((W, H), (255, 248, 251), (238, 244, 255)).convert("RGBA")
    pattern = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    pd = ImageDraw.Draw(pattern)
    for x in range(-H, W, 26):
        pd.line([(x, H), (x + H, 0)], fill=(255, 138, 170, 10), width=6)
    img.alpha_composite(pattern)

    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((18, 18, W - 18, H - 18), 26, outline=(255, 255, 255), width=3)
    draw.rounded_rectangle((22, 22, W - 22, H - 22), 22, outline=(240, 220, 232), width=1)

    # 顶部色带
    draw.rounded_rectangle((22, 22, W - 22, 116), 22, fill=INK)
    draw.rectangle((22, 92, W - 22, 116), fill=INK)
    draw.text((52, 40), "签 发 信 息", font=_font("bold", 40), fill=(255, 255, 255))
    draw.text((54, 86), "ISSUING INFORMATION  ·  REVERSE SIDE", font=_font("medium", 15), fill=(196, 196, 214))

    # 左列信息
    x = 56
    y = 146
    draw.text((x, y), "签发机关", font=_font("regular", 15), fill=SUB)
    draw.text((x, y + 24), authority, font=_font("bold", 24), fill=INK)

    y += 76
    draw.text((x, y), "有效期限", font=_font("regular", 15), fill=SUB)
    draw.text((x, y + 24), "永久（只要你还记得她）", font=_font("bold", 22), fill=INK)

    y += 76
    draw.text((x, y), "证件号码", font=_font("regular", 15), fill=SUB)
    draw.text((x, y + 24), card_no, font=_font("medium", 20), fill=PINK_DARK)

    y += 76
    draw.text((x, y), "签发日期", font=_font("regular", 15), fill=SUB)
    draw.text((x, y + 24), issue_date, font=_font("medium", 20), fill=INK)

    # 注意事项
    notes = [
        "一、本证仅用于证明持证猫娘身份，不得转借、涂改。",
        "二、接受碳基生物查验时，应主动出示本证。",
        "三、本证长期有效，遗失请向猫娘计划挂失补办。",
    ]
    draw.line([(56, 428), (W - 56, 428)], fill=LINE, width=2)
    draw.text((56, 442), "注 意 事 项", font=_font("bold", 15), fill=SUB)
    ny = 468
    for line in notes:
        draw.text((56, ny), line, font=_font("regular", 14), fill=(92, 90, 106))
        ny += 24

    # 印章
    seal = Image.new("RGBA", (150, 150), (0, 0, 0, 0))
    sd = ImageDraw.Draw(seal)
    sd.ellipse((4, 4, 146, 146), outline=(226, 92, 132, 150), width=4)
    sd.ellipse((16, 16, 134, 134), outline=(226, 92, 132, 90), width=1)
    sd.text((34, 44), "猫娘计划", font=_font("bold", 22), fill=(226, 92, 132, 160))
    sd.text((50, 76), "认证专用", font=_font("regular", 16), fill=(226, 92, 132, 140))
    seal = seal.rotate(14, expand=True, resample=Image.BICUBIC)
    img.alpha_composite(seal, (W - 210, 220))

    os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)
    img.convert("RGB").save(out_path, "PNG")
    return out_path


def _back_path(out_path: str) -> str:
    """Back-side path: swap the suffix without clobbering the front image."""
    stem, ext = os.path.splitext(out_path)
    return f"{stem}_back{ext or '.png'}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", default="YUI")
    ap.add_argument("--race", default="猫娘")
    ap.add_argument("--age", default="15")
    ap.add_argument("--self-call", default="本喵")
    ap.add_argument("--avatar", default=None)
    ap.add_argument("--out", default="neko_id_card.png")
    ap.add_argument("--side", choices=["front", "back", "both"], default="front")
    a = ap.parse_args()
    back_out = _back_path(a.out)
    if a.side == "back":
        print(render_back(a.name, age=a.age, out_path=back_out))
    elif a.side == "both":
        issue_date = _dt.date.today().strftime("%Y.%m.%d")
        card_no = _id_number(a.name, a.age, issue_date)
        front = render_card(
            a.name,
            a.race,
            a.age,
            a.self_call,
            a.avatar,
            issue_date=issue_date,
            card_no=card_no,
            out_path=a.out,
        )
        back = render_back(
            a.name,
            card_no=card_no,
            issue_date=issue_date,
            age=a.age,
            out_path=back_out,
        )
        print(front)
        print(back)
    else:
        print(render_card(a.name, a.race, a.age, a.self_call, a.avatar, out_path=a.out))


if __name__ == "__main__":
    main()
