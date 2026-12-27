"""Curly quotes keep a Latin width in the English, Russian, Spanish and Portuguese interface.

Those four languages have no font of their own in the package: letters fall through to Noto Sans SC and
Noto Serif SC, her handwriting is Yozai, and all three draw the curly quotes one em wide, as Chinese wants
them. "The maker's" then reads as if a space followed the quote. static/css/neko-ui.css (section 10) gives
those four characters a font face of their own; frontend/react-neko-chat and the docs home page use the same.

The machine that runs this may have none of the Noto fonts, so the page declares stand-ins under their names:
Yozai, which ships in this repository and has one-em quotes too. Without the fix every case below measures 1.0
wherever it runs. (local() inside the fix looks at the machine's own fonts, never at the page's stand-ins.)
"""

import re
from pathlib import Path

import pytest
from playwright.sync_api import Page

ROOT = Path(__file__).resolve().parents[2]
ORIGIN = "http://quotes.test"
YOZAI = ROOT / "frontend/react-neko-chat/public/assets/Yozai-Medium.ttf"
YOZAI_URL = "/static/react/neko-chat/assets/Yozai-Medium.ttf"
LIBRARY = "static/css/neko-ui.css"
CHAT = "frontend/react-neko-chat/src/styles/tokens-and-base.css"
DOCS = "docs/.vitepress/theme/custom.css"
CURTAIN = "static/theater/curtain/curtain.js"

LIBRARY_FONTS = ["--nk-font", "--nk-font-display", "--nk-font-voice-hand", "--nk-font-voice-round"]
CHAT_FONTS = ["--neko-ui-font", "--neko-chat-content-font"]
QUOTES = "\u2018\u2019\u201c\u201d"
CHINESE_MARKS = "\uff0c\uff08\u3002"

STAND_INS = "".join(
    f'@font-face {{ font-family: "{name}"; src: url("{YOZAI_URL}"); font-weight: 100 900; }}'
    for name in ("Noto Sans SC", "Noto Serif SC", "PingFang SC", "Microsoft YaHei", "Neko Voice Hand")
)

# How much wider "nn" gets with the character between the two letters, in em. The font shorthand is on purpose:
# most of the interface sets its type that way, and the shorthand resets every font-variant and font-feature.
MEASURE = """async ([fonts, chars]) => {
  const host = document.querySelector('.VPHome') || document.body;
  const width = (font, text) => {
    const span = document.createElement('span');
    span.style.cssText = `font: 400 100px/1.5 var(${font}); position: absolute; white-space: pre; letter-spacing: 0`;
    span.textContent = text;
    host.append(span);
    const width = span.getBoundingClientRect().width;
    span.remove();
    return width;
  };
  const measure = () => Object.fromEntries(fonts.map((font) => [font, Object.fromEntries(
    [...chars].map((char) => [char, (width(font, `n${char}n`) - width(font, 'nn')) / 100]))]));
  measure();  // asks for the web fonts this text needs
  await document.fonts.ready;
  return measure();
}"""


def _serve(page: Page, html: str) -> None:
    types = {".css": "text/css", ".js": "text/javascript", ".ttf": "font/ttf"}

    def serve(route) -> None:
        path = route.request.url.removeprefix(ORIGIN).split("?")[0]
        file = YOZAI if path == YOZAI_URL else ROOT / path.lstrip("/")
        if path == "/":
            route.fulfill(status=200, content_type="text/html", body=html)
        elif file.is_file():
            route.fulfill(status=200, content_type=types.get(file.suffix, "application/octet-stream"), body=file.read_bytes())
        else:
            route.fulfill(status=404, body="")

    page.route(f"{ORIGIN}/**", serve)
    page.goto(f"{ORIGIN}/")


def _measure(page: Page, lang: str, sheets: list[str], fonts: list[str], chars: str, attributes: str = "") -> dict:
    links = "".join(f'<link rel="stylesheet" href="/{sheet}">' for sheet in sheets)
    body = f'<div class="VPHome" lang="{lang}"></div>' if DOCS in sheets else ""
    html = (
        f'<!doctype html><html lang="{lang}" {attributes}><head><meta charset="utf-8">{links}'
        f"<style>{STAND_INS}</style></head><body>{body}</body></html>"
    )

    _serve(page, html)
    return page.evaluate(MEASURE, [fonts, chars])


@pytest.mark.frontend
@pytest.mark.parametrize("lang", ["en", "ru", "es", "pt"])
def test_curly_quotes_are_narrow_and_chinese_marks_are_not(page: Page, lang: str) -> None:
    """The interface, her two hands and the chat window; Chinese inside such a page keeps its punctuation."""
    widths = _measure(page, lang, [LIBRARY, CHAT], LIBRARY_FONTS + CHAT_FONTS, QUOTES + CHINESE_MARKS)
    wide_quotes = {font: marks for font, marks in widths.items() if max(marks[quote] for quote in QUOTES) > 0.6}
    assert wide_quotes == {}
    narrow_marks = {font: marks for font, marks in widths.items() if min(marks[mark] for mark in CHINESE_MARKS) < 0.95}
    assert narrow_marks == {}


@pytest.mark.frontend
def test_the_system_font_preset_still_wins_in_the_chat_window(page: Page) -> None:
    attributes = 'data-neko-chat-font-preset="system"'
    widths = _measure(page, "en", [LIBRARY, CHAT], CHAT_FONTS, QUOTES + "a", attributes)
    assert widths["--neko-chat-content-font"] == widths["--neko-ui-font"]
    assert max(widths["--neko-ui-font"][quote] for quote in QUOTES) <= 0.6


@pytest.mark.frontend
def test_the_english_docs_home_page_has_narrow_quotes(page: Page) -> None:
    widths = _measure(page, "en", [DOCS], ["--nk-font", "--nk-font-display"], QUOTES)
    assert {font: marks for font, marks in widths.items() if max(marks.values()) > 0.6} == {}


def test_the_docs_copy_of_the_quote_faces_is_the_same_as_the_library() -> None:
    """The width test above only sees the fonts of the machine it runs on; a name left out of the copy shows here."""
    faces = [re.findall(r'@font-face \{\n  font-family: "Neko Latin Quotes[^}]*\}', (ROOT / sheet).read_text("utf-8")) for sheet in (LIBRARY, DOCS)]
    assert len(faces[0]) == 2
    assert faces[0] == faces[1]


@pytest.mark.frontend
def test_the_chinese_interface_keeps_full_width_quotes(page: Page) -> None:
    widths = _measure(page, "zh-CN", [LIBRARY, CHAT], LIBRARY_FONTS + ["--neko-chat-content-font"], QUOTES)
    assert {font: marks for font, marks in widths.items() if min(marks.values()) < 0.95} == {}


# The curtain writes its own style sheet, and what is said on it is drawn on its buttons: measured on one.
CURTAIN_MEASURE = """async (chars) => {
  const say = (detail) => window.dispatchEvent(new CustomEvent('neko:theater-stage', { detail: { sessionId: 's', ...detail } }));
  say({ kind: 'snapshot', scene: {} });
  say({ kind: 'choices', options: ['nn'] });
  const button = document.querySelector('#neko-gal-choices .ngc-choice');
  const height = (text) => { button.textContent = text; return button.getBoundingClientRect().height; };
  const heights = () => [height('nn'), height('n\u2019n')];
  heights();  // asks for the web fonts this text needs
  await document.fonts.ready;
  const measured = { heights: heights() };
  button.style.cssText = 'font-size: 100px; letter-spacing: 0; position: absolute; padding: 0; white-space: pre; animation: none';
  const width = (text) => { button.textContent = text; return button.getBoundingClientRect().width; };
  const measure = () => Object.fromEntries([...chars].map((char) => [char, (width(`n${char}n`) - width('nn')) / 100]));
  measure();
  await document.fonts.ready;
  return { ...measured, widths: measure() };
}"""


@pytest.mark.frontend
@pytest.mark.parametrize("lang", ["en", "ru", "es", "pt", "zh-CN"])
def test_the_theater_curtain_has_the_same_quotes(page: Page, lang: str) -> None:
    html = (
        f'<!doctype html><html lang="{lang}"><head><meta charset="utf-8"><link rel="stylesheet" href="/{LIBRARY}">'
        f'<style>{STAND_INS}</style></head><body><div id="live2d-container"></div><script src="/{CURTAIN}"></script></body></html>'
    )
    _serve(page, html)
    measured = page.evaluate(CURTAIN_MEASURE, QUOTES + CHINESE_MARKS)
    widths, (plain, quoted) = measured["widths"], measured["heights"]
    assert quoted == plain
    assert min(widths[mark] for mark in CHINESE_MARKS) >= 0.95
    if lang == "zh-CN":
        assert min(widths[quote] for quote in QUOTES) >= 0.95
    else:
        assert max(widths[quote] for quote in QUOTES) <= 0.6
