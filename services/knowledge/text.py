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

"""Deterministic text handling for untrusted pack content.

Everything in a knowledge pack comes from a third party, and some of it ends
up inside the model's context. The helpers here make sure that text can never
pose as conversation structure:

* ``strip_chat_markup`` removes ChatML-style control tokens and line-leading
  role markers, repeated until nothing changes. A single pass is not enough:
  ``<|im_<|im_end|>start|>`` turns into ``<|im_start|>`` once the inner token
  is removed.
* ``neutralize_fence`` breaks any run of ``=`` long enough to imitate the
  ``======[...]======`` delimiters used when knowledge is rendered for the
  model, so a card cannot close the reference block early.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Iterator

from utils.prompt_fence import neutralize_fence, strip_chat_markup  # noqa: F401 - re-exported


# Control characters, plus lone UTF-16 surrogates: JSON can carry "\ud800",
# but such a string cannot be encoded as UTF-8 again.
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]")
_HORIZONTAL_SPACE_RE = re.compile(r"[ \t]+")
_BLANK_LINES_RE = re.compile(r"\n{3,}")
_TITLE_SPACE_RE = re.compile(r"\s+")

# CJK ideographs, kana and hangul are indexed as character bigrams; everything
# else that is a word character is indexed as a whole lower-cased word.
_SPACELESS_CJK_RANGES = (
    "぀-ヿ"  # hiragana + katakana
    "㐀-䶿"  # CJK extension A
    "一-鿿"  # CJK unified ideographs
    "豈-﫿"  # CJK compatibility ideographs
    "𠀀-𿿿"  # supplementary planes: CJK extensions B and later
)
_CJK_RANGES = _SPACELESS_CJK_RANGES + "가-힯"  # include Hangul syllables for indexing
_TOKEN_RE = re.compile(rf"[{_CJK_RANGES}]+|[^\W_{_CJK_RANGES}]+")
_CJK_RUN_RE = re.compile(rf"^[{_CJK_RANGES}]+$")
MAX_QUERY_TOKENS = 128


def sanitize_external_text(value: object, *, max_chars: int) -> str:
    """Normalize third-party text for storage.

    The result is NFC-normalized (NFKC would rewrite full-width CJK
    punctuation into ASCII), free of control characters and chat markup, has
    collapsed horizontal whitespace and at most one blank line in a row, and
    is cut to ``max_chars``. Matching uses NFKC separately (``search_tokens``,
    ``title_key``, ``fold_surface``).
    """
    text = unicodedata.normalize("NFC", str(value or ""))
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _CONTROL_CHARS_RE.sub("", text)
    text = strip_chat_markup(text)
    text = "\n".join(
        _HORIZONTAL_SPACE_RE.sub(" ", line).strip() for line in text.split("\n")
    )
    text = _BLANK_LINES_RE.sub("\n\n", text).strip()
    return text[:max_chars].strip()


def single_line(value: object, *, max_chars: int) -> str:
    """Collapse text onto one line, e.g. for titles inside rendered context."""
    return _TITLE_SPACE_RE.sub(" ", str(value or "")).strip()[:max_chars]


def title_key(value: object) -> str:
    """Identity key of a title within one pack (case- and width-insensitive)."""
    normalized = unicodedata.normalize("NFKC", str(value or ""))
    return _TITLE_SPACE_RE.sub(" ", normalized).strip().casefold()


def strict_surface(value: object) -> str:
    """Exact-match form that keeps symbols and accents.

    ``C``, ``C++`` and ``C#`` differ, and so do "resume" and its accented
    spelling; the loose form (``loose_surface``) is the one that folds those.
    """
    normalized = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return _TITLE_SPACE_RE.sub(" ", normalized).strip()


# Korean nouns may take a particle, optionally followed by polite 요.
_KOREAN_PARTICLES = frozenset(
    "은 는 이 가 을 를 의 와 과 도 만 에 에서 에게 한테 으로 로 부터 까지 에서는 에도 으로는 랑 이랑 하고 처럼 에는".split()
)
_MAX_KOREAN_SUFFIX = max(map(len, _KOREAN_PARTICLES)) + 1  # optional polite ending


def is_korean_name_suffix(suffix: str) -> bool:
    return suffix == "요" or suffix.removesuffix("요") in _KOREAN_PARTICLES


def has_hangul(word: str) -> bool:
    return any("가" <= ch <= "힣" for ch in word)


def korean_word_bases(word: str) -> Iterator[str]:
    """Possible nouns before a recognized particle or polite ending."""
    for size in range(1, min(len(word) - 1, _MAX_KOREAN_SUFFIX) + 1):
        if is_korean_name_suffix(word[-size:]):
            yield word[:-size]


def korean_topic_question_bases(query: str) -> list[str]:
    """Return whole-name candidates for a polite Korean question, longest first."""
    question = strict_surface(query)
    if not question.endswith("요?"):
        return []
    core = question[:-2]
    if not core or not ("가" <= core[-1] <= "힣"):
        return []
    bases = [core]
    for particle in sorted(_KOREAN_PARTICLES, key=len):
        base = core.removesuffix(particle)
        if base and base != core:
            bases.append(base)
    return bases


def is_cjk_token(token: str) -> bool:
    return bool(_CJK_RUN_RE.match(token))


_LEADING_PUNCT = frozenset("¿¡")
_TRAILING_PUNCT = frozenset("?!.。？！,，、;；:：…")
# Straight quotes and backticks have no open/close category; they wrap names too.
_EDGE_QUOTES = frozenset("\"'`")


def _quote_pair(first: str, last: str) -> bool:
    if first in _EDGE_QUOTES:
        return last == first
    return unicodedata.category(first) == "Pi" and unicodedata.category(last) == "Pf"


def loose_surface(value: object) -> str:
    """Fallback exact-match form: only letters and digits, or "" if unsafe.

    Surrounding brackets/quotes, inverted Spanish marks and trailing punctuation are ignored
    (corner brackets around a CJK name, "Python?"), and separators inside a name may differ ("Re:Zero",
    "re zero"). A name that still begins or ends with a symbol ("C++", "C#",
    ".NET") gets no loose form, and neither does one with a symbol inside
    ("AT&T"): dropping the symbol would make it another name.
    """
    text = unicodedata.normalize("NFC", _strip_marks(strict_surface(value)))
    start, end = 0, len(text)
    while True:
        before = (start, end)
        while start < end and (
            text[start] == " "
            or text[start] in _LEADING_PUNCT
            or unicodedata.category(text[start]) == "Ps"
        ):
            start += 1
        while end > start and (
            text[end - 1] == " "
            or text[end - 1] in _TRAILING_PUNCT
            or unicodedata.category(text[end - 1]) == "Pe"
        ):
            end -= 1
        # Quotes only go as a pair around the name: in "Lil'", "Lil\u2019" or
        # "\u2018Tis" the apostrophe is part of the name.
        if end - start >= 2 and _quote_pair(text[start], text[end - 1]):
            start, end = start + 1, end - 1
        if (start, end) == before:
            break
    core = text[start:end]
    if not core or not core[0].isalnum() or not core[-1].isalnum():
        return ""
    if any(_is_name_symbol(ch) for ch in core):
        # "AT&T" is not "AT T": dropping the symbol would make another name.
        return ""
    return "".join(ch for ch in core if ch.isalnum())


_CJK_SPLIT_RE = re.compile(rf"([{_SPACELESS_CJK_RANGES}]+)")


def is_spaceless_char(ch: str) -> bool:
    return bool(_CJK_SPLIT_RE.fullmatch(ch))


def split_cjk(value: str) -> list[tuple[str, bool]]:
    """Cut already-normalized text (see ``search_view``) into its CJK runs and
    the stretches between them, in order, as ``(piece, is_cjk)``.

    Korean words use spaces, so keep Hangul syllables together with their
    punctuation when applying the word-boundary rules.
    """
    pieces = _CJK_SPLIT_RE.split(value)
    return [(piece, index % 2 == 1) for index, piece in enumerate(pieces) if piece]


def _opens(ch: str) -> bool:
    return ch in _EDGE_QUOTES or ch in _LEADING_PUNCT or unicodedata.category(ch) in ("Ps", "Pi")


def _closes(ch: str) -> bool:
    return ch in _EDGE_QUOTES or ch in _TRAILING_PUNCT or unicodedata.category(ch) in ("Pe", "Pf")


def plain_between_cjk(stretch: str, *, after_cjk: bool, before_cjk: bool) -> bool:
    """Whether a stretch between CJK runs may name anything.

    The stretch is judged as the word it would be between spaces
    (``loose_surface``): ".net", "c++" and "at&t" are other names here too.
    Only toward a CJK run is whatever lies outside its words a separator,
    as it is inside a word ("re:zero"): the comma of "<CJK>,python" or the
    dash of "python-<CJK>" does not make "python" another name. Brackets
    and quotes facing the words are tried with them first, so that a pair
    around the stretch still goes as a pair. A symbol set aside this way
    may still touch a word; the caller takes unglued runs.

    A lone period right before the first word stays with it on either side:
    "<CJK>.net" is ".net", not a sentence end followed by "net" (CJK
    sentences end in their own full stop, and an ellipsis is several).

    At an end of the sentence the word rule holds, except that whatever
    follows the words' own closing punctuation or bracket is no longer
    theirs: the caret of "<CJK>(python)^_^" or "python!^_^" is set aside,
    the one of "python^_^" is not. Likewise before an opening bracket or
    quote. (Tildes and emoji after a word never reach this rule: the caller
    has dropped them, see ``drop_trailing_decoration``.)
    """
    letters = [index for index, ch in enumerate(stretch) if ch.isalnum()]
    if not letters:
        return False
    first, last = letters[0], letters[-1] + 1
    starts = [0]
    if after_cjk:
        if stretch[first - 1:first] == "." and stretch[first - 2:first - 1] != ".":
            first -= 1
        start = first
        while start > 0 and _opens(stretch[start - 1]):
            start -= 1
        starts = [start, first]
    else:
        start = first
        while start > 0 and _opens(stretch[start - 1]):
            start -= 1
        if start < first:
            starts = [0, start]
    end = last
    while end < len(stretch) and _closes(stretch[end]):
        end += 1
    if before_cjk:
        ends = [end, last]
    else:
        ends = [len(stretch), end] if end > last else [len(stretch)]
    return any(loose_surface(stretch[start:end]) for start in starts for end in ends)


def _strip_marks(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


# Characters that make a word a different name when attached to it ("c++",
# "c#", "$x"), unlike separators such as "-", ":", "/" or ".".
_NAME_SYMBOLS = frozenset("#@&%*")


def is_name_symbol(ch: str) -> bool:
    """Whether ``ch`` changes a name it is attached to (see ``_NAME_SYMBOLS``)."""
    return _is_name_symbol(ch)


def _is_name_symbol(ch: str) -> bool:
    if ch in _EDGE_QUOTES:
        # The backtick is a symbol to Unicode, but people quote names with it.
        return False
    return ch in _NAME_SYMBOLS or unicodedata.category(ch).startswith("S")


# Tildes and emoji decorate the end of a word or a sentence. Unlike "+", "#",
# "&" or "." they are no part of a name: "python~" is still "python". NFKC has
# folded the full-width tilde into "~"; the wave dash is the one Japanese
# input methods type, the wavy dash an emoji.
_TILDES = frozenset(("~", chr(0x301C), chr(0x3030)))
# The blocks emoji are drawn from (only their symbols count, not the brackets
# and digits among the dingbats), the few emoji outside them that show as
# emoji by default (watch, hourglasses, alarm clock, media buttons, small
# squares), and what holds one emoji together: the variation selectors, the
# zero-width joiner and the tag characters that spell a subdivision flag.
_EMOJI_BLOCKS = ((0x2600, 0x27BF), (0x2B00, 0x2BFF), (0x1F000, 0x1FAFF))
_EMOJI_ELSEWHERE = frozenset(
    map(chr, (0x231A, 0x231B, 0x23E9, 0x23EA, 0x23EB, 0x23EC, 0x23F0, 0x23F3, 0x25FD, 0x25FE))
)
_ZWJ = chr(0x200D)
_EMOJI_JOINERS = frozenset((_ZWJ, chr(0xFE0E), chr(0xFE0F)))
_VARIATION_SELECTORS = frozenset(map(chr, (0xFE0E, 0xFE0F)))
_EMOJI_TAGS = (0xE0020, 0xE007F)
# Asks for the symbol before it to be drawn as an emoji (a stopwatch, an arrow).
_EMOJI_PRESENTATION = chr(0xFE0F)
# Signs that sit among the pictographs but belong to names, as their plain
# forms do: the musical accidentals ("C" with a sharp sign is not "C"), the
# heavy arithmetic signs ("c" with two heavy plus signs is "c++") and the
# gender signs (two Nidoran differ by them). Joined into an emoji by the
# zero-width joiner, a gender sign is part of that emoji.
_NAME_PICTOGRAPHS = frozenset(
    map(chr, (0x2640, 0x2642, 0x266D, 0x266E, 0x266F, 0x2716, 0x2795, 0x2796, 0x2797))
)


def _decoration_at(value: str, index: int) -> bool:
    ch = value[index]
    code = ord(ch)
    if ch in _TILDES or ch in _EMOJI_JOINERS or ch in _EMOJI_ELSEWHERE:
        return True
    if _EMOJI_TAGS[0] <= code <= _EMOJI_TAGS[1]:
        return True
    if ch in _NAME_PICTOGRAPHS:
        return value[index - 1:index] == _ZWJ
    category = unicodedata.category(ch)
    if code < 0x80 or not category.startswith("S"):
        return False
    if category in ("So", "Sk") and any(low <= code <= high for low, high in _EMOJI_BLOCKS):
        return True
    # Any other symbol is one only when drawn as an emoji.
    return value[index + 1:index + 2] == _EMOJI_PRESENTATION


def drop_trailing_decoration(value: str) -> str:
    """``value`` without the tildes and emoji that trail a word in it.

    A run of them goes when a letter or digit comes before it and none
    follows it directly: "python~", "python!~" and "(python<emoji>)" lose
    theirs. Only a letter or digit right after the run keeps it there: one
    followed by punctuation goes, so "python~,java" reads as "python,java"
    does, while "python~java" stays as it was. A run is read whole: the tag characters that spell a flag go
    with it, so a flag between two words still sits between them. A symbol
    outside the emoji blocks counts when U+FE0F after it draws it as an
    emoji (a stopwatch, an arrow), never an ASCII one. Everything else
    stays and is judged as before: a run in front of a word ("~python"),
    one between two words ("3~5", "a~b"), and every other symbol, so
    "c++~" is "c++" and still not "c". So does a run that opens with a
    variation selector right after a letter or digit: NFKC has already
    turned the emoji it drew into letters (the information sign into
    "i", the circled M into "m"), or it draws a keycap, and dropping it
    would leave a word nobody typed.

    ``value`` is one stretch without CJK text, normalized like
    ``search_view``.
    """
    kept: list[str] = []
    after_word = False
    index = 0
    while index < len(value):
        ch = value[index]
        if not _decoration_at(value, index):
            after_word = after_word or ch.isalnum()
            kept.append(ch)
            index += 1
            continue
        end = index + 1
        while end < len(value) and _decoration_at(value, end):
            end += 1
        if (
            not after_word
            or (end < len(value) and value[end].isalnum())
            or (ch in _VARIATION_SELECTORS and value[index - 1].isalnum())
        ):
            kept.append(value[index:end])
        index = end
    return "".join(kept)


def _unglued_runs(text: str, gap: str | None = None) -> list[str]:
    runs = []
    for match in _TOKEN_RE.finditer(text):
        start, end = match.span()
        if (start > 0 and _is_name_symbol(text[start - 1])) or (
            end < len(text) and _is_name_symbol(text[end])
        ):
            if gap is not None:
                runs.append(gap)
            continue
        runs.append(match.group())
    return runs


def unglued_tokens(value: object, *, unigrams: bool = True, whole_hangul: bool = False) -> list[str]:
    """Query tokens of word runs not touching a symbol.

    In "c++tutorial" or "c#developer" the "c" belongs to another name, so it
    is left out; separators ("re:zero", "x-ray") do not count as symbols.
    """
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    tokens: list[str] = []
    for run in _unglued_runs(text):
        if whole_hangul and has_hangul(run):
            tokens.append(run)
        else:
            tokens.extend(search_tokens(run, unigrams=unigrams))
    return tokens


def ordered_runs(value: object, *, unglued: bool = False, gap: str | None = None) -> list[str]:
    """Word runs of ``value`` in order, normalized like ``search_view``.

    ``unglued`` leaves out runs touching a symbol (see ``unglued_tokens``);
    with ``gap`` each left-out run is replaced by it, keeping its place.
    """
    text = search_view(value)
    return _unglued_runs(text, gap) if unglued else _TOKEN_RE.findall(text)


def unglued_word_runs(value: str) -> set[str]:
    """Distinct normalized word runs excluding those touching a symbol (the "c" of "c++")."""
    return set(_unglued_runs(value))


def unglued_cjk_text(value: str) -> str:
    """The CJK runs of already-normalized text that touch no symbol, one per line.

    CJK tokens are matched as substrings of this, so a one-character name
    is found inside a longer CJK word but not in the same character + "++".
    """
    return "\n".join(run for run in _unglued_runs(value) if _CJK_RUN_RE.match(run))


def search_view(value: object) -> str:
    """Text normalized the way ``search_tokens`` normalizes each token."""
    # Restore Hangul syllables after removing accents. The FTS bigrams and
    # the CJK phrase matcher both operate on syllables, not decomposed jamo.
    folded = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return unicodedata.normalize("NFC", _strip_marks(folded))


def search_tokens(value: object, *, unigrams: bool = False) -> list[str]:
    """Split text into the units stored in and queried against the FTS index.

    CJK runs become overlapping character bigrams (a single character stays a
    unigram); other word runs stay whole. Latin text is case-folded and loses
    its diacritics, because ``unicode61`` matches it that way too and both
    sides must agree on what a token is.

    ``unigrams`` (query side only) also yields every CJK character of longer
    runs, so a one-character CJK name is found inside a longer question.
    """
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    tokens: list[str] = []
    for run in _TOKEN_RE.findall(text):
        if _CJK_RUN_RE.match(run):
            if len(run) == 1:
                tokens.append(run)
            else:
                tokens.extend(run[i:i + 2] for i in range(len(run) - 1))
                if unigrams:
                    tokens.extend(run)
        else:
            folded = _strip_marks(run)
            if folded:
                tokens.append(folded)
    return tokens


MAX_PASSAGE_TERMS = 512


def passage_terms(value: object, *, cjk_chars: int, latin_chars: int) -> list[str]:
    """Distinct fragments long enough to tell one passage from another.

    Every window of ``cjk_chars`` letters inside a CJK run, and every
    other word with at least ``latin_chars`` letters, in the order they
    occur and normalized like ``search_tokens``, so each fragment can be
    looked up in the FTS index as it stands. Marks inside a CJK run (the
    katakana middle dot) split it: a window never spans one. At most
    ``MAX_PASSAGE_TERMS`` are returned: the callers read chat messages,
    which are far shorter.
    """
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    terms: dict[str, None] = {}
    for run in _TOKEN_RE.findall(text):
        if _CJK_RUN_RE.match(run):
            for part in "".join(ch if ch.isalpha() else " " for ch in run).split():
                for start in range(len(part) - cjk_chars + 1):
                    terms[part[start:start + cjk_chars]] = None
        elif sum(1 for ch in run if ch.isalpha()) >= latin_chars:
            folded = _strip_marks(run)
            if folded:
                terms[folded] = None
        if len(terms) >= MAX_PASSAGE_TERMS:
            break
    return list(terms)[:MAX_PASSAGE_TERMS]


def passage_view(value: object) -> str:
    """Text normalized the way ``passage_terms`` normalizes CJK fragments."""
    return unicodedata.normalize("NFKC", str(value or "")).casefold()


def coverage_tokens(value: str) -> list[str]:
    """Keep Hangul words intact when deciding whether an FTS candidate qualifies."""
    return _bounded_tokens(unglued_tokens(value, unigrams=False, whole_hangul=True))


def query_tokens(value: object, *, unigrams: bool = False, unglued: bool = False) -> list[str]:
    """Distinct query tokens, at most ``MAX_QUERY_TOKENS`` of them.

    A long query is sampled across its whole length rather than cut, since
    the term that matters may come last. ``unglued`` leaves out words glued
    to a symbol (see ``unglued_tokens``).
    """
    tokens = unglued_tokens(value, unigrams=unigrams) if unglued else search_tokens(value, unigrams=unigrams)
    return _bounded_tokens(tokens)


def _bounded_tokens(tokens: Iterable[str]) -> list[str]:
    unique = list(dict.fromkeys(tokens))
    if len(unique) <= MAX_QUERY_TOKENS:
        return unique
    last = len(unique) - 1
    return [unique[round(i * last / (MAX_QUERY_TOKENS - 1))] for i in range(MAX_QUERY_TOKENS)]


def fts_match_expression(value: object) -> str:
    """Build an FTS5 OR-query from user text; empty when nothing is indexable.

    Every token is double-quoted, so FTS operators typed by the user (``AND``,
    ``NEAR``, ``*``, column filters) stay literal.
    """
    tokens = [t for t in query_tokens(value, unigrams=True) if '"' not in t]
    return " OR ".join(f'"{token}"' for token in tokens)
