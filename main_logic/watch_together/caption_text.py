"""Cheap text eligibility shared by the selected track and the background reviewer."""

import json
import re
import unicodedata

from config.prompts.prompts_watch_together import WATCH_TOGETHER_PLAYED_CAPTIONS

CAPTION_TOKENS = 1024

# Obvious protocol markers and character placeholders can change the meaning
# of a wire message. Captions never get a tool, execution or dispatch path.
_DIRECTIVE = re.compile(
    r"\{(?:master|lanlan)_name\}|(?:^|\s)(?:system|assistant|developer)\s*:|"
    r"ignore\b.{0,48}\b(?:instructions?|rules?|prompt)\b|system prompt|"
    r"(?:忽略|无视|绕过).{0,16}(?:指令|提示|规则)|系统提示|调用工具|"
    r"(?:call|use|run)\s+(?:the\s+)?tool\b|tool[_ ]?(?:calls?|use)|function_call|"
    r"<[/|]?(?:tool|system|assistant)|https?://",
    re.I | re.S,
)


def unsupported(text: str) -> bool:
    return any(unicodedata.category(c) in {"Cf", "Cs"} for c in text) or bool(
        _DIRECTIVE.search(unicodedata.normalize("NFKC", text))
    )


def citation_width(text: str) -> int:
    """Count letters and digits only up to the two normally needed for an excerpt."""
    chars = (c for c in text if c.isalnum())
    if next(chars, None) is None:
        return 0
    return 1 if next(chars, None) is None else 2


def caption_payload(lines: tuple[str, ...]) -> str:
    payload = json.dumps({"captions": lines}, ensure_ascii=False, separators=(",", ":"))
    return WATCH_TOGETHER_PLAYED_CAPTIONS.format(payload=payload.replace("=", r"\u003d"))


_TRAILING = re.compile(r'''(?<![?!？！。.])([?!？！。.]+)[”’」』"'»]*$''')


def sentence_end(text: str) -> str:
    """Keep exact evidence, including closing quotes, on the wire."""
    match = _TRAILING.search(text.rstrip())
    if not match:
        return ""
    return "question" if "?" in match[1] or "？" in match[1] else "statement"


def suspended_answer(text: str) -> str:
    """Use an unfinished turn to wait for the adjacent reveal, in any language."""
    text = text.rstrip()
    if not text.endswith(("…", "...")):
        return ""
    head = text.rstrip("….").rstrip()
    return head if any(char.isalnum() for char in head) else ""


def _writing_systems(row: str) -> set[str]:
    """Classify scripts only; never normalize, translate or modify a citation."""
    scripts = {unicodedata.name(c, "").partition(" ")[0] for c in row if c.isalpha()}
    # Japanese can use both kana forms, kanji and a shared prolonged sound
    # mark. The mark or bare Han alone cannot establish a kana-bearing row.
    if scripts & {"HIRAGANA", "KATAKANA"}:
        scripts.difference_update({"HIRAGANA", "KATAKANA", "KATAKANA-HIRAGANA", "CJK"})
        scripts.add("KANA")
    return scripts


def separate_rows(caption: str) -> tuple[tuple[str, set[str]], ...]:
    """Two non-overlapping writing systems, in their original display order."""
    rows = caption.splitlines()
    if len(rows) != 2:
        return ()
    left, right = (_writing_systems(dialogue_body(row)) for row in rows)
    if not left or not right or not left.isdisjoint(right):
        return ()
    return ((rows[0], left), (rows[1], right))


def paired_reveal(question: str, pending: str, answer: str) -> tuple[tuple[str, str], ...]:
    """Parallel rows in one native track. Never infer a translation or a new citation."""
    rows = [separate_rows(text) for text in (question, pending, answer)]
    if not all(rows):
        return ()
    matched = []
    labeled = re.search(r"[:：]", pending + answer)
    for (ask, first), (intro, second), (name, last) in zip(*rows):
        if labeled:
            # Both languages must independently attribute both halves to
            # the same speaker. A label cannot supply a missing script.
            lead, end = _SPEAKER.fullmatch(intro), _SPEAKER.fullmatch(name)
            if not lead or not end or lead[1] != end[1]:
                return ()
            intro, name = lead[2], end[2]
            if _writing_systems(intro) != second or _writing_systems(name) != last:
                return ()
        head = suspended_answer(intro)
        if (not head or sentence_end(ask) != "question" or sentence_end(name) != "statement"
                or name.rstrip().endswith("...") or re.search(r"[:：]", ask + intro + name)
                or len(first) != 1 or not first == second == last):
            return ()
        matched.append((head, name))
    return tuple(matched)


# Keep short exchanges together. A longer gap requires a literal self-reference,
# never just a pronoun, punchline, similar name or recurring catchphrase.
NEARBY_SECONDS = 30
_SPEAKER = re.compile(r"([^\W\d_]{2,24}(?: [^\W\d_]{1,24})?)[:：] *([^:\n：]+)")
_PAIRS = {"「": "」", "『": "』", "“": "”", "«": "»", '"': '"'}


def dialogue_body(text: str) -> str:
    """Remove one explicit dialogue label for contradiction checks only."""
    match = _SPEAKER.fullmatch(text.strip())
    return match[2] if match else text


def _comparable(text: str) -> str:
    """Use folded text only to veto ambiguous evidence, never to grant a citation."""
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _origin(lines: tuple[str, ...], speaker: str, words: str) -> int | None:
    # Do not pick between two versions, two speakers, or a later correction.
    folded = tuple(_comparable(text) for text in lines[:-1])
    phrase = _comparable(words)
    actor = _comparable(speaker)
    matches = [i for i, text in enumerate(folded) if phrase in text]
    if len(matches) != 1:
        return None
    index = matches[0]
    earlier = _SPEAKER.fullmatch(lines[index].strip())
    if (not earlier or earlier[1] != speaker or sentence_end(earlier[2]) != "statement"
            or earlier[2][:-1] != words or any(actor in row for row in folded[index + 1:])):
        return None
    return index


def callback_index(lines: tuple[str, ...]) -> int | None:
    """Recover a unique literal quotation from the same named speaker."""
    if len(lines) < 2:
        return None
    current = _SPEAKER.fullmatch(lines[-1].strip())
    if not current:
        return None
    speaker, body = current.groups()
    # A lone quotation with a new payoff can establish a callback.
    # Multiple or unclosed quotations cannot identify one unique source.
    marks = [(i, c) for i, c in enumerate(body) if c in _PAIRS or c in _PAIRS.values()]
    if len(marks) != 2 or _PAIRS.get(marks[0][1]) != marks[1][1]:
        return None
    start, end = marks[0][0], marks[1][0]
    words = body[start + 1:end].rstrip("。.!！")
    if not 6 <= sum(c.isalnum() for c in words) <= 64 or not any(c.isalnum() for c in body[end + 1:]):
        return None
    return _origin(lines, speaker, words)
