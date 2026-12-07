"""Measure on-disk sizes of a font: raw TTF, full WOFF2, and a GB2312-level subset WOFF2."""
import sys
from pathlib import Path
from fontTools import subset
from fontTools.ttLib import TTFont

src, out_dir, tag = sys.argv[1], Path(sys.argv[2]), sys.argv[3]
raw = Path(src).stat().st_size
font = TTFont(src)
font.flavor = "woff2"
full = out_dir / (tag + "-full.woff2")
font.save(str(full))

chars = set(chr(c) for c in range(0x20, 0x7F))
chars.update(chr(c) for c in range(0x3041, 0x30FF))
chars.update(chr(c) for c in range(0x3000, 0x3040))
chars.update(chr(c) for c in range(0xFF00, 0xFF60))
for hi in range(0xB0, 0xF8):
    for lo in range(0xA1, 0xFF):
        try:
            chars.add(bytes([hi, lo]).decode("gb2312"))
        except UnicodeDecodeError:
            pass
opts = subset.Options()
opts.flavor = "woff2"
opts.hinting = False
font2 = TTFont(src)
sub = subset.Subsetter(options=opts)
sub.populate(text="".join(sorted(chars)))
sub.subset(font2)
font2.flavor = "woff2"
common = out_dir / (tag + "-gb2312.woff2")
font2.save(str(common))
print(tag, "raw_ttf", raw, "full_woff2", full.stat().st_size, "gb2312_woff2", common.stat().st_size, "glyphs_full", len(TTFont(src, lazy=True).getGlyphOrder()))
