"""What a page is shown of a Word, Excel, PowerPoint or CSV file (``utils.document_view``)."""

from __future__ import annotations

import functools
import io
import zipfile

import pytest

from utils import document_view as view
from utils.document_parser import DocumentParseError

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
S = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
R = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
REL = 'xmlns="http://schemas.openxmlformats.org/package/2006/relationships"'
TYPES = '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>'


def packed(members: dict[str, str | bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, value in {"[Content_Types].xml": TYPES, **members}.items():
            archive.writestr(name, value.encode("utf-8") if isinstance(value, str) else value)
    return buffer.getvalue()


def docx(body: str, **members: str) -> bytes:
    parts = {f"word/{name}.xml": value for name, value in members.items()}
    return packed({"word/document.xml": f"<w:document {W}><w:body>{body}</w:body></w:document>", **parts})


def xlsx(sheets: dict[str, str], *, styles: str = "", shared: str = "", book: str = "") -> bytes:
    listed = "".join(f'<sheet name="{name}" sheetId="{at}" r:id="rId{at}"/>' for at, name in enumerate(sheets, start=1))
    related = "".join(f'<Relationship Id="rId{at}" Target="worksheets/sheet{at}.xml"/>' for at in range(1, len(sheets) + 1))
    members = {
        "xl/workbook.xml": f"<workbook {S} {R}>{book}<sheets>{listed}</sheets></workbook>",
        "xl/_rels/workbook.xml.rels": f"<Relationships {REL}>{related}</Relationships>",
        **{f"xl/worksheets/sheet{at}.xml": f"<worksheet {S}>{rows}</worksheet>" for at, rows in enumerate(sheets.values(), start=1)},
    }
    if styles:
        members["xl/styles.xml"] = f"<styleSheet {S}>{styles}</styleSheet>"
    if shared:
        members["xl/sharedStrings.xml"] = f"<sst {S}>{shared}</sst>"
    return packed(members)


def said(block: dict) -> str:
    return "".join(run["text"] for run in block["runs"])


def p(text: str, properties: str = "", look: str = "") -> str:
    return f'<w:p><w:pPr>{properties}</w:pPr><w:r><w:rPr>{look}</w:rPr><w:t xml:space="preserve">{text}</w:t></w:r></w:p>'


STYLES = (
    f'<w:styles {W}>'
    '<w:style w:styleId="T"><w:name w:val="Title"/></w:style>'
    '<w:style w:styleId="1"><w:name w:val="heading 1"/></w:style>'
    '<w:style w:styleId="Mine"><w:name w:val="My heading"/><w:basedOn w:val="H2"/></w:style>'
    '<w:style w:styleId="H2"><w:name w:val="heading 2"/></w:style>'
    '<w:style w:styleId="Loop"><w:name w:val="a"/><w:basedOn w:val="Loop2"/></w:style>'
    '<w:style w:styleId="Loop2"><w:name w:val="b"/><w:basedOn w:val="Loop"/></w:style>'
    '<w:style w:styleId="LB"><w:name w:val="List Bullet"/><w:pPr><w:numPr><w:numId w:val="1"/></w:numPr></w:pPr></w:style>'
    '</w:styles>'
)
NUMBERING = (
    f'<w:numbering {W}>'
    '<w:abstractNum w:abstractNumId="0"><w:lvl w:ilvl="0"><w:numFmt w:val="bullet"/><w:lvlText w:val="&#xF0B7;"/></w:lvl></w:abstractNum>'
    '<w:abstractNum w:abstractNumId="1">'
    '<w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="decimal"/><w:lvlText w:val="%1."/></w:lvl>'
    '<w:lvl w:ilvl="1"><w:start w:val="1"/><w:numFmt w:val="decimal"/><w:lvlText w:val="%1.%2"/></w:lvl></w:abstractNum>'
    '<w:abstractNum w:abstractNumId="2"><w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="chineseCountingThousand"/><w:lvlText w:val="第%1条"/></w:lvl></w:abstractNum>'
    '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>'
    '<w:num w:numId="2"><w:abstractNumId w:val="1"/></w:num>'
    '<w:num w:numId="3"><w:abstractNumId w:val="2"/><w:lvlOverride w:ilvl="0"><w:startOverride w:val="10"/></w:lvlOverride></w:num>'
    '</w:numbering>'
)


def of_list(num: int, level: int = 0) -> str:
    return f'<w:numPr><w:ilvl w:val="{level}"/><w:numId w:val="{num}"/></w:numPr>'


def test_a_document_keeps_its_headings_its_lists_and_what_is_bold():
    body = (
        p("Moving", '<w:pStyle w:val="T"/>') + p("Rooms", '<w:pStyle w:val="1"/>') + p("Kitchen", '<w:pStyle w:val="Mine"/>')
        + p("By its outline", '<w:outlineLvl w:val="2"/>') + p("Plain", '<w:pStyle w:val="Loop"/>')
        + p("pots", '<w:pStyle w:val="LB"/>') + p("not in it", '<w:pStyle w:val="LB"/><w:numPr><w:numId w:val="0"/></w:numPr>')
        + "<w:p><w:r><w:t>Mind </w:t></w:r><w:r><w:rPr><w:b/></w:rPr><w:t>the </w:t></w:r><w:r><w:rPr><w:b/></w:rPr><w:t>glass</w:t></w:r>"
        '<w:r><w:rPr><w:b w:val="0"/><w:i/></w:rPr><w:t>, please</w:t></w:r></w:p>'
    )
    found = view.view_docx(docx(body, styles=STYLES, numbering=NUMBERING))
    assert found["truncated"] is False
    assert [(block["type"], block.get("level"), block.get("marker"), said(block)) for block in found["blocks"]] == [
        ("heading", 1, None, "Moving"), ("heading", 1, None, "Rooms"), ("heading", 2, None, "Kitchen"),
        ("heading", 3, None, "By its outline"), ("paragraph", None, None, "Plain"),
        ("item", 0, "•", "pots"), ("paragraph", None, None, "not in it"), ("paragraph", None, None, "Mind the glass, please"),
    ]
    assert found["blocks"][-1]["runs"] == [{"text": "Mind "}, {"text": "the glass", "bold": True}, {"text": ", please", "italic": True}]


def test_what_a_style_has_in_bold_or_italics_is_so_and_what_is_said_of_the_words_goes_before_it():
    styles = (
        f'<w:styles {W}><w:style w:type="paragraph" w:default="1" w:styleId="N"><w:name w:val="Normal"/><w:rPr><w:i/></w:rPr></w:style>'
        '<w:style w:type="character" w:styleId="Strong"><w:name w:val="Strong"/><w:rPr><w:b/></w:rPr></w:style>'
        '<w:style w:type="character" w:styleId="Mine"><w:name w:val="Mine"/><w:basedOn w:val="Strong"/><w:rPr><w:i/></w:rPr></w:style>'
        '<w:style w:type="paragraph" w:styleId="Loud"><w:name w:val="Loud"/><w:rPr><w:b/></w:rPr></w:style></w:styles>'
    )

    def look(paragraph: str, words: str) -> tuple[bool, bool]:
        [block] = view.view_docx(docx(p("x", f'<w:pStyle w:val="{paragraph}"/>' if paragraph else "", words), styles=styles))["blocks"]
        return block["runs"][0].get("bold", False), block["runs"][0].get("italic", False)

    def named(style: str) -> str:
        return f'<w:rStyle w:val="{style}"/>'

    assert look("Loud", "") == (True, False)
    # Of a paragraph that names no style: the document's own.
    assert look("", "") == (False, True)
    assert look("", named("Strong")) == (True, True)
    assert look("", named("Mine")) == (True, False)
    # Words of a bold style stand out in a bold paragraph by not being so.
    assert look("Loud", named("Strong")) == (False, False)
    assert look("Loud", named("Strong") + "<w:b/>") == (True, False)
    assert look("Loud", '<w:b w:val="0"/>') == (False, False)
    cell = f'<w:tbl><w:tr><w:tc>{p("Head", look=named("Strong"))}</w:tc></w:tr></w:tbl>'
    assert view.view_docx(docx(cell, styles=styles))["blocks"][0]["rows"] == [[{"text": "Head", "bold": True}]]


def test_a_numbered_list_counts_as_word_does():
    body = (
        p("a", of_list(2)) + p("b", of_list(2)) + p("b1", of_list(2, 1)) + p("b2", of_list(2, 1)) + p("c", of_list(2)) + p("c1", of_list(2, 1))
        + p("ten", of_list(3)) + p("", of_list(3)) + p("twelve", of_list(3))
    )
    found = view.view_docx(docx(body, numbering=NUMBERING))
    assert [block["marker"] for block in found["blocks"]] == ["1.", "2.", "2.1", "2.2", "3.", "3.1", "第十条", "第十二条"]


@pytest.mark.parametrize(("value", "form", "reads"), [
    (1, "lowerLetter", "a"), (28, "upperLetter", "BB"), (1994, "upperRoman", "MCMXCIV"), (4, "lowerRoman", "iv"),
    (3, "decimalZero", "03"), (20, "chineseCounting", "二十"), (35, "ideographTraditional", "三十五"), (120, "chineseCounting", "120"), (7, "who knows", "7"),
])
def test_what_numbers_a_list(value, form, reads):
    assert view._numeral(value, form) == reads


def test_a_few_bytes_are_not_drawn_out_to_any_length():
    def numbered(start: str, form: str, text: str) -> bytes:
        numbering = (
            f'<w:numbering {W}><w:abstractNum w:abstractNumId="0"><w:lvl w:ilvl="0"><w:start w:val="{start}"/><w:numFmt w:val="{form}"/>'
            f'<w:lvlText w:val="{text}"/></w:lvl></w:abstractNum><w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num></w:numbering>'
        )
        return docx(p("x", of_list(1)) + p("y", of_list(1)), numbering=numbering)

    for start in ("10000000000", "9" * 4_000, "9" * 9_000, "-5"):
        for form in ("lowerLetter", "upperRoman", "decimal", "chineseCounting"):
            for block in view.view_docx(numbered(start, form, "%1."))["blocks"]:
                assert len(block["marker"]) < 40
    [first, _second] = view.view_docx(numbered("1", "decimal", "%1" * 100_000))["blocks"]
    assert len(first["marker"]) <= 64
    # Levels no list has, and lists by the thousand that all go by the same ones.
    levels = "".join(f'<w:lvl w:ilvl="{at}"/>' for at in range(-1, 300))
    nums = "".join(f'<w:num w:numId="{at}"><w:abstractNumId w:val="0"/></w:num>' for at in range(300))
    own = '<w:num w:numId="own"><w:abstractNumId w:val="0"/><w:lvlOverride w:ilvl="0"><w:startOverride w:val="7"/></w:lvlOverride><w:lvlOverride w:ilvl="99"><w:startOverride w:val="7"/></w:lvlOverride></w:num>'
    numbering = f'<w:numbering {W}><w:abstractNum w:abstractNumId="0">{levels}</w:abstractNum>{nums}{own}</w:numbering>'
    lists = view._word_lists(zipfile.ZipFile(io.BytesIO(docx("", numbering=numbering))))
    assert len({id(each) for number, each in lists.items() if number != "own"}) == 1
    assert [sorted(lists[number]) for number in ("0", "own")] == [list(range(9))] * 2
    assert (lists["0"][0].start, lists["own"][0].start) == (1, 7)
    # Styles that go on and on: a paragraph does not go through all of them.
    chain = "".join(f'<w:style w:styleId="s{at}"><w:name w:val="n{at}"/><w:basedOn w:val="s{at + 1}"/></w:style>' for at in range(300))
    styles = view._word_styles(zipfile.ZipFile(io.BytesIO(docx("", styles=f"<w:styles {W}>{chain}</w:styles>"))))
    assert len(list(view._style_line(styles, "s0"))) == 20


def test_a_long_first_line_of_a_sheet_is_shown_as_far_as_there_is_room(monkeypatch):
    monkeypatch.setattr(view, "_Room", functools.partial(view._Room, chars=5))
    row = "<row>" + "".join(f'<c r="{column}1" t="inlineStr"><is><t>abc</t></is></c>' for column in "ABC") + "</row>"
    [sheet] = view.view_xlsx(xlsx({"a": f"<sheetData>{row}{row}</sheetData>"}))["sheets"]
    assert (sheet["rows"], sheet["truncated"]) == ([["abc", "ab"]], True)


def test_cells_with_nothing_in_them_take_room_too(monkeypatch):
    monkeypatch.setattr(view, "_Room", functools.partial(view._Room, chars=10))
    row = "<w:tr>" + "<w:tc><w:p/></w:tc>" * 4 + "</w:tr>"
    found = view.view_docx(docx(f"<w:tbl>{row * 9}</w:tbl>" * 5))
    assert (sum(len(cells) for block in found["blocks"] for cells in block["rows"]), found["truncated"]) == (10, True)


@pytest.mark.parametrize(("raw", "form"), [
    ("5", "0" * 100_000), ("5", '"' + "x" * 100_000 + '"0'), ("5", "0.0E+" + "0" * 100_000), ("5", "0." + "0" * 240), ("5", "0." + "0" * 200 + "E+00"),
    ("1e999999", "0%"), ("1e-999999", "0.0E+00"), ("1e999999999999", "0"), ("9" * 5_000, "#,##0.00"), ("1e300", "0.00"), ("1e300", "yyyy-mm-dd"),
])
def test_no_format_makes_much_of_a_number_or_fails_on_it(raw, form):
    assert len(view.number_text(raw, form)) <= max(len(raw), 320)


def test_a_table_of_a_document_has_its_cells_and_no_word_twice():
    def tc(text: str, properties: str = "", look: str = "") -> str:
        return f"<w:tc><w:tcPr>{properties}</w:tcPr>{p(text, look=look)}</w:tc>"

    table = (
        "<w:tbl><w:tr>" + tc("Room", look="<w:b/>") + tc("Boxes", '<w:gridSpan w:val="2"/>') + "</w:tr>"
        "<w:tr>" + tc("Hall", '<w:vMerge w:val="restart"/>') + tc("14") + tc("3") + "</w:tr>"
        "<w:tr>" + tc("hidden by the merge", "<w:vMerge/>") + tc("2") + "<w:sdt><w:sdtContent>" + tc("held") + "</w:sdtContent></w:sdt></w:tr></w:tbl>"
    )
    found = view.view_docx(docx(p("before") + table + p("after")))
    assert [block["type"] for block in found["blocks"]] == ["paragraph", "table", "paragraph"]
    gone = "<w:tbl><w:tr><w:trPr><w:del w:id=\"1\"/></w:trPr>" + tc("taken out") + "</w:tr><w:tr><w:trPr><w:ins w:id=\"2\"/></w:trPr>" + tc("put in") + "</w:tr></w:tbl>"
    assert view.view_docx(docx(gone))["blocks"][0]["rows"] == [[{"text": "put in"}]]
    assert found["blocks"][1]["rows"] == [
        [{"text": "Room", "bold": True}, {"text": "Boxes", "span": 2}],
        [{"text": "Hall"}, {"text": "14"}, {"text": "3"}],
        [{"text": ""}, {"text": "2"}, {"text": "held"}],
    ]


def test_what_is_hidden_or_was_deleted_is_not_shown_and_a_text_box_is_once():
    body = (
        p("seen") + p("secret", look="<w:vanish/>")
        + '<w:p><w:del w:id="1"><w:r><w:t>gone</w:t></w:r></w:del><w:ins w:id="2"><w:r><w:t>new</w:t></w:r></w:ins></w:p>'
        + "<w:p><w:r><w:t>beside</w:t></w:r><w:r><w:pict><w:txbxContent>" + p("in a box") + "</w:txbxContent></w:pict></w:r></w:p>"
        + "<w:sdt><w:sdtContent>" + p("held") + "</w:sdtContent></w:sdt>"
    )
    found = view.view_docx(docx(body))
    assert [said(block) for block in found["blocks"]] == ["seen", "new", "beside", "in a box", "held"]


def test_a_document_that_goes_on_and_on_says_so(monkeypatch):
    monkeypatch.setattr(view, "_Room", functools.partial(view._Room, chars=10, blocks=3))
    assert view.view_docx(docx(p("123456") + p("789012") + p("never")))["truncated"] is True
    found = view.view_docx(docx("".join(p(str(at)) for at in range(9))))
    assert (len(found["blocks"]), found["truncated"]) == (3, True)


FORMS = {
    # number, format, what the cell reads as
    ("1280", "#,##0.00"): "1,280.00", ("0.3", "0%"): "30%", ("0.12345", "0.00%"): "12.35%", ("7", "000"): "007",
    ("-5", "#,##0.00;(#,##0.00)"): "(5.00)", ("-5", "0.0"): "-5.0", ("0", '0;-0;"-"'): "-", ("1234567", "#,##0,"): "1,235",
    ("1280.5", '"¥"#,##0.0"元"'): "¥1,280.5元", ("99", "[$¥-804]#,##0"): "¥99", ("3.10", "0.##"): "3.1", ("3", "0.##"): "3",
    ("0.5", "#.00"): ".50", ("2", "[Red]0"): "2", ("12", "_(* #,##0_)"): "12", ("12000", "0.00E+00"): "1.20E+04", ("12345.6789", "0.00000E+00"): "1.23457E+04", ("0.00099996", "0.0E-0"): "1.0E-3", ("0", "0.0E+0"): "0.0E+0", ("0.12", "0.0E+00%"): "1.2E+01%", ("1200", '0.0E+00" kg"'): "1.2E+03 kg", ("0.12", '"$"0.0E+00/'): "$1.2E-01/", ("1200", "0.0E+0.0"): "1200", ("-12000", "0E+00"): "-1E+04",
    ("1234567890.1", "General"): "1234567890", ("1234567890.1", ""): "1234567890", ("100.50", ""): "100.5", ("-1e300", "0.00"): "-1e300", ("-0.75", "# ?/?"): "-0.75", ("-1e300", "0;(0)"): "-1e300",
    # The money formats Excel has of its own, in full.
    ("0", '_(* #,##0.00_);_(* \\(#,##0.00\\);_(* "-"??_);_(@_)'): "-", ("0", '_("$"* #,##0.00_);_("$"* \\(#,##0.00\\);_("$"* "-"??_);_(@_)'): "$-",
    ("-5", '_(* #,##0.00_);_(* \\(#,##0.00\\);_(* "-"??_);_(@_)'): "(5.00)", ("0", "#,###"): "", ("0", "#,##0"): "0",
    # Words between the figures, and sections that go by conditions: not laid out here, and not told wrong.
    ("12345", '0\\.0,"万"'): "12345", ("20261218", "0000-00-00"): "20261218", ("123456789", "000-00-0000"): "123456789",
    ("5", '[>=10000]0.0,"k";0'): "5", ("-5", "[Red][<0]0.0;0"): "-5", ("123456789.123", "0." + "0" * 20): "123456789.123", ("99999999999.5", ""): "100000000000", ("-20.0000000001", ""): "-20",
    ("0.30000000000000004", ""): "0.3", ("46014", "General"): "46014", ("1e-9", "General"): "1e-9", ("12345678901234567890", ""): "12345678901234567890",
    ("0.75", "# ?/?"): "0.75", ("not one", "0"): "not one", ("NaN", "0"): "NaN", ("1e400", "0.00"): "1e400",
    # days and times
    ("46374", "yyyy-mm-dd"): "2026-12-18", ("46374", "yyyy\"年\"m\"月\"d\"日\""): "2026-12-18", ("46374", "mmm-yy"): "2026-12",
    ("46374", "m/d"): "12-18", ("46374.395833333", "yyyy/m/d h:mm"): "2026-12-18 09:30", ("0.75", "h:mm AM/PM"): "18:00",
    ("1.5", "[h]:mm"): "36:00", ("1.5", "[h]:mm:ss"): "36:00:00", ("1.5", "[hh]"): "36", ("1.5", "[m]:ss"): "2160:00", ("1.5", "[mm]"): "2160", ("1.5", "[s]"): "129600", ("0.0423611111", "mm:ss"): "01:01:00", ("59", "yyyy-mm-dd"): "1900-02-28", ("61", "yyyy-mm-dd"): "1900-03-01",
    ("-1", "yyyy-mm-dd"): "-1", ("99999999", "yyyy-mm-dd"): "99999999",
}


@pytest.mark.parametrize(("given", "reads"), FORMS.items(), ids=[f"{raw} as {form}" for raw, form in FORMS])
def test_a_number_reads_as_its_format_has_it(given, reads):
    assert view.number_text(*given) == reads


def test_a_date_of_a_file_from_a_mac_counts_from_1904():
    assert view.number_text("44912", "yyyy-mm-dd", since_1904=True) == "2026-12-18"


def test_a_sheet_has_its_cells_as_they_read_and_leaves_out_what_is_hidden():
    styles = (
        '<numFmts><numFmt numFmtId="164" formatCode="&quot;¥&quot;#,##0.00"/></numFmts><fonts><font/><font><b/></font><font><b val="0"/></font></fonts>'
        '<cellXfs><xf numFmtId="0" fontId="0"/><xf numFmtId="0" fontId="1"/><xf numFmtId="164" fontId="0"/><xf numFmtId="14" fontId="2"/></cellXfs>'
    )
    shared = "<si><t>Company</t></si><si><r><t>Two </t></r><r><t>parts</t></r><rPh><t>read aloud</t></rPh></si>"
    first = (
        '<cols><col min="3" max="3" hidden="1"/></cols><sheetData>'
        '<row r="1"><c r="A1" t="s" s="1"><v>0</v></c><c r="C1" t="s"><v>1</v></c><c r="D1" t="s"><v>1</v></c></row>'
        '<row r="2" hidden="1"><c r="A2"><v>5</v></c></row><row r="3"/>'
        '<row r="4"><c r="A4" t="inlineStr"><is><t>inline</t></is></c><c r="B4" s="2"><v>1280</v></c><c r="D4" s="3"><v>46374</v></c></row>'
        '<row r="5"><c r="A5" t="b"><v>1</v></c><c r="B5" t="e"><v>#DIV/0!</v></c><c r="D5"><f>SUM(B1:B4)</f></c></row></sheetData>'
    )
    found = view.view_xlsx(xlsx({"Offers": first, "Empty": "<sheetData/>"}, styles=styles, shared=shared))
    assert found == {"truncated": False, "sheets": [
        {"name": "Offers", "truncated": False, "rows": [
            [{"text": "Company", "bold": True}, "", "Two parts"],
            ["inline", {"text": "¥1,280.00", "number": True}, {"text": "2026-12-18", "number": True}],
            ["TRUE", "#DIV/0!", "=SUM(B1:B4)"],
        ]},
        {"name": "Empty", "truncated": False, "rows": []},
    ]}


def test_a_format_that_is_named_by_its_number_only_reads_as_it_does_in_full():
    looks = {5: ("-1,235", "0"), 8: ("-1,234.50", "0.00"), 37: ("(1,235)", "0"), 40: ("(1,234.50)", "0.00"), 41: ("(1,235)", "-"), 42: ("(1,235)", "-"), 44: ("(1,234.50)", "-")}
    styles = "<cellXfs>" + "".join(f'<xf numFmtId="{number}"/>' for number in looks) + "</cellXfs>"
    rows = "".join(f'<row><c r="A1" s="{at}"><v>-1234.5</v></c><c r="B1" s="{at}"><v>0</v></c></row>' for at in range(len(looks)))
    [sheet] = view.view_xlsx(xlsx({"a": f"<sheetData>{rows}</sheetData>"}, styles=styles))["sheets"]
    assert [tuple(cell["text"] for cell in row) for row in sheet["rows"]] == list(looks.values())
    # One that is written out goes before that: there the money is said.
    own = '<numFmts><numFmt numFmtId="44" formatCode="_ &quot;¥&quot;* #,##0.00_ ;_ &quot;¥&quot;* \\-#,##0.00_ "/></numFmts><cellXfs><xf numFmtId="44"/></cellXfs>'
    [sheet] = view.view_xlsx(xlsx({"a": '<sheetData><row><c r="A1" s="0"><v>-5</v></c></row></sheetData>'}, styles=own))["sheets"]
    assert sheet["rows"] == [[{"text": "¥-5.00", "number": True}]]


def test_a_sheet_that_hides_the_same_columns_over_and_over_is_told_as_quickly():
    cols = '<cols><col min="1" max="2" hidden="1"/>' + '<col min="2" max="16384" hidden="1"/>' * 3 + '<col min="99999" max="99999" hidden="1"/></cols>'
    assert view.view_xlsx(xlsx({"a": f'{cols}<sheetData><row><c r="A1"><v>1</v></c></row></sheetData>'}))["sheets"][0]["rows"] == []
    assert view._places([(1, 2), (2, 3), (5, 5)])[:8] == [0, None, None, None, 1, None, 2, 3]


def test_rows_that_were_taken_out_do_not_make_a_table_too_long(monkeypatch):
    monkeypatch.setattr(view, "MAX_VIEW_TABLE_ROWS", 2)
    kept, gone = f"<w:tr><w:tc>{p('x')}</w:tc></w:tr>", f'<w:tr><w:trPr><w:del w:id="1"/></w:trPr><w:tc>{p("y")}</w:tc></w:tr>'
    found = view.view_docx(docx(f"<w:tbl>{kept * 2}{gone}</w:tbl>{p('after')}"))
    assert (len(found["blocks"][0]["rows"]), len(found["blocks"]), found["truncated"]) == (2, 2, False)
    assert view.view_docx(docx(f"<w:tbl>{kept * 2}{gone}{kept}</w:tbl>"))["truncated"] is True


def test_where_a_cell_stands_is_not_reckoned_out_to_any_length():
    from utils import document_parser as parser

    assert [parser._xlsx_cell_column_index(at) for at in ("A1", "xfd9", "XFE1", "A" * 3_000_000, "12")] == [0, 16_383, None, None, None]


def test_what_stands_beyond_the_last_column_takes_no_room_from_what_is_shown(monkeypatch):
    monkeypatch.setattr(view, "_Room", functools.partial(view._Room, chars=8))

    def cell(at: str, text: str) -> str:
        return f'<c r="{at}" t="inlineStr"><is><t>{text}</t></is></c>'

    rows = f"<row>{cell('A1', 'abc')}{cell('AO1', 'x' * 50)}{cell('AP1', 'y')}</row><row>{cell('A2', 'tail')}</row>"
    [sheet] = view.view_xlsx(xlsx({"a": f"<sheetData>{rows}</sheetData>"}))["sheets"]
    assert (sheet["rows"], sheet["truncated"]) == ([["abc"], ["tail"]], True)


def test_a_sheet_that_is_too_large_does_not_take_the_others_with_it(monkeypatch):
    small, big = '<sheetData><row><c r="A1"><v>1</v></c></row></sheetData>', "<sheetData>" + "<row/>" * 2_000 + "</sheetData>"
    monkeypatch.setattr(view.parser, "MAX_XML_MEMBER_BYTES", 5_000)
    found = view.view_xlsx(xlsx({"big": big, "small": small}))
    assert [(sheet["name"], sheet.get("large", False), len(sheet["rows"])) for sheet in found["sheets"]] == [("big", True, 0), ("small", False, 1)]
    with pytest.raises(DocumentParseError) as refused:
        view.view_xlsx(xlsx({"big": big}))
    assert refused.value.code == "xml_member_too_large"


def test_a_sheet_with_more_than_is_shown_says_so():
    many = "<sheetData>" + "".join(f'<row><c r="A{at}"><v>{at}</v></c></row>' for at in range(1, view.MAX_VIEW_TABLE_ROWS + 2)) + "</sheetData>"
    wide = '<sheetData><row><c r="A1"><v>1</v></c><c r="ZZ1"><v>2</v></c></row></sheetData>'
    tall, broad = view.view_xlsx(xlsx({"tall": many, "wide": wide}))["sheets"]
    assert (len(tall["rows"]), tall["truncated"]) == (view.MAX_VIEW_TABLE_ROWS, True)
    assert (len(broad["rows"][0]), broad["truncated"]) == (1, True)
    found = view.view_xlsx(xlsx({f"s{at}": "<sheetData/>" for at in range(view.MAX_VIEW_SHEETS + 1)}))
    assert (len(found["sheets"]), found["truncated"]) == (view.MAX_VIEW_SHEETS, True)


def test_a_table_that_is_text():
    [sheet] = view.view_table('房间,箱数\n"客厅, 大",14\n\n厨房,"1,280.50"\n')["sheets"]
    assert sheet["rows"] == [["房间", "箱数"], ["客厅, 大", {"text": "14", "number": True}], ["厨房", {"text": "1,280.50", "number": True}]]
    assert view.view_table("a;b\n1;2")["sheets"][0]["rows"][0] == ["a", "b"]
    assert view.view_table("a,b\n" + "1,2\n" * 9_000)["sheets"][0]["rows"][0] == ["a", "b"]
    assert view.view_table("a,b\tc", tabs=True)["sheets"][0]["rows"] == [["a,b", "c"]]
    assert view.view_table("")["sheets"][0] == {"name": "", "rows": [], "truncated": False}
    assert view.view_table("x\n" * (view.MAX_VIEW_TABLE_ROWS + 1))["sheets"][0]["truncated"] is True
    # A quote that is never closed takes the rest for one field, longer than any may be.
    assert view.view_table('ok,1\n"' + "x" * 200_000)["sheets"][0] == {"name": "", "rows": [["ok", {"text": "1", "number": True}]], "truncated": True}


# The ways such tables are written, and of each a line as it is to come out. One rule for one of them has undone another
# before: whatever is changed of how they are told apart, all of these stay as they are.
TABLES = {
    "commas": ("a,b,c\n1,2,3\n4,5,6", 1, ["1", "2", "3"]),
    "commas, lines of unlike length": ("a,b,c\n1,2\n3", 0, ["a", "b", "c"]),
    "commas, a list with semicolons in some": ("id,tags\n1,a;b\n2,c;d", 1, ["1", "a;b"]),
    "commas, a list with semicolons in all, the heading too": ("id,notes;details,amount\n1,box;large;fragile,10\n2,tape;small,20", 1, ["1", "box;large;fragile", "10"]),
    "commas, a list with semicolons in all, no heading": ("张三,数学;英语,90\n李四,语文;物理,85", 0, ["张三", "数学;英语", "90"]),
    "commas, styles of a page": ("box,color:red;width:1px,3\ntape,color:blue;width:2px,4", 1, ["tape", "color:blue;width:2px", "4"]),
    "commas, semicolons within quotes": ('a,"x;y"\nb,"z;w"', 1, ["b", "z;w"]),
    "commas, tabs within quotes": ('id,"notes\talias",amount\n1,"a\tb",10\n2,"c\td",20', 1, ["1", "a\tb", "10"]),
    "commas, inches": ('name,size,room\nboard,5",hall\nplank,3",attic', 1, ["board", '5"', "hall"]),
    "commas, a value in quotes over two lines": ('a,b\n"x;\ny;",1\n"z;",2', 1, ["x;\ny;", "1"]),
    "semicolons": ("a;b\n1;2", 1, ["1", "2"]),
    "semicolons, commas within quotes": ('"公司, 地点";数量\n"店铺, 上海";2', 1, ["店铺, 上海", "2"]),
    "semicolons, commas within quotes, the heading too": ('Nr;"Ort, Land"\n1;"Berlin, DE"\n2;"Wien, ""AT"""', 2, ["2", 'Wien, "AT"']),
    "semicolons, a comma for the point": ("名称;单价\n箱子;8,5\n胶带;12,0", 1, ["箱子", "8,5"]),
    "semicolons, a comma for the point and one in the heading": ("Name;Preis, EUR\nBox;8,5\nTape;12,0", 0, ["Name", "Preis, EUR"]),
    "semicolons, the same with a line cut short": ("Name;Preis, EUR;Notiz\nBox;8,5\nTape;12,0;neu", 2, ["Tape", "12,0", "neu"]),
    "semicolons, nothing but numbers": ("1,5;2,5;3,5\n4,5;5,5;6,5", 1, ["4,5", "5,5", "6,5"]),
    "tabs": ("a\tb\n1\t2", 1, ["1", "2"]),
    "tabs, commas in the values": ("a, b\tc\nd, e\tf", 1, ["d, e", "f"]),
    "tabs, semicolons and commas in the values": ("a;b, c\td\ne;f, g\th", 0, ["a;b, c", "d"]),
    "semicolons, nothing in quotes before them": ('""\na;b\n1;2', 0, ["a", "b"]),
    "semicolons, blanks in quotes before them": ('"   "\na;b\n1;2', 1, ["1", "2"]),
    "one column": ("a\nb\nc", 1, ["b"]),
    "semicolons, nothing but empty quotes": ('"";""\n"";""', None, []),
    "commas, nothing but empty quotes": ('"",""\n"",""', None, []),
    "tabs, nothing but empty quotes": ('""\t""', None, []),
    "commas, more semicolons than are looked at in a line before them": (";" * 16_384 + "\na,b\n1,2", 2, ["1", "2"]),
    "one column, a semicolon for a value": ('";"\n;', 1, [";"]),
    "semicolons, nothing but empty quotes at first": ('"";""\na;b', 0, ["a", "b"]),
}


@pytest.mark.parametrize(("text", "line", "reads"), TABLES.values(), ids=list(TABLES))
def test_what_stands_between_the_values_of_a_table_is_told(text, line, reads):
    rows = view.view_table(text)["sheets"][0]["rows"]
    row = rows if line is None else rows[line]
    assert [cell if isinstance(cell, str) else cell["text"] for cell in row] == reads


def test_the_slides_have_what_is_written_on_them():
    A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
    P = 'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'

    def slide(text: str, more: str = "") -> str:
        return f"<p:sld {P} {A} {more}><a:p><a:r><a:t>{text}</a:t></a:r></a:p><a:p/></p:sld>"

    data = packed({
        "ppt/presentation.xml": f"<p:presentation {P}/>", "ppt/slides/slide1.xml": slide("One"),
        "ppt/slides/slide2.xml": slide("Hidden", 'show="0"'), "ppt/slides/slide10.xml": slide("Ten"),
    })
    assert view.view_pptx(data) == {"truncated": False, "slides": [{"number": 1, "lines": ["One"]}, {"number": 2, "lines": ["Ten"]}]}


def test_what_an_office_file_is_goes_by_what_is_in_it():
    assert view.office_type_of(docx(p("x"))) == "docx"
    assert view.office_type_of(xlsx({"a": "<sheetData/>"})) == "xlsx"
    assert view.office_type_of(packed({"ppt/presentation.xml": "<a/>"})) == "pptx"
    for other in (b"", b"PK\x03\x04", packed({"notes.txt": "x"}), packed({"word/document.xml": "<a/>", "word/vbaProject.bin": b"x"}), b"MZ" + docx(p("x"))):
        assert view.office_type_of(other) is None
    # One entry says that it takes a ZIP reader of a version there is none of.
    later = bytearray(docx(p("x")))
    later[later.index(b"PK\x01\x02") + 6] = 99
    assert view.office_type_of(bytes(later)) is None
    bare = io.BytesIO()
    with zipfile.ZipFile(bare, "w") as archive:
        archive.writestr("word/document.xml", "<a/>")
    assert view.office_type_of(bare.getvalue()) is None


def test_a_file_that_is_damaged_or_asks_for_more_than_its_own_is_refused():
    with pytest.raises(DocumentParseError):
        view.view_docx(packed({"word/document.xml": "<w:document"}))
    with pytest.raises(DocumentParseError):
        view.view_docx(packed({"word/document.xml": '<!DOCTYPE a [<!ENTITY b SYSTEM "file:///c:/x">]><a>&b;</a>'}))
    whole = docx("".join(p(f"word {at} {at * 7919}") for at in range(400)))
    at = whole.index(b"word/document.xml") + 200
    with pytest.raises(DocumentParseError):
        view.view_docx(whole[:at] + bytes(40) + whole[at + 40:])
