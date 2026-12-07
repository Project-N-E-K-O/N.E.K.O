"""Build the small "her voice" webfont used by the mockups.

Takes the full ChillRoundF TTF (OFL 1.1), keeps only the characters that appear
in the given text files, renames the result (ChillRoundF is a Reserved Font
Name, so a modified version must not carry it) and writes a WOFF2.

Usage (run from the repository root, isolated mode):
    uv run --no-sync python -I docs/design/ui-overhaul/tools/make-voice-font.py \
        [--family "Neko Voice Hand"] <source.ttf> <output.woff2> <text-file> [<text-file> ...]

--family sets the family name written into the subset (default "Neko Voice Round").
"""

import string
import sys
from pathlib import Path

from fontTools import subset
from fontTools.ttLib import TTFont

NEW_FAMILY = "Neko Voice Round"
NEW_PS_NAME = "NekoVoiceRound-Regular"
EXTRA = "，。！？、；：「」『』（）《》…—～·“”‘’ 　"


def collect_chars(files):
    chars = set(string.ascii_letters + string.digits + string.punctuation + " ")
    chars.update(EXTRA)
    for name in files:
        text = Path(name).read_text(encoding="utf-8")
        chars.update(ch for ch in text if ord(ch) > 0x7F and not ch.isspace())
    return "".join(sorted(chars))


def main(argv):
    global NEW_FAMILY, NEW_PS_NAME
    argv = list(argv)
    if "--family" in argv:
        at = argv.index("--family")
        NEW_FAMILY = argv[at + 1]
        NEW_PS_NAME = NEW_FAMILY.replace(" ", "") + "-Regular"
        del argv[at:at + 2]
    if len(argv) < 4:
        print(__doc__)
        return 2
    src, out, files = argv[1], argv[2], argv[3:]
    text = collect_chars(files)

    options = subset.Options()
    options.flavor = "woff2"
    options.hinting = False
    options.desubroutinize = True
    options.notdef_outline = True
    options.name_IDs = [0, 1, 2, 3, 4, 5, 6, 13, 14]
    options.name_languages = ["*"]
    options.layout_features = ["*"]

    font = TTFont(src)
    original_family = font["name"].getDebugName(1)
    subsetter = subset.Subsetter(options=options)
    subsetter.populate(text=text)
    subsetter.subset(font)

    name = font["name"]
    for record in list(name.names):
        if record.nameID == 1:
            record.string = NEW_FAMILY
        elif record.nameID == 3:
            record.string = NEW_PS_NAME + ";subset"
        elif record.nameID == 4:
            record.string = NEW_FAMILY + " Regular"
        elif record.nameID == 6:
            record.string = NEW_PS_NAME

    font.flavor = "woff2"
    font.save(out)
    kept = len(font.getGlyphOrder())
    size = Path(out).stat().st_size
    print(f"source family: {original_family}")
    print(f"characters requested: {len(text)}  glyphs kept: {kept}  output: {size / 1024:.1f} KB -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
