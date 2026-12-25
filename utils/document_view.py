# -*- coding: utf-8 -*-
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
"""What a page shows of a Word, Excel, PowerPoint or CSV file, as data it draws itself.

``utils.document_parser`` reads the same files for a model, which wants their
words; this keeps how they are put together: headings, lists and tables of a
document, the cells of a sheet the way their formats have them read. It gives
no markup, and nothing in a file is ever run or fetched. The limits on what is
opened at all (entries, unpacked size, macros, XML entities) are the parser's.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
import zlib
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any
from xml.etree import ElementTree as ET

from utils import document_parser as parser
from utils.document_parser import DocumentParseError

MAX_VIEW_CHARS = 200_000
MAX_VIEW_BLOCKS = 3_000
MAX_VIEW_TABLE_ROWS = 500
MAX_VIEW_TABLE_COLUMNS = 40
MAX_VIEW_SHEETS = 12
# What the programs themselves allow. A file that says more was made to be too much: a few bytes of it would be drawn out
# to any length, before what is shown is counted.
_LEVELS = 9
_MOST_LIST_START = 32_767
_MOST_LEVEL_TEXT = 64
_MOST_STYLE_DEPTH = 20
_MOST_FORMAT = 255
_MOST_POWER = 308

_W = parser._WORD_NS
_S = parser._SPREADSHEET_NS
_FALLBACK = parser._MC_NS + "Fallback"
_MATH_TEXT = "{http://schemas.openxmlformats.org/officeDocument/2006/math}t"
_MAIN_PARTS = {"docx": "word/document.xml", "xlsx": "xl/workbook.xml", "pptx": "ppt/presentation.xml"}


def office_type_of(data: bytes) -> str | None:
    """Return ``docx``, ``xlsx`` or ``pptx`` for a file that is one and may be opened, or None."""
    if not data.startswith(b"PK\x03\x04"):
        return None
    try:
        with parser._open_checked_zip(data, "ooxml") as archive:
            names = set(archive.namelist())
            for kind, part in _MAIN_PARTS.items():
                if part in names:
                    parser._reject_macro_members(archive, part.partition("/")[0] + "/")
                    return kind
    except (DocumentParseError, zipfile.BadZipFile, OSError, ValueError, RuntimeError):
        # (Packed for a version of ZIP that is not read here: NotImplementedError, a RuntimeError.)
        return None
    return None


# -- Word --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Style:
    name: str = ""
    based_on: str = ""
    outline: int | None = None
    num_id: str = ""
    level: int | None = None
    bold: bool | None = None
    italic: bool | None = None


@dataclass(frozen=True)
class _Level:
    start: int = 1
    form: str = "decimal"
    text: str = ""


@dataclass
class _Room:
    """How much more is shown."""

    chars: int = MAX_VIEW_CHARS
    blocks: int = MAX_VIEW_BLOCKS
    over: bool = False

    def take(self, text: str) -> str:
        if len(text) > self.chars:
            text, self.over = text[: self.chars], True
        self.chars -= len(text)
        return text

    def cell(self) -> None:
        """A cell takes room too, also with nothing in it."""
        self.chars = max(self.chars - 1, 0)
        self.over = self.over or not self.chars


@dataclass
class _Lists:
    """The numbering of a document, and how far each of its lists has counted."""

    levels: dict[str, dict[int, _Level]] = field(default_factory=dict)
    counts: dict[str, dict[int, int]] = field(default_factory=dict)

    def marker(self, num_id: str, level: int) -> str:
        """Count one more of a list on that level, and return what stands before it."""
        known = self.levels.get(num_id, {})
        mine = known.get(level, _Level())
        counts = self.counts.setdefault(num_id, {})
        counts[level] = counts.get(level, mine.start - 1) + 1
        for deeper in [each for each in counts if each > level]:
            del counts[deeper]
        if mine.form == "bullet":
            return "•"
        if mine.form == "none":
            return ""

        def number(found: re.Match[str]) -> str:
            at = int(found.group(1)) - 1
            of = known.get(at, _Level())
            return _numeral(counts.get(at, of.start), of.form)

        return re.sub(r"%([1-9])", number, mine.text or f"%{level + 1}.").strip()


_HAN = "零一二三四五六七八九"


def _numeral(value: int, form: str) -> str:
    if form in ("lowerLetter", "upperLetter") and value > 0:
        letters = chr(ord("a") + (value - 1) % 26) * ((value - 1) // 26 + 1) if value <= 780 else str(value)
        return letters if form == "lowerLetter" else letters.upper()
    if form in ("lowerRoman", "upperRoman") and 0 < value < 4000:
        out, left = "", value
        for worth, sign in ((1000, "m"), (900, "cm"), (500, "d"), (400, "cd"), (100, "c"), (90, "xc"), (50, "l"), (40, "xl"), (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i")):
            out += sign * (left // worth)
            left %= worth
        return out if form == "lowerRoman" else out.upper()
    if form.startswith(("chinese", "taiwanese", "japanese", "ideograph")) and 0 < value < 100:
        tens, ones = divmod(value, 10)
        if not tens:
            return _HAN[ones]
        return ("" if tens == 1 else _HAN[tens]) + "十" + (_HAN[ones] if ones else "")
    return f"{value:02d}" if form == "decimalZero" else str(value)


def view_docx(data: bytes) -> dict[str, Any]:
    """Return the body of a Word file as ``{"blocks", "truncated"}``.

    A block is a ``heading`` (with its ``level``), a ``paragraph``, an
    ``item`` of a list (with its ``level``), each with its ``runs`` and what
    numbers it as ``marker``; or a ``table`` with its ``rows``. Pictures,
    notes, headers and footers are left out, and so is what is hidden or was
    deleted with changes tracked.
    """
    with _opened(data, "docx") as archive:
        root = _read(archive, "word/document.xml")
        styles = _word_styles(archive)
        lists = _Lists(_word_lists(archive))
        room = _Room()
        blocks: list[dict[str, Any]] = []
        waiting = _word_blocks(root)
        for element in waiting:
            if room.over or len(blocks) >= room.blocks:
                room.over = True
                break
            if element.tag == _W + "tbl":
                table = _word_table(element, styles, room)
                if table["rows"]:
                    blocks.append(table)
                continue
            block = _word_paragraph(element, styles, lists, room)
            if block is not None:
                blocks.append(block)
        return {"blocks": blocks, "truncated": room.over}


def _opened(data: bytes, kind: str) -> zipfile.ZipFile:
    archive = parser._open_checked_zip(data, kind)
    try:
        parser._require_member(archive, _MAIN_PARTS[kind])
        parser._reject_macro_members(archive, _MAIN_PARTS[kind].partition("/")[0] + "/")
    except Exception:
        archive.close()
        raise
    return archive


def _read(archive: zipfile.ZipFile, name: str) -> ET.Element:
    try:
        return parser._parse_xml(parser._read_xml_member(archive, name))
    except (zipfile.BadZipFile, zlib.error, OSError, NotImplementedError, RuntimeError) as exc:
        # A part that is damaged, or packed in a way that is not read here.
        raise DocumentParseError("invalid_ooxml") from exc


def _read_if_there(archive: zipfile.ZipFile, name: str) -> ET.Element | None:
    return _read(archive, name) if name in archive.namelist() else None


def _word_blocks(root: ET.Element) -> Iterator[ET.Element]:
    """Yield the paragraphs and tables of a document in order, those of text boxes after the paragraph they hang on."""
    stack = [root]
    while stack:
        node = stack.pop()
        if node.tag in _LEFT_OUT:
            continue
        if node.tag == _W + "tbl":
            yield node
            continue
        if node.tag == _W + "p":
            yield node
            stack.extend(reversed(list(_boxed(node))))
            continue
        stack.extend(reversed(node))


_LEFT_OUT = frozenset({_FALLBACK, _W + "del", _W + "moveFrom", _W + "pPr", _W + "rPr"})


def _boxed(paragraph: ET.Element) -> Iterator[ET.Element]:
    """Yield the outermost paragraphs and tables within a paragraph: what stands in its text boxes."""
    stack = list(reversed(paragraph))
    while stack:
        node = stack.pop()
        if node.tag in _LEFT_OUT or (node.tag == _W + "r" and parser._word_run_is_hidden(node)):
            continue
        if node.tag in (_W + "p", _W + "tbl"):
            yield node
            continue
        stack.extend(reversed(node))


def _value(parent: ET.Element | None, tag: str) -> str | None:
    child = None if parent is None else parent.find(_W + tag)
    return None if child is None else child.attrib.get(_W + "val", "")


def _whole(text: str | None) -> int | None:
    try:
        return int(text or "")
    except ValueError:
        return None


def _word_styles(archive: zipfile.ZipFile) -> dict[str, _Style]:
    root = _read_if_there(archive, "word/styles.xml")
    styles: dict[str, _Style] = {}
    for style in () if root is None else root.findall(_W + "style"):
        properties = style.find(_W + "pPr")
        numbered = None if properties is None else properties.find(_W + "numPr")
        styles[style.attrib.get(_W + "styleId", "")] = _Style(
            name=(_value(style, "name") or "").strip().lower(),
            based_on=_value(style, "basedOn") or "",
            outline=_whole(_value(properties, "outlineLvl")),
            num_id=_value(numbered, "numId") or "",
            level=_whole(_value(numbered, "ilvl")),
            bold=_is_on(style.find(_W + "rPr"), "b"),
            italic=_is_on(style.find(_W + "rPr"), "i"),
        )
        if style.attrib.get(_W + "type") == "paragraph" and style.attrib.get(_W + "default") in ("1", "true"):
            # What a paragraph that names none is written in.
            styles[""] = styles[style.attrib.get(_W + "styleId", "")]
    return styles


def _style_line(styles: dict[str, _Style], style_id: str) -> Iterator[_Style]:
    """Yield a style and those it is based on."""
    seen: set[str] = set()
    while style_id in styles and style_id not in seen and len(seen) < _MOST_STYLE_DEPTH:
        seen.add(style_id)
        yield styles[style_id]
        style_id = styles[style_id].based_on
        if not style_id:
            # Based on none: not on the document's own either.
            return


def _word_lists(archive: zipfile.ZipFile) -> dict[str, dict[int, _Level]]:
    root = _read_if_there(archive, "word/numbering.xml")
    if root is None:
        return {}

    def level_of(element: ET.Element) -> _Level:
        start = _whole(_value(element, "start"))
        return _Level(_start(start), _value(element, "numFmt") or "decimal", (_value(element, "lvlText") or "")[:_MOST_LEVEL_TEXT])

    kinds = {
        kind.attrib.get(_W + "abstractNumId", ""): {
            at: level_of(level)
            for level in kind.findall(_W + "lvl")
            if (at := _whole(level.attrib.get(_W + "ilvl"))) is not None and 0 <= at < _LEVELS
        }
        for kind in root.findall(_W + "abstractNum")
    }
    lists: dict[str, dict[int, _Level]] = {}
    for num in root.findall(_W + "num"):
        levels = kinds.get(_value(num, "abstractNumId") or "", {})
        overrides = num.findall(_W + "lvlOverride")
        if overrides:
            # Its own from here on: others go by the same ones.
            levels = dict(levels)
        for override in overrides:
            at, start = _whole(override.attrib.get(_W + "ilvl")), _whole(_value(override, "startOverride"))
            if at is None or not 0 <= at < _LEVELS:
                continue
            own = override.find(_W + "lvl")
            if own is not None:
                levels[at] = level_of(own)
            if start is not None:
                was = levels.get(at, _Level())
                levels[at] = _Level(_start(start), was.form, was.text)
        lists[num.attrib.get(_W + "numId", "")] = levels
    return lists


def _start(told: int | None) -> int:
    return 1 if told is None else min(max(told, 0), _MOST_LIST_START)


def _word_paragraph(
    paragraph: ET.Element, styles: dict[str, _Style], lists: _Lists, room: _Room
) -> dict[str, Any] | None:
    properties = paragraph.find(_W + "pPr")
    line = list(_style_line(styles, _value(properties, "pStyle") or ""))
    numbered = None if properties is None else properties.find(_W + "numPr")
    num_id = _value(numbered, "numId")
    if num_id is None:
        num_id = next((style.num_id for style in line if style.num_id), "")
    level = _whole(_value(numbered, "ilvl"))
    if level is None:
        level = next((style.level for style in line if style.level is not None), 0)
    level = min(max(level, 0), _LEVELS - 1)
    runs = _word_runs(paragraph, styles)
    # ("0" takes a paragraph out of the list its style puts it in. One with nothing in it counts too.)
    marker = lists.marker(num_id, level) if num_id and num_id != "0" else ""
    if not any(run["text"].strip() for run in runs):
        return None
    marker = room.take(marker)
    shown = []
    for run in runs:
        run["text"] = room.take(run["text"])
        if run["text"]:
            shown.append(run)
    if not shown:
        return None
    heading = _heading_level(properties, line)
    block: dict[str, Any] = {"type": "paragraph", "runs": shown}
    if heading:
        block = {"type": "heading", "level": heading, "runs": shown}
    elif num_id and num_id != "0":
        block = {"type": "item", "level": level, "runs": shown}
    if marker:
        block["marker"] = marker
    return block


def _heading_level(properties: ET.Element | None, line: list[_Style]) -> int:
    """Return which heading a paragraph is, 1 to 6, or 0 for one that is none."""
    for style in line:
        if style.name == "title":
            return 1
        found = re.fullmatch(r"heading ([1-9])", style.name)
        if found:
            return min(int(found.group(1)), 6)
    outline = _whole(_value(properties, "outlineLvl"))
    if outline is None:
        outline = next((style.outline for style in line if style.outline is not None), None)
    # (9 is the text's own.)
    return min(outline + 1, 6) if outline is not None and 0 <= outline < 9 else 0


def _word_runs(paragraph: ET.Element, styles: dict[str, _Style]) -> list[dict[str, Any]]:
    """Return the text of a paragraph in pieces that look alike, without that of its text boxes."""
    around = _style_look(styles, _value(paragraph.find(_W + "pPr"), "pStyle") or "")
    pieces: list[tuple[bool, bool, list[str]]] = []
    stack = [(child, False, False) for child in reversed(paragraph)]
    while stack:
        node, bold, italic = stack.pop()
        if node.tag in _LEFT_OUT or node.tag in (_W + "p", _W + "tbl"):
            continue
        if node.tag == _W + "r":
            if parser._word_run_is_hidden(node):
                continue
            look = node.find(_W + "rPr")
            named = _value(look, "rStyle")
            own = _style_look(styles, named) if named else (False, False)
            # Bold words of a style in a paragraph of one that is bold stand out by not being so. What is said of the words themselves goes before both.
            bold, italic = (
                said if (said := _is_on(look, tag)) is not None else outer != inner
                for tag, outer, inner in zip(("b", "i"), around, own, strict=True)
            )
        text = ""
        if node.tag in (_W + "t", _MATH_TEXT):
            text = node.text or ""
        elif node.tag == _W + "tab":
            text = "\t"
        elif node.tag in (_W + "br", _W + "cr"):
            text = "\n"
        elif node.tag == _W + "noBreakHyphen":
            text = "-"
        if text:
            if not pieces or pieces[-1][:2] != (bold, italic):
                pieces.append((bold, italic, []))
            pieces[-1][2].append(text)
        stack.extend((child, bold, italic) for child in reversed(node))
    return [
        {"text": "".join(said), **({"bold": True} if bold else {}), **({"italic": True} if italic else {})}
        for bold, italic, said in pieces
    ]


def _is_on(look: ET.Element | None, tag: str) -> bool | None:
    """Whether something is written that way, or None where nothing is said of it."""
    mark = None if look is None else look.find(_W + tag)
    return None if mark is None else not parser._office_bool_is_false(mark.attrib.get(_W + "val"))


def _style_look(styles: dict[str, _Style], style_id: str) -> tuple[bool, bool]:
    """Return whether a style, with those it is based on, is bold, and whether it is in italics."""
    line = list(_style_line(styles, style_id))
    return (
        next((style.bold for style in line if style.bold is not None), False),
        next((style.italic for style in line if style.italic is not None), False),
    )


def _word_table(table: ET.Element, styles: dict[str, _Style], room: _Room) -> dict[str, Any]:
    rows: list[list[dict[str, Any]]] = []
    for row in _within(table, "tr"):
        if row.find(f"{_W}trPr/{_W}del") is not None:
            # Taken out with changes tracked: that is said of the row, and not of the words in it.
            continue
        if len(rows) >= MAX_VIEW_TABLE_ROWS or room.over:
            room.over = True
            break
        heads = row.find(f"{_W}trPr/{_W}tblHeader") is not None
        cells: list[dict[str, Any]] = []
        for cell in _within(row, "tc"):
            if len(cells) >= MAX_VIEW_TABLE_COLUMNS:
                room.over = True
                break
            properties = cell.find(_W + "tcPr")
            merged = None if properties is None else properties.find(_W + "vMerge")
            said: list[str] = []
            bold = True
            if merged is None or merged.attrib.get(_W + "val") == "restart":
                for paragraph in parser._iter_word_paragraphs(cell):
                    runs = _word_runs(paragraph, styles)
                    text = "".join(run["text"] for run in runs).strip()
                    if text:
                        said.append(text)
                        bold = bold and all(run.get("bold") for run in runs if run["text"].strip())
            shown: dict[str, Any] = {"text": room.take("\n".join(said))}
            if said and (bold or heads):
                shown["bold"] = True
            span = _whole(_value(properties, "gridSpan"))
            if span and span > 1:
                shown["span"] = min(span, MAX_VIEW_TABLE_COLUMNS)
            cells.append(shown)
            room.cell()
            if room.over:
                break
        if cells:
            rows.append(cells)
    return {"type": "table", "rows": rows}


def _within(parent: ET.Element, tag: str) -> Iterator[ET.Element]:
    """Yield the rows of a table or the cells of a row, also those a content control or a tracked change holds."""
    stack = list(reversed(parent))
    while stack:
        node = stack.pop()
        if node.tag == _W + tag:
            yield node
        elif node.tag not in _LEFT_OUT and node.tag not in (_W + "tc", _W + "p", _W + "tbl"):
            stack.extend(reversed(node))


# -- Excel and CSV -----------------------------------------------------------------------------------

# The formats a cell names by number only. Of 5 to 8 and 41 to 44, which money it is goes by the country of the Excel
# that shows them, and a file that means one of them in particular has it written out: here it is left unsaid.
_BUILTIN_FORMATS = {
    **dict.fromkeys((5, 6), "#,##0;-#,##0"), **dict.fromkeys((7, 8), "#,##0.00;-#,##0.00"),
    1: "0", 2: "0.00", 3: "#,##0", 4: "#,##0.00", 9: "0%", 10: "0.00%", 11: "0.00E+00",
    18: "h:mm", 19: "h:mm:ss", 20: "h:mm", 21: "h:mm:ss", 22: "yyyy-mm-dd h:mm",
    **dict.fromkeys((37, 38), "#,##0;(#,##0)"), **dict.fromkeys((39, 40), "#,##0.00;(#,##0.00)"),
    **dict.fromkeys((41, 42), '#,##0;(#,##0);"-"'), **dict.fromkeys((43, 44), '#,##0.00;(#,##0.00);"-"'), 45: "mm:ss", 46: "[h]:mm:ss", 47: "mm:ss", 48: "0.00E+00",
    **dict.fromkeys((14, 15, 16, 17, *range(27, 32), 36, *range(50, 59)), "yyyy-mm-dd"),
    **dict.fromkeys(range(32, 36), "h:mm"),
}
_NUMBER_RE = re.compile(r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?")

Cell = str | dict[str, Any]


def view_xlsx(data: bytes) -> dict[str, Any]:
    """Return the sheets of an Excel file as ``{"sheets", "truncated"}``, without those that are hidden.

    A sheet has its ``name``, its ``rows`` and whether there is more of it
    (``truncated``). A cell is the text it reads as, or ``{"text", "number",
    "bold"}`` where it is a number or is written in bold. What a formula came
    to is what was saved with it. A sheet that is too large to be read has no
    rows and ``large``; where all of them are, that is raised.
    """
    with _opened(data, "xlsx") as archive:
        book = _read(archive, "xl/workbook.xml")
        properties = book.find(_S + "workbookPr")
        since_1904 = properties is not None and str(properties.attrib.get("date1904", "")).casefold() in {"1", "true"}
        words = _shared_words(archive)
        looks = _cell_looks(archive)
        sheets = parser._read_xlsx_sheets(archive)
        shown = []
        for sheet in sheets[:MAX_VIEW_SHEETS]:
            try:
                rows = _sheet_rows(archive, sheet["path"], words, looks, since_1904)
            except DocumentParseError as exc:
                if exc.code != "xml_member_too_large":
                    raise
                # The others can be seen all the same.
                rows = {"rows": [], "truncated": True, "large": True}
            shown.append({"name": sheet["name"], **rows})
        if shown and all(sheet.get("large") for sheet in shown):
            raise DocumentParseError("xml_member_too_large")
        return {"sheets": shown, "truncated": len(sheets) > MAX_VIEW_SHEETS}


def _shared_words(archive: zipfile.ZipFile) -> list[str]:
    root = _read_if_there(archive, "xl/sharedStrings.xml")
    return [] if root is None else [_rich_text(item) for item in root.findall(_S + "si")]


def _rich_text(item: ET.Element) -> str:
    """Return the text of a string that may be in pieces, without how it is read aloud (``rPh``)."""
    pieces = [item, *item.findall(_S + "r")]
    return "".join(found.text or "" for piece in pieces if (found := piece.find(_S + "t")) is not None)


def _cell_looks(archive: zipfile.ZipFile) -> list[tuple[str, bool]]:
    """Return how the cells of each style are written: the format of their numbers, and whether they are bold."""
    root = _read_if_there(archive, "xl/styles.xml")
    if root is None:
        return []
    own = {
        _whole(each.attrib.get("numFmtId")): each.attrib.get("formatCode", "")
        for each in root.findall(f"{_S}numFmts/{_S}numFmt")
    }
    bold = [
        (mark := font.find(_S + "b")) is not None and not parser._office_bool_is_false(mark.attrib.get("val"))
        for font in root.findall(f"{_S}fonts/{_S}font")
    ]
    looks = []
    for each in root.findall(f"{_S}cellXfs/{_S}xf"):
        form, font = _whole(each.attrib.get("numFmtId")) or 0, _whole(each.attrib.get("fontId")) or 0
        looks.append((own.get(form) or _BUILTIN_FORMATS.get(form, ""), 0 <= font < len(bold) and bold[font]))
    return looks


def _sheet_rows(
    archive: zipfile.ZipFile, path: str, words: list[str], looks: list[tuple[str, bool]], since_1904: bool
) -> dict[str, Any]:
    root = _read_if_there(archive, path)
    rows: list[list[Cell]] = []
    over = False
    room = _Room()
    if root is None:
        return {"rows": rows, "truncated": over}
    places = _places(found for column in root.findall(f"{_S}cols/{_S}col") if (found := parser._xlsx_hidden_column_range(column)))
    for row in root.findall(f"{_S}sheetData/{_S}row"):
        if str(row.attrib.get("hidden", "")).casefold() in {"1", "true"}:
            continue
        cells: dict[int, Cell] = {}
        at = -1
        for element in row.findall(_S + "c"):
            told = parser._xlsx_cell_column_index(element.attrib.get("r", ""))
            at = at + 1 if told is None else told
            shown_at = places[at] if at < len(places) else MAX_VIEW_TABLE_COLUMNS
            if shown_at is None:
                continue
            if shown_at >= MAX_VIEW_TABLE_COLUMNS:
                # Not shown, only looked at for whether there is something: it takes no room from what is.
                over = over or _cell_of(element, words, looks, since_1904, _Room(chars=1)) != ""
                continue
            cell = _cell_of(element, words, looks, since_1904, room)
            if cell != "":
                cells[shown_at] = cell
        if not cells:
            continue
        if len(rows) >= MAX_VIEW_TABLE_ROWS:
            over = True
            break
        rows.append([cells.get(column, "") for column in range(max(cells) + 1)])
        if room.over:
            # The room ran out in this one: what of it had room is shown.
            break
    return {"rows": rows, "truncated": over or room.over}


def _places(hidden: Iterable[tuple[int, int]]) -> list[int | None]:
    """Return at which place each column of a sheet is shown, None for one that is hidden: what is hidden takes no room."""
    edges = [0] * (parser.MAX_XLSX_COLUMNS + 1)
    for start, end in hidden:
        edges[start] += 1
        edges[end + 1] -= 1
    places: list[int | None] = []
    depth = shown = 0
    for edge in edges[:-1]:
        depth += edge
        places.append(None if depth else shown)
        shown += not depth
    return places


def _cell_of(
    element: ET.Element, words: list[str], looks: list[tuple[str, bool]], since_1904: bool, room: _Room
) -> Cell:
    kind = element.attrib.get("t", "n")
    raw = parser._child_text(element, _S + "v").strip()
    style = _whole(element.attrib.get("s")) or 0
    form, bold = looks[style] if 0 <= style < len(looks) else ("", False)
    number = False
    if kind == "s":
        at = _whole(raw)
        text = words[at] if at is not None and 0 <= at < len(words) else ""
    elif kind == "inlineStr":
        inline = element.find(_S + "is")
        text = "" if inline is None else _rich_text(inline)
    elif kind == "b":
        text = "TRUE" if raw == "1" else "FALSE"
    elif kind in ("str", "e", "d"):
        text = raw
    else:
        text, number = number_text(raw, form, since_1904=since_1904), bool(raw)
        if not raw and (formula := parser._child_text(element, _S + "f")):
            # Written by a program that did not work it out: nothing came of it yet.
            text = "=" + formula.strip()
    text = room.take(text)
    if not text or not (number or bold):
        return text
    return {"text": text, **({"number": True} if number else {}), **({"bold": True} if bold else {})}


_FORMAT_PIECE_RE = re.compile(r'"([^"]*)"|\\(.)|_.|\*.|\[\$([^\]-]*)[^\]]*\]|(\[[^\]]*\])|(E[+-])|(.)', re.IGNORECASE | re.DOTALL)


def number_text(raw: str, form: str, *, since_1904: bool = False) -> str:
    """Return a number the way its cell's format has it read: with its places, as a share, or as the day it is.

    A date is told as ``2026-12-18``, however it is laid out in the file. A
    format that is not known here leaves the number as it is.
    """
    try:
        value = Decimal(raw)
        if not value.is_finite():
            return raw
    except InvalidOperation:
        return raw
    if value and abs(value.adjusted()) > _MOST_POWER:
        return raw
    sections = _sections_of(form if len(form) <= _MOST_FORMAT else "")
    first = sections[0]
    if not first.strip() or "general" in first.lower() or "@" in first:
        return _plain_number(value, raw)
    if any(re.match(r"\[[<>=]", piece[3]) for section in sections for piece in _FORMAT_PIECE_RE.findall(section)):
        # Which section is meant goes by conditions of its own.
        return _plain_number(value, raw)
    signs = _signs_of(first)
    if signs:
        return _moment(value, first, signs, since_1904) or _plain_number(value, raw)
    try:
        if value < 0 and len(sections) > 1 and sections[1].strip():
            sign, laid = "", _laid_out(-value, sections[1])
        elif value == 0 and len(sections) > 2:
            sign, laid = "", _laid_out(value, sections[2])
        else:
            sign, laid = "-" if value < 0 else "", _laid_out(abs(value), first)
    except InvalidOperation:
        # More places than are reckoned with here: all there are of it, rather than fewer than were asked for.
        return raw
    return _plain_number(value, raw) if laid is None else sign + laid


def _sections_of(form: str) -> list[str]:
    """Split a format at its semicolons, not at those within quotes."""
    parts, quoted, escaped = [""], False, False
    for char in form:
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == '"':
            quoted = not quoted
        elif char == ";" and not quoted:
            parts.append("")
            continue
        parts[-1] += char
    return parts


def _signs_of(section: str) -> set[str]:
    """Return which signs of a date or a time are in a format."""
    signs: set[str] = set()
    plain = re.sub(r"am/pm|a/p|上午/下午", "", section, flags=re.IGNORECASE)
    for _quoted, _escaped, _symbol, bracket, power, char in _FORMAT_PIECE_RE.findall(plain):
        if re.fullmatch(r"\[[hms]+\]", bracket.lower()):
            signs.add(bracket[1].lower())
        elif not power and char.lower() in "ymdhs" and char:
            signs.add(char.lower())
    return signs


def _moment(value: Decimal, section: str, signs: set[str], since_1904: bool) -> str:
    """Return the day or the time a number stands for, or nothing for one that stands for none."""
    if not 0 <= value < 2_958_465:
        return ""
    seconds = int((value * 86_400).to_integral_value(rounding=ROUND_HALF_UP))
    if elapsed := re.search(r"\[([hms])\1*\]", section.lower()):
        # How long it took, all of it counted in what stands in brackets.
        if elapsed[1] == "s":
            return str(seconds)
        clock = str(seconds // 60)
        if elapsed[1] == "h":
            clock = str(seconds // 3600) + (f":{seconds // 60 % 60:02d}" if signs & set("ms") else "")
        return clock + (f":{seconds % 60:02d}" if "s" in signs else "")
    # Excel has a 29 February 1900 that never was: what is before it counts from a day later.
    start = datetime(1904, 1, 1) if since_1904 else datetime(1899, 12, 31 if value < 60 else 30)
    try:
        at = start + timedelta(seconds=seconds)
    except OverflowError:
        return ""
    timed = bool(signs & set("hs"))
    dated = bool(signs & set("yd")) or not timed
    said = []
    if dated:
        year, month, day = "y" in signs, "m" in signs, "d" in signs
        said.append(at.strftime("%Y-%m") if year and month and not day else f"{at.year}" if year and not month else at.strftime("%m-%d") if month and day and not year else at.strftime("%Y-%m-%d"))
    if timed:
        said.append(at.strftime("%H:%M:%S" if "s" in signs else "%H:%M"))
    return " ".join(said)


def _plain_number(value: Decimal, raw: str) -> str:
    """Return a number as a cell without a format shows it: no traces of how it was worked out."""
    if value == value.to_integral_value() and abs(value) < Decimal(10) ** 15:
        return str(int(value))
    size = abs(value)
    if size >= Decimal(10) ** 15 or size < Decimal("0.00001"):
        return raw
    whole = len(str(int(size)))
    text = f"{round(value, max(10 - whole, 0)):f}"
    # (Only after the point: the noughts before it are the number's own.)
    return text.rstrip("0").rstrip(".") if "." in text else text


def _power_of_ten(value: Decimal, section: str, places: int) -> str:
    """Return a number, which is not below 0, as ``1.23E+04``, with the places and the figures of the power its format has."""
    sign, figures = re.search(r"E([+-])([0#?]*)", section, re.IGNORECASE).groups()
    power = value.adjusted() if value else 0
    places_of = Decimal(1).scaleb(-places)
    first = value.scaleb(-power).quantize(places_of, rounding=ROUND_HALF_UP)
    if first >= 10:
        power, first = power + 1, (first / 10).quantize(places_of, rounding=ROUND_HALF_UP)
    before = "-" if power < 0 else "+" if sign == "+" else ""
    return f"{first:f}E{before}{abs(power):0{max(figures.count('0'), 1)}d}"


def _laid_out(value: Decimal, section: str) -> str | None:
    """Return a number, which is not below 0, laid out as one section of a format has it, or None where that is not done here.

    Not done are fractions, and figures with words between them (``0000-00-00``).
    """
    before, after, pattern, percent, powered = "", "", "", 0, False
    for quoted, escaped, symbol, _bracket, power, char in _FORMAT_PIECE_RE.findall(section):
        if power:
            powered = True
            continue
        if char == "/" and not powered:
            # A fraction.
            return None
        if char and char in "0#?.,":
            if after or (powered and char in ".,"):
                return None
            if not powered:
                pattern += char
            continue
        percent += char == "%"
        text = quoted or escaped or symbol or char
        if pattern:
            after += text
        else:
            before += text
    if not pattern.strip(",."):
        return (before + after).strip()
    value *= Decimal(100) ** percent
    if powered:
        places = len(pattern.partition(".")[2])
        return f"{before}{_power_of_ten(value, section, places)}{after}".strip() if places <= 20 else None
    whole, _, places = pattern.partition(".")
    stripped = whole.rstrip(",")
    value /= Decimal(1000) ** (len(whole) - len(stripped) + places.count(","))
    places = places.replace(",", "")
    text = f"{value.quantize(Decimal(1).scaleb(-len(places)), rounding=ROUND_HALF_UP):f}"
    number, _, rest = text.partition(".")
    while rest and places[len(rest) - 1] != "0" and rest.endswith("0"):
        rest = rest[:-1]
    number = number.zfill(stripped.count("0"))
    if number == "0" and "0" not in stripped:
        number = ""
    if "," in stripped:
        number = re.sub(r"(?<=\d)(?=(\d{3})+$)", ",", number)
    return f"{before}{number}{'.' if rest else ''}{rest}{after}".strip()


_IN_QUOTES_RE = re.compile(r'(?:^|(?<=[,;\t]))"(?:[^"]|"")*"(?=[,;\t\r]|$)', re.MULTILINE)


def _has_values(text: str, sign: str) -> bool:
    try:
        return any(value.strip() for row in csv.reader(io.StringIO(text, newline=""), delimiter=sign) for value in row)
    except csv.Error:
        return True


def _between(text: str) -> str:
    """Return what stands between the values of a table written as text.

    A tab that parts every one of its first lines is that. So is a semicolon,
    where the commas are not what does: those that stand for the point of a
    number (``8,5``) are not counted, and what is left of them does not part
    every line. Else it is what has those lines come out alike, in the most
    columns. What stands in a value in quotes is no such sign, whichever it is.
    """
    for sign in (",", ";", "\t"):
        if not text.strip(f'{sign}" \r\n') and not _has_values(text, sign):
            # There is nothing in all of it but this one and empty quotes. By another they would be read as values.
            return sign
    # (One with nothing in it stays that: a line of such has nothing to tell.)
    head = _IN_QUOTES_RE.sub(lambda found: "x" if found[0][1:-1].strip() else "", text[:16_384])

    def widths_by(sign: str, head: str = head) -> list[int]:
        widths: list[int] = []
        try:
            for row in csv.reader(io.StringIO(head, newline=""), delimiter=sign):
                if any(value.strip() for value in row):
                    widths.append(len(row))
                if len(widths) == 6:
                    break
        except csv.Error:
            # (Cut off in the middle of a value: what was read is what is gone by.)
            pass
        # (The last line may be cut off as well.)
        return widths[:-1] if len(widths) > 1 and len(text) > 16_384 else widths

    def parts_all(widths: list[int]) -> bool:
        return bool(widths) and min(widths) > 1

    def comes_out(sign: str) -> tuple[int, int]:
        found = widths[sign]
        return (found[0] if len(set(found)) == 1 and found[0] > 1 else 0, found[0] if found else 0)

    widths = {sign: widths_by(sign) for sign in (",", ";", "\t")}
    if parts_all(widths["\t"]):
        return "\t"
    if parts_all(widths[";"]) and not parts_all(widths_by(",", re.sub(r"(?<=\d),(?=\d)", ".", head))):
        return ";"
    return max(widths, key=comes_out)


def view_table(text: str, *, tabs: bool = False) -> dict[str, Any]:
    """Return a table written as text as ``view_xlsx`` returns a file with one sheet that has no name."""
    between = "\t" if tabs else _between(text)
    rows: list[list[Cell]] = []
    over = False
    room = _Room()
    try:
        for row in csv.reader(io.StringIO(text, newline=""), delimiter=between):
            if not any(value.strip() for value in row):
                continue
            if len(rows) >= MAX_VIEW_TABLE_ROWS or room.over:
                over = True
                break
            over = over or len(row) > MAX_VIEW_TABLE_COLUMNS
            cells: list[Cell] = []
            for value in row[:MAX_VIEW_TABLE_COLUMNS]:
                shown = room.take(value.strip())
                cells.append({"text": shown, "number": True} if _NUMBER_RE.fullmatch(shown) else shown)
            rows.append(cells)
    except csv.Error:
        # A field longer than any is: what was read up to there is shown.
        over = True
    return {"sheets": [{"name": "", "rows": rows, "truncated": over or room.over}], "truncated": False}


# -- PowerPoint --------------------------------------------------------------------------------------


def view_pptx(data: bytes) -> dict[str, Any]:
    """Return what is written on the slides of a PowerPoint file as ``{"slides", "truncated"}``, without those that are hidden."""
    with _opened(data, "pptx") as archive:
        most = parser.MAX_PPTX_SLIDES
        names = parser._filter_visible_pptx_slide_names(archive, parser._read_pptx_slide_names(archive), limit=most + 1)
        room = _Room()
        slides: list[dict[str, Any]] = []
        for number, name in enumerate(names[:most], start=1):
            said = parser._extract_drawing_text(parser._read_xml_member(archive, name))
            lines = [line for line in room.take(said).splitlines() if line.strip()]
            slides.append({"number": number, "lines": lines})
            if room.over:
                break
        return {"slides": slides, "truncated": room.over or len(names) > most}
