"""Does this text say that fact? A lexical matcher for short Chinese statements.

The white-box evaluation asks, for a fact the simulated user told and a
memory entry the product wrote, whether the entry holds the fact. The two
are never the same string: the product rewrites what it hears, splits one
statement into several entries and merges several into one.

This module scores by *containment*: how much of what the fact says is in
the entry, counted in weighted tokens.

- A text is cut into units: one CJK character, or one run of letters or
  digits. Its tokens are the pairs of units that stand next to each other,
  plus every run of digits or letters on its own (numbers and names carry a
  fact).
- Numbers written in Chinese are turned into digits first, on both sides, so
  a weight spelled out and the same weight in digits meet.
- A token weighs by how rare it is in the corpus it is matched against
  (every memory entry and every fact is a document): the user's name is in
  every entry and weighs next to nothing, the name of a thing weighs a lot.

Nothing here calls a model, and the same input always gives the same score.
What a lexical score cannot see (a paraphrase that shares no words, a
negation) is why the evaluation has three bands and hands the middle one to
a judge; see :mod:`tests.nekobox.evals.whitebox`.
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from typing import Iterable

_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_SMALL_UNITS = {"十": 10, "百": 100, "千": 1000}
_NUMERAL_RUN = re.compile("[零〇一二两三四五六七八九十百千万]+")
_UNIT = re.compile(r"[0-9]+(?:\.[0-9]+)?|[a-z]+|[㐀-䶿一-鿿぀-ヿ]")
_SEGMENT = re.compile(r"[0-9a-z㐀-䶿一-鿿぀-ヿ.]+")
#: Characters that carry no content of their own. A pair made of two of them is not a token.
_FUNCTION_CHARS = frozenset("的了是在有和就都也还不很吗呢吧啊呀哦嗯着过把被给跟与及或而但这那个么之其")


def chinese_number(run: str) -> int | None:
    """The value of a run of Chinese numerals, or None when it is not a number as people write one.

    Reads both ways of writing: place by place and digit by digit. A run that
    mixes them in a way no number is written gives None and is left as it stands.
    """
    # 逐位写法：三千二百、十五、二十；逐字写法：二〇二七；不成数的：十百。
    if not run:
        return None
    if all(char in _DIGITS for char in run):
        if len(run) == 1:
            return _DIGITS[run]
        return int("".join(str(_DIGITS[char]) for char in run))
    total = 0
    section = 0
    digit: int | None = None
    last_unit = 10 ** 9
    for char in run:
        if char in _DIGITS:
            if digit is not None and _DIGITS[char] != 0 and digit != 0:
                return None  # two digits in a row inside a place-value number
            digit = _DIGITS[char]
        elif char in _SMALL_UNITS:
            unit = _SMALL_UNITS[char]
            if unit >= last_unit:
                return None  # places must go down: "十百" is no number
            section += (1 if digit is None else digit) * unit
            digit = None
            last_unit = unit
        else:  # 万
            section += digit or 0
            if section == 0:
                return None
            total += section * 10000
            section = 0
            digit = None
            last_unit = 10 ** 9
    return total + section + (digit or 0)


def normalize(text: str) -> str:
    """Lower case, full-width folded to half-width, Chinese numerals as digits."""
    text = unicodedata.normalize("NFKC", str(text or "")).lower()

    def replace(match: re.Match[str]) -> str:
        value = chinese_number(match.group(0))
        return match.group(0) if value is None else str(value)

    return _NUMERAL_RUN.sub(replace, text)


def _placed_tokens(normal: str) -> Iterable[tuple[str, int]]:
    """Every token of a normalised text with the place it starts at."""
    for segment in _SEGMENT.finditer(normal):
        units = [(unit.group(0), segment.start() + unit.start()) for unit in _UNIT.finditer(segment.group(0))]
        for unit, start in units:
            if unit[0].isascii():
                yield "#" + unit, start
        if len(units) == 1 and not units[0][0][0].isascii():
            yield units[0]
        for (left, start), (right, follows) in zip(units, units[1:]):
            if left in _FUNCTION_CHARS and right in _FUNCTION_CHARS:
                continue
            if start + len(left) != follows:
                continue  # a full stop between them: they are not neighbours
            yield left + right, start


def tokens(text: str) -> frozenset[str]:
    """The tokens of a text: pairs of neighbouring units, and each run of digits or letters by itself."""
    return frozenset(token for token, _start in _placed_tokens(normalize(text)))


class Corpus:
    """Token weights from a set of documents: the rarer a token, the more it says."""

    def __init__(self, documents: Iterable[frozenset[str]]) -> None:
        self._document_count = 0
        self._frequency: Counter[str] = Counter()
        for document in documents:
            self._document_count += 1
            self._frequency.update(document)

    def weight(self, token: str) -> float:
        """Inverse document frequency, never below zero; a token no document has weighs most."""
        return math.log((self._document_count + 1.0) / (self._frequency.get(token, 0) + 0.5))

    def weigh(self, token_set: Iterable[str]) -> float:
        # Summed exactly: a set is walked in an order that changes from one process to the next,
        # and a plain sum of the same weights in another order can differ in its last digit. A
        # fact that an entry holds in full would then score 1.0 in one run and a hair more in another.
        return math.fsum(self.weight(token) for token in token_set)

    def containment(self, wanted: frozenset[str], inside: frozenset[str]) -> float:
        """The share of ``wanted`` that ``inside`` holds, by weight. 0.0 when ``wanted`` is empty."""
        total = self.weigh(wanted)
        if total <= 0.0:
            return 0.0
        return self.weigh(wanted & inside) / total


_SENTENCE = re.compile("[^。！？；!?;\n]+[。！？；!?;\n]?")


def _raw_offset(text: str, normal_position: int) -> int:
    """Where in ``text`` the character at ``normal_position`` of its normalised form comes from.

    Normalising changes lengths (a spelled-out number becomes a few digits),
    so a position in one is not a position in the other. The normalised
    length of a prefix grows with the prefix; the shortest prefix that
    reaches the position is found by halving.
    """
    low, high = 0, len(text)
    while low < high:
        middle = (low + high) // 2
        if len(normalize(text[:middle])) < normal_position:
            low = middle + 1
        else:
            high = middle
    return low


def _around(sentence: str, wanted: frozenset[str], room: int) -> tuple[str, bool, bool]:
    """``room`` characters of an overlong sentence, around the place where it first shares something with ``wanted``.

    The piece, and whether something was cut off before it and after it.
    What it shares is found the way the sentence was chosen, token by token:
    a number is one as a whole, 52 is neither in 1520 nor in 52.5.
    """
    normal = normalize(sentence)
    position = min((start for token, start in _placed_tokens(normal) if token in wanted), default=0)
    position = _raw_offset(sentence, position)
    start = max(0, min(position - room // 3, len(sentence) - room))
    return sentence[start: start + room].strip(), start > 0, start + room < len(sentence)


def excerpt(text: str, wanted: frozenset[str], *, max_chars: int = 420) -> str:
    """The sentences of a long text that share the most tokens with ``wanted``, in their order, up to ``max_chars``.

    A text that fits is returned whole. Where sentences were left out between
    two that were kept, an ellipsis stands. A sentence that shares something
    and is too long for the room that is left is cut to the part around what
    it shares, not left out. When no sentence shares anything, the start of
    the text is what is shown.
    """
    if len(text) <= max_chars:
        return text
    sentences = [match.group(0) for match in _SENTENCE.finditer(text)]
    scored = sorted(
        ((len(wanted & tokens(sentence)), -index) for index, sentence in enumerate(sentences)), reverse=True,
    )
    chosen: dict[int, tuple[str, bool, bool]] = {}
    used = 0
    for shared, negative_index in scored:
        index = -negative_index
        # Every piece is counted with a mark before it and one after it: where it was cut, or
        # where what stood next to it was left out.
        room = max_chars - used - 2
        if shared == 0 or room < 40:
            continue
        chosen[index] = (sentences[index].strip(), False, False) if len(sentences[index]) <= room else _around(sentences[index], wanted, room)
        used += len(chosen[index][0]) + 2
    if not chosen:
        return text[: max_chars - 1] + "…"
    parts: list[str] = []
    last = -1
    for index in sorted(chosen):
        piece, cut_before, cut_after = chosen[index]
        if (index != last + 1 or cut_before) and (not parts or parts[-1] != "…"):
            parts.append("…")
        parts.append(piece)
        if cut_after:
            parts.append("…")
        last = index
    if last != len(sentences) - 1 and parts[-1] != "…":
        parts.append("…")
    return "".join(parts)


def jaccard(left: frozenset[str], right: frozenset[str]) -> float:
    """Shared tokens over all tokens of both; 0.0 when both are empty."""
    union = len(left | right)
    return len(left & right) / union if union else 0.0


def overlap(left: frozenset[str], right: frozenset[str]) -> float:
    """Shared tokens over the tokens of the smaller one: 1.0 when one text is inside the other."""
    smaller = min(len(left), len(right))
    return len(left & right) / smaller if smaller else 0.0


#: The function characters, for whoever counts characters rather than word pairs.
FUNCTION_CHARS = _FUNCTION_CHARS


__all__ = ["Corpus", "FUNCTION_CHARS", "chinese_number", "excerpt", "jaccard", "normalize", "overlap", "tokens"]
