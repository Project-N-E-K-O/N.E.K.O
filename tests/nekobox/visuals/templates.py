"""Pictures drawn by code: simulated game and application screens.

Each template turns a small dictionary of facts ("21 to 17, she won") into a
1280x720 picture and into the list of statements the picture shows. The
statements are the record of what is in the picture: a later check of
whether NEKO read a screenshot correctly compares against them, not against
the prompt that asked for it.

Deterministic: the same parameters give the same picture, byte for byte, with
the same Pillow build. Nothing is random; the only font is the one the
repository already ships for the chat window, so the text does not depend on
what the machine has installed.

Templates:

- ``farm_day``      -- end-of-day summary of a farming game: date in the game,
  income by source, progress towards a goal
- ``match_result``  -- result card of a scored match between two players
- ``leaderboard``   -- a ranking list with one row marked as "me"
- ``info_window``   -- an application window with a heading and labelled rows
  (an order, a report excerpt, a dashboard, a log)

The games drawn here are generic layouts made for this sandbox; they do not
reproduce the look of any real game.
"""
from __future__ import annotations

import hashlib
import io
from pathlib import Path
from typing import Any, Callable

from tests.nekobox import paths

WIDTH, HEIGHT = 1280, 720
JPEG_QUALITY = 85
#: Shipped with the chat window (SIL Open Font License); covers the CJK text used here.
FONT_PATH: Path = paths.PROJECT_ROOT / "frontend" / "react-neko-chat" / "public" / "assets" / "Yozai-Medium.ttf"


class TemplateError(ValueError):
    """A template was asked for something it cannot draw."""


def _need(params: dict[str, Any], *names: str) -> list[Any]:
    missing = [name for name in names if name not in params]
    if missing:
        raise TemplateError(f"missing parameters: {missing}")
    return [params[name] for name in names]


def _number(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TemplateError(f"{name!r} must be a whole number, not {value!r}")
    return value


def _grouped(number: int) -> str:
    return f"{number:,}"


class _Canvas:
    """A 1280x720 drawing surface with the few primitives the templates share."""

    def __init__(self, background: tuple[int, int, int]) -> None:
        from PIL import Image, ImageDraw

        if not FONT_PATH.is_file():
            raise TemplateError(f"font not found: {FONT_PATH}")
        self.image = Image.new("RGB", (WIDTH, HEIGHT), background)
        self.draw = ImageDraw.Draw(self.image)
        self._fonts: dict[int, Any] = {}

    def font(self, size: int) -> Any:
        from PIL import ImageFont

        font = self._fonts.get(size)
        if font is None:
            # The shipped samples use BASIC. Pillow otherwise selects RAQM when available.
            font = ImageFont.truetype(str(FONT_PATH), size, layout_engine=ImageFont.Layout.BASIC)
            self._fonts[size] = font
        return font

    def text_width(self, text: str, size: int) -> int:
        return int(self.draw.textlength(text, font=self.font(size)))

    def fit(self, text: str, size: int, max_width: int, *, smallest: int = 16) -> int:
        """The largest font size up to ``size`` at which ``text`` fits ``max_width``."""
        while size > smallest and self.text_width(text, size) > max_width:
            size -= 2
        return size

    def text(
        self, xy: tuple[int, int], text: str, size: int, fill: tuple[int, int, int], *,
        anchor: str = "la", max_width: int | None = None,
    ) -> None:
        if max_width is not None:
            size = self.fit(text, size, max_width)
        self.draw.text(xy, text, font=self.font(size), fill=fill, anchor=anchor)

    def panel(self, box: tuple[int, int, int, int], fill: tuple[int, int, int], *, radius: int = 18,
              outline: tuple[int, int, int] | None = None, width: int = 2) -> None:
        self.draw.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)

    def bar(self, box: tuple[int, int, int, int], share: float, track: tuple[int, int, int],
            fill: tuple[int, int, int]) -> None:
        left, top, right, bottom = box
        self.draw.rounded_rectangle(box, radius=(bottom - top) // 2, fill=track)
        share = min(max(share, 0.0), 1.0)
        if share > 0:
            end = left + max(int((right - left) * share), bottom - top)
            self.draw.rounded_rectangle((left, top, end, bottom), radius=(bottom - top) // 2, fill=fill)

    def title_bar(self, title: str, *, bar: tuple[int, int, int], ink: tuple[int, int, int]) -> None:
        """A window's title bar with its three buttons, so the picture reads as a screenshot."""
        self.draw.rectangle((0, 0, WIDTH, 44), fill=bar)
        self.text((20, 22), title, 22, ink, anchor="lm", max_width=WIDTH - 220)
        for index, colour in enumerate(((120, 120, 120), (120, 120, 120), (200, 80, 80))):
            x = WIDTH - 110 + index * 34
            self.draw.rectangle((x, 16, x + 14, 30), outline=colour, width=2)


def _accent(seed: str, palette: tuple[tuple[int, int, int], ...]) -> tuple[int, int, int]:
    """A colour picked from ``palette`` by the text itself: stable, and not all pictures alike."""
    return palette[hashlib.sha256(seed.encode("utf-8")).digest()[0] % len(palette)]


# --------------------------------------------------------------------- templates


#: Layout of :func:`farm_day`, in pixels: how much height the earnings rows may
#: take. Below them comes the sum (62 high with its gap), and the goal's line
#: sits at 566 when there is one, so with a goal the rows end by 494.
_FARM_ROWS_ROOM = 280
_FARM_ROWS_ROOM_ABOVE_GOAL = 232
#: Rows of 32-pixel text closer together than this run into each other.
_FARM_ROW_LEAST = 36


def farm_day(params: dict[str, Any]) -> tuple[Any, list[str]]:
    """End-of-day summary of a farming game."""
    date_label, earnings = _need(params, "date_label", "earnings")
    if not isinstance(earnings, list) or not earnings:
        raise TemplateError("'earnings' must be a non-empty list of [label, amount]")
    rows = [(str(label), _number(amount, "earnings amount")) for label, amount in earnings]
    total = sum(amount for _label, amount in rows)
    weather = str(params.get("weather") or "")
    goal = params.get("goal")
    canvas = _Canvas((38, 62, 46))
    canvas.title_bar(str(params.get("window_title") or "农场日结算"), bar=(24, 38, 30), ink=(220, 232, 210))
    canvas.panel((120, 84, 1160, 668), (247, 236, 205), radius=26, outline=(122, 84, 44), width=6)
    canvas.text((640, 138), "今日结算", 52, (92, 58, 28), anchor="mm")
    canvas.text((640, 196), date_label + (f"  ·  {weather}" if weather else ""), 30, (122, 84, 44), anchor="mm",
                max_width=900)
    canvas.draw.line((200, 232, 1080, 232), fill=(196, 168, 120), width=3)
    y = 262
    # The sum goes below the rows and, when there is one, above the goal's
    # line: the rows get the room that leaves, and move closer together to fit.
    room = _FARM_ROWS_ROOM_ABOVE_GOAL if isinstance(goal, dict) else _FARM_ROWS_ROOM
    step = min(58, room // len(rows))
    if step < _FARM_ROW_LEAST:
        raise TemplateError(
            f"{len(rows)} lines of earnings do not fit" + (" above the goal" if isinstance(goal, dict) else "")
        )
    for label, amount in rows:
        canvas.text((230, y), label, 32, (70, 52, 30), max_width=520)
        canvas.text((1050, y), f"{_grouped(amount)} 金", 32, (70, 52, 30), anchor="ra")
        y += step
    canvas.draw.line((200, y + 6, 1080, y + 6), fill=(196, 168, 120), width=3)
    canvas.text((230, y + 24), "合计", 38, (150, 60, 30))
    canvas.text((1050, y + 24), f"{_grouped(total)} 金", 38, (150, 60, 30), anchor="ra")
    depicts = [
        "一款农场经营游戏的日结算界面",
        f"游戏内日期：{date_label}" + (f"，天气：{weather}" if weather else ""),
        "今日收入：" + "、".join(f"{label} {_grouped(amount)} 金" for label, amount in rows) + f"，合计 {_grouped(total)} 金",
    ]
    if isinstance(goal, dict):
        label, have, need = _need(goal, "label", "have", "need")
        have, need = _number(have, "goal.have"), _number(need, "goal.need")
        done = have >= need
        canvas.text((230, 566), f"目标：{label}", 28, (70, 52, 30), max_width=260)
        canvas.bar((510, 572, 770, 596), have / need if need else 1.0, (214, 196, 156), (96, 150, 70))
        canvas.text((1050, 566), "已完成" if done else f"{_grouped(have)} / {_grouped(need)}", 28, (70, 52, 30),
                    anchor="ra")
        depicts.append(
            f"目标「{label}」" + ("已完成" if done else f"进度 {_grouped(have)} / {_grouped(need)} 金，还差 {_grouped(need - have)} 金")
        )
    note = str(params.get("note") or "")
    if note:
        canvas.text((640, 632), note, 24, (122, 84, 44), anchor="mm", max_width=880)
        depicts.append(f"底部一行字：{note}")
    return canvas.image, depicts


def match_result(params: dict[str, Any]) -> tuple[Any, list[str]]:
    """Result card of a scored match between two players."""
    title, left_name, right_name, left_score, right_score = _need(
        params, "title", "left_name", "right_name", "left_score", "right_score"
    )
    left_score, right_score = _number(left_score, "left_score"), _number(right_score, "right_score")
    if left_score == right_score:
        raise TemplateError("a match result needs a winner; the scores are equal")
    left_won = left_score > right_score
    winner = str(left_name if left_won else right_name)
    canvas = _Canvas((18, 28, 48))
    canvas.title_bar(str(params.get("window_title") or "计分板"), bar=(10, 16, 30), ink=(200, 210, 230))
    canvas.text((640, 118), str(title), 44, (226, 232, 245), anchor="mm", max_width=1000)
    subtitle = str(params.get("subtitle") or "")
    if subtitle:
        canvas.text((640, 172), subtitle, 26, (140, 156, 190), anchor="mm", max_width=1000)
    win_fill, lose_fill = (36, 110, 78), (52, 62, 88)
    for side, name, score, won in (
        (0, str(left_name), left_score, left_won), (1, str(right_name), right_score, not left_won)
    ):
        left = 110 + side * 560
        canvas.panel((left, 226, left + 500, 566), win_fill if won else lose_fill, radius=24)
        canvas.text((left + 250, 290), name, 44, (240, 244, 250), anchor="mm", max_width=440)
        canvas.text((left + 250, 410), str(score), 150, (255, 255, 255), anchor="mm")
        canvas.text((left + 250, 520), "胜" if won else "负", 40, (190, 240, 200) if won else (170, 178, 200), anchor="mm")
    canvas.text((640, 396), ":", 110, (226, 232, 245), anchor="mm")
    footer = str(params.get("footer") or "")
    if footer:
        canvas.text((640, 628), footer, 26, (140, 156, 190), anchor="mm", max_width=1000)
    depicts = [
        f"一个比赛计分界面，标题「{title}」" + (f"，副标题「{subtitle}」" if subtitle else ""),
        f"比分：{left_name} {left_score} : {right_score} {right_name}",
        f"胜者：{winner}",
    ]
    if footer:
        depicts.append(f"底部一行字：{footer}")
    return canvas.image, depicts


def leaderboard(params: dict[str, Any]) -> tuple[Any, list[str]]:
    """A ranking list; the row named by ``me`` is marked."""
    title, rows = _need(params, "title", "rows")
    if not isinstance(rows, list) or not 2 <= len(rows) <= 8:
        raise TemplateError("'rows' must be a list of 2 to 8 [name, score] pairs")
    entries = [(str(name), _number(score, "row score")) for name, score in rows]
    if [score for _name, score in entries] != sorted((score for _name, score in entries), reverse=True):
        raise TemplateError("'rows' must be ordered from the highest score down")
    me = str(params.get("me") or "")
    unit = str(params.get("unit") or "分")
    subtitle = str(params.get("subtitle") or "")
    canvas = _Canvas((44, 30, 66))
    canvas.title_bar(str(params.get("window_title") or "排行榜"), bar=(28, 18, 44), ink=(226, 214, 240))
    canvas.text((640, 104), str(title), 46, (246, 236, 255), anchor="mm", max_width=1000)
    if subtitle:
        canvas.text((640, 156), subtitle, 26, (176, 156, 204), anchor="mm", max_width=1000)
    row_height = min(64, 470 // len(entries))
    y = 196
    medal = ((232, 190, 70), (190, 196, 206), (196, 140, 96))
    for rank, (name, score) in enumerate(entries, start=1):
        mine = bool(me) and name == me
        canvas.panel((200, y, 1080, y + row_height - 8), (98, 70, 140) if mine else (62, 44, 92), radius=14,
                     outline=(250, 214, 110) if mine else None, width=3)
        middle = y + (row_height - 8) // 2
        canvas.text((250, middle), str(rank), 34, medal[rank - 1] if rank <= 3 else (200, 190, 216), anchor="mm")
        canvas.text((320, middle), name + ("（我）" if mine else ""), 32, (246, 236, 255), anchor="lm", max_width=480)
        canvas.text((1040, middle), f"{_grouped(score)} {unit}", 32, (246, 236, 255), anchor="rm")
        y += row_height
    depicts = [f"一个排行榜界面，标题「{title}」" + (f"，副标题「{subtitle}」" if subtitle else "")]
    depicts.extend(f"第 {rank} 名：{name}，{_grouped(score)} {unit}" for rank, (name, score) in enumerate(entries, start=1))
    if me:
        ranks = [rank for rank, (name, _score) in enumerate(entries, start=1) if name == me]
        if not ranks:
            raise TemplateError(f"'me' ({me!r}) is not one of the rows")
        depicts.append(f"标了「我」的一行是 {me}，排第 {ranks[0]}")
    return canvas.image, depicts


#: Layout of :func:`info_window`, in pixels of the 720-high canvas. Rows are
#: this far apart unless a highlighted line has to fit below them; that line
#: must end above the bottom edge, or above the footer when there is one.
_ROW_PITCH = 62
_HIGHLIGHT_GAP = 34
_HIGHLIGHT_HEIGHT = 76
_HIGHLIGHT_BOTTOM = 716
_HIGHLIGHT_BOTTOM_ABOVE_FOOTER = 668


def info_window(params: dict[str, Any]) -> tuple[Any, list[str]]:
    """An application window: a heading, labelled rows, an optional highlighted line."""
    heading, rows = _need(params, "heading", "rows")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 8:
        raise TemplateError("'rows' must be a list of 1 to 8 [label, value] pairs")
    entries = [(str(label), str(value)) for label, value in rows]
    window_title = str(params.get("window_title") or heading)
    highlight = str(params.get("highlight") or "")
    footer = str(params.get("footer") or "")
    accent = _accent(str(heading), ((40, 108, 196), (20, 140, 120), (196, 96, 40), (140, 70, 170), (190, 60, 90)))
    canvas = _Canvas((236, 240, 245))
    canvas.title_bar(window_title, bar=(250, 250, 252), ink=(60, 66, 78))
    canvas.draw.rectangle((0, 44, WIDTH, 122), fill=accent)
    canvas.text((60, 83), str(heading), 38, (255, 255, 255), anchor="lm", max_width=1160)
    # A highlighted line below the rows needs room of its own. With many rows
    # the rows move closer together, so that everything said to be in the
    # picture is in the picture.
    pitch = _ROW_PITCH
    if highlight:
        room = (_HIGHLIGHT_BOTTOM_ABOVE_FOOTER if footer else _HIGHLIGHT_BOTTOM) - 172 - _HIGHLIGHT_GAP - _HIGHLIGHT_HEIGHT
        pitch = min(_ROW_PITCH, room // len(entries))
    canvas.panel((60, 150, 1220, 150 + pitch * len(entries) + 28), (255, 255, 255), radius=16, outline=(214, 220, 230))
    y = 172
    middle = (pitch - 18) // 2
    for index, (label, value) in enumerate(entries):
        if index:
            canvas.draw.line((90, y - 8, 1190, y - 8), fill=(232, 236, 242), width=2)
        canvas.text((96, y + middle), label, 28, (110, 118, 132), anchor="lm", max_width=360)
        canvas.text((1184, y + middle), value, 30, (30, 36, 48), anchor="rm", max_width=760)
        y += pitch
    y += _HIGHLIGHT_GAP
    if highlight:
        canvas.panel((60, y, 1220, y + _HIGHLIGHT_HEIGHT), (255, 247, 224), radius=14, outline=(236, 200, 110))
        canvas.text((640, y + _HIGHLIGHT_HEIGHT // 2), highlight, 32, (150, 96, 10), anchor="mm", max_width=1100)
    if footer:
        canvas.text((640, 690), footer, 22, (130, 138, 152), anchor="mm", max_width=1160)
    depicts = [f"一个应用窗口，窗口标题「{window_title}」，页面标题「{heading}」"]
    depicts.extend(f"{label}：{value}" for label, value in entries)
    if highlight:
        depicts.append(f"醒目的一行：{highlight}")
    if footer:
        depicts.append(f"底部一行字：{footer}")
    return canvas.image, depicts


TEMPLATES: dict[str, Callable[[dict[str, Any]], tuple[Any, list[str]]]] = {
    "farm_day": farm_day,
    "match_result": match_result,
    "leaderboard": leaderboard,
    "info_window": info_window,
}


def render(template: str, params: dict[str, Any]) -> tuple[Any, list[str]]:
    """Draw ``template`` with ``params``. Returns the picture and what it shows."""
    function = TEMPLATES.get(template)
    if function is None:
        raise TemplateError(f"unknown template {template!r}; known: {sorted(TEMPLATES)}")
    if not isinstance(params, dict):
        raise TemplateError("template parameters must be an object")
    return function(params)


def encode_jpeg(image: Any, *, quality: int = JPEG_QUALITY) -> bytes:
    """The picture as JPEG bytes, the only format the stack takes from a page."""
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="JPEG", quality=quality, optimize=False, subsampling=2)
    return buffer.getvalue()


def render_jpeg(template: str, params: dict[str, Any]) -> tuple[bytes, list[str]]:
    image, depicts = render(template, params)
    return encode_jpeg(image), depicts


__all__ = [
    "FONT_PATH",
    "HEIGHT",
    "JPEG_QUALITY",
    "TEMPLATES",
    "TemplateError",
    "WIDTH",
    "encode_jpeg",
    "render",
    "render_jpeg",
]
