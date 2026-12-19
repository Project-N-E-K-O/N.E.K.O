"""Which words a Python source can spell, judged without building its syntax tree.

The checks that scan the whole repository look for a name or a string few files
hold. Building and walking a syntax tree for every file took most of a minute per
check on a CI runner, so they skip a file that cannot spell what they look for.

"Cannot" has to hold for what Python reads, not only for what the file shows:

* adjacent string literals are one string: ``"tkin" "ter"``;
* escapes in a string stand for their character: ``"\\x74kinter"``;
* names (not strings) are NFKC-normalised: full-width ``tkinter`` imports tkinter.

A word put together at run time (``"tkin" + "ter"``) is no constant in the tree
either, so it is not looked for.

Standard library only: the check scripts run on a bare interpreter.
"""
from __future__ import annotations

import importlib.util
import re
import unicodedata

_STRING = (
    r'(?:"""[^"\\]*+(?:(?:\\.|"(?!""))[^"\\]*+)*+"""'
    r"|'''[^'\\]*+(?:(?:\\.|'(?!''))[^'\\]*+)*+'''"
    r'|"[^"\\\n]*+(?:\\.[^"\\\n]*+)*+"'
    r"|'[^'\\\n]*+(?:\\.[^'\\\n]*+)*+')"
)
_PREFIX = r"[rbufRBUF]{0,2}"
# What may stand between two literals of one string.
_GAP = r"(?:[ \t\f\r\n]|\\\r?\n|\#[^\n]*+)*+"
# Comments are matched as well, so that a quote in one opens no string.
_TOKEN = re.compile(rf"\#[^\n]*+|({_STRING})((?:{_GAP}{_PREFIX}{_STRING})*+)", re.DOTALL)
_PIECE = re.compile(rf"\#[^\n]*+|({_PREFIX})({_STRING})", re.DOTALL)
_PREFIX_BEFORE = re.compile(rf"(?<!\w){_PREFIX}\Z")
_ESCAPE = re.compile(
    r"\\(?:x([0-9a-fA-F]{2})|u([0-9a-fA-F]{4})|U([0-9a-fA-F]{8})|N\{([^}\n]+)\}|([0-7]{1,3})|(\r?\n)|(.))",
    re.DOTALL,
)


def _decoded(match: re.Match[str]) -> str:
    hex2, hex4, hex8, name, octal, line_end, other = match.groups()
    if line_end:
        return ""
    if other:
        # A quote or backslash stands for itself; what \n, \t and the like stand for is in no word.
        return other if other in "\"'\\" else match[0]
    try:
        if name:
            return unicodedata.lookup(name)
        return chr(int(octal, 8) if octal else int(hex2 or hex4 or hex8, 16))
    except (KeyError, ValueError, OverflowError):
        return match[0]


def _value(prefix: str, literal: str, found: list[str]) -> str:
    quotes = 3 if literal[:3] in ('"""', "'''") else 1
    body = literal[quotes:-quotes]
    prefix = prefix.lower()
    if "f" in prefix:
        # Its expressions may hold literals of their own. Each is read from its own brace on:
        # a quote or # in the text before it would otherwise pass for code. Reading on past
        # its end, or from a doubled brace, only adds text.
        for brace in re.finditer(r"\{", body):
            rest = body[brace.end():]
            if "'" in rest or '"' in rest:
                _collect_strings(rest, found)
    if "\\" in body and "r" not in prefix:
        body = _ESCAPE.sub(_decoded, body)
    return body


def _collect_strings(source: str, found: list[str]) -> None:
    """Add the value of every string of ``source`` that does not stand there as it reads."""
    for token in _TOKEN.finditer(source):
        first, others = token.groups()
        if first is None:
            continue
        start = token.start()
        if not others and "\\" not in first and source[start - 1:start] not in ("f", "F", "r", "R"):
            continue
        prefix = _PREFIX_BEFORE.search(source, max(0, start - 3), start)
        value = _value(prefix[0] if prefix else "", first, found)
        if others:
            value += "".join(_value(p, s, found) for p, s in _PIECE.findall(others) if s)
        found.append(value)


def spelled_out(source: str) -> str:
    """``source``, followed by what Python reads in it where that is not what it shows."""
    views = [source]
    if not source.isascii():
        normalised = unicodedata.normalize("NFKC", source)
        if normalised != source:
            views.append(normalised)
    _collect_strings(source, views)
    return "\n".join(views) if len(views) > 1 else source


def may_name(source: str, *words: str) -> bool:
    """Whether ``source`` may hold one of ``words`` as a name, or in a string.

    A "no" is certain: a check that needs one of ``words`` can skip the file.
    """
    if any(word in source for word in words):
        return True
    text = spelled_out(source)
    return text is not source and any(word in text for word in words)


def decode_source(raw: bytes) -> str:
    """The text of a source file as Python decodes it: by its coding declaration, else UTF-8.

    Raises what parsing ``raw`` would: SyntaxError, or a ValueError for bytes that do not decode.
    """
    try:
        return importlib.util.decode_source(raw)
    except LookupError as e:  # a codec that is not for text, such as base64
        raise SyntaxError(str(e)) from e
