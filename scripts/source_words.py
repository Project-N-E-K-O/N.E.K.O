"""Which words a Python source can spell, judged from its text alone.

The checks that scan the whole repository look for a name or a string few files
hold. Building and walking a syntax tree for every file took most of a minute per
check on a CI runner, so they skip a file that cannot spell what they look for.

"Cannot" has to hold for what Python reads, not only for what the file shows:

* adjacent string literals are one string: ``"tkin" "ter"``;
* escapes in a string stand for their character: ``"\\x74kinter"``;
* names are NFKC-normalised: full-width ``tkinter`` imports tkinter.

``spelled_out`` undoes all three. It may join or decode too much (in comments, raw
strings), which only costs a file that is parsed for nothing. A word put together
at run time (``"tkin" + "ter"``) is no constant in the tree either.

Standard library only: the check scripts run on a bare interpreter.
"""
from __future__ import annotations

import re
import unicodedata

# A closing quote, then any number of: blanks, line ends, comments, a prefix, an opening quote.
_LITERAL_JOIN = re.compile(r"""["']+(?:(?:[ \t\f\r\n]|\\\r?\n|\#[^\n]*\n)*[A-Za-z]{0,2}["']+)+""")
_ESCAPE = re.compile(
    r"\\(?:x([0-9a-fA-F]{2})|u([0-9a-fA-F]{4})|U([0-9a-fA-F]{8})|N\{([^}\n]+)\}|([0-7]{1,3})|(\r?\n))"
)


def _decoded(match: re.Match[str]) -> str:
    hex2, hex4, hex8, name, octal, line_end = match.groups()
    if line_end:
        return ""
    try:
        if name:
            return unicodedata.lookup(name)
        return chr(int(octal, 8) if octal else int(hex2 or hex4 or hex8, 16))
    except (KeyError, ValueError, OverflowError):
        return match[0]


def spelled_out(source: str) -> str:
    """``source``, followed by the same text as Python reads it where that differs."""
    text = source
    if "\\" in text:
        text = _ESCAPE.sub(_decoded, text)
    text = _LITERAL_JOIN.sub("", text)
    if not text.isascii():
        text = unicodedata.normalize("NFKC", text)
    return source if text == source else f"{source}\n{text}"


def may_name(source: str, *words: str) -> bool:
    """Whether ``source`` may hold one of ``words`` as a name, or in a string.

    A "no" is certain: a check that needs one of ``words`` can skip the file.
    """
    if any(word in source for word in words):
        return True
    text = spelled_out(source)
    return text is not source and any(word in text for word in words)
