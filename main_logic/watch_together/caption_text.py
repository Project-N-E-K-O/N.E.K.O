"""Cheap text eligibility shared by the selected track and the background reviewer."""

import json
import re
import unicodedata
from typing import NamedTuple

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


def caption_payload(lines: tuple[str, ...]) -> str:
    return json.dumps({"captions": lines}, ensure_ascii=False, separators=(",", ":"))


_TRAILING = re.compile(r'''(?<![?!？！。.])([?!？！。.]+)[”’」』"'»]*$''')


def sentence_end(text: str) -> str:
    """Keep exact evidence, including closing quotes, on the wire."""
    match = _TRAILING.search(text.rstrip())
    if not match:
        return ""
    return "question" if "?" in match[1] or "？" in match[1] else "statement"


# A named reveal with an empty complement, not every emotional ellipsis.
# The native player already supplies the exact boundaries of adjacent cues.
_SUSPENSE = re.compile(
    r"(?P<head>(?:冠军|冠軍|赢家|贏家|获胜者|獲勝者|答案|结果|結果|真相|凶手|谜底|謎底)(?:就)?是"
    r"|(?:優勝者|勝者|答え|正解|犯人)は|(?:우승자|승자|정답|범인)[는은]"
    r"|\b(?:winner|answer|champion|culprit|result) is"
    r"|\b(?:ganador[a]?|campe[oó]n[a]?|respuesta|resultado) es"
    r"|\b(?:vencedor[a]?|campeã[o]?|resposta|resultado) é"
    r"|\b(?:победитель|ответ|чемпион|результат) (?:—|это))"
    r"\s*(?:…+|\.{3,})$", re.I,
)


def suspended_answer(text: str) -> str:
    match = _SUSPENSE.search(text.strip())
    return match["head"] if match else ""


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
_SELF_REFERENCE = re.compile(
    r"我(?:刚才|剛才|刚刚|剛剛|之前)[说說讲講]的|(?:さっき私が|私がさっき)言った|"
    r"(?:아까 내가|내가 아까) 한 말|when i said|i said earlier|earlier i said|"
    r"я (?:только что|раньше|ранее) сказал[а]?|cuando dije|dije antes|antes dije|"
    r"quando eu disse|eu disse antes|antes eu disse", re.I,
)
_PAIRS = {"「": "」", "『": "』", "“": "”", "«": "»", '"': '"'}


_WHO = {"who", "кто", "quem", "quién", "¿quién"}


def repeated_predicate(question: str, answer: str) -> tuple[str, str] | None:
    """Return the literal new prefix and unchanged predicate. Keep negation in the prefix."""
    def unquote(text):
        return text[1:-1] if _PAIRS.get(text[:1]) == text[-1:] else text

    ask, reply = unquote(question), unquote(answer)
    if not ask.endswith(("?", "？")) or not reply.endswith(("。", ".", "！", "!")):
        return None
    if ask.startswith(("谁", "誰")):
        gap, predicate = "", ask[1:-1]
        if not re.fullmatch(r"[\u3400-\u9fff]+", reply[:-1]) or "谁" in reply or "誰" in reply:
            return None
    else:
        word, gap, predicate = ask[:-1].partition(" ")
        if word.casefold() not in _WHO or not re.fullmatch(r"[^\W\d_]+(?: [^\W\d_]+)*", reply[:-1]):
            return None
        if any(part.casefold() in _WHO for part in reply[:-1].split()):
            return None
    if not predicate:
        return None
    prefix, _, tail = reply[:-1].rpartition(gap + predicate)
    return (prefix, predicate) if prefix and not tail else None


def dialogue_body(text: str) -> str:
    """Remove one explicit dialogue label for contradiction checks only."""
    match = _SPEAKER.fullmatch(text.strip())
    return match[2] if match else text


class _QuoteSource(NamedTuple):
    speaker: str
    words: str
    origin: int | None
    payoff: str

    def contradicts_citation(self, cue: str) -> bool:
        """Whether the quoted statement belongs to another named speaker."""
        cited = _SPEAKER.fullmatch(cue.strip())
        if not cited or cited[1].casefold() == self.speaker.casefold() or sentence_end(cited[2]) != "statement":
            return False
        statement = _comparable(cited[2]).rstrip("。.!").rstrip()
        if _PAIRS.get(statement[:1]) == statement[-1:]:
            statement = statement[1:-1].rstrip("。.!").rstrip()
        return statement == _comparable(self.words)


def _quote_source(lines: tuple[str, ...]) -> _QuoteSource | None:
    """A named first-person quote and any uniquely verifiable original cue."""
    text = lines[-1]
    current = _SPEAKER.fullmatch(text.strip())
    if not current:
        return None
    speaker, body = current.groups()
    marker = _SELF_REFERENCE.match(body)
    if not marker:
        return None
    cited = body[marker.end():].lstrip(" ,，")
    closer = _PAIRS.get(cited[:1])
    if not closer:
        return None
    words, end, payoff = cited[1:].partition(closer)
    words = words.rstrip("。.!！")
    if (not end or not any(c.isalnum() for c in payoff)
            or not 6 <= sum(c.isalnum() for c in words) <= 64):
        return None
    return _QuoteSource(speaker, words, _origin(lines, speaker, words), payoff)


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
    source = _quote_source(lines)
    return source.origin if source else None


def shared_prefix(text: str, cues: tuple[str, ...]) -> str:
    """Longest literal prefix in one individual cue, never across cue boundaries."""
    while text and not any(text in cue for cue in cues):
        text = text[:-1]
    return text


def _claims_topic(statement: str, words: str, other_words: str, *, direct_object: bool = False) -> bool:
    # Resolve a possessive against the source itself. A model can quote the
    # bystander's name instead of the topic without changing the spoken claim.
    links = ("的", "の", "의 ", "'s ", "’s ")
    for link in links + (("把", "将", "將") if direct_object else ()):
        if not statement.startswith(link):
            continue
        topic = shared_prefix(statement[len(link):].lstrip(), (words,))
        return sum(c.isalnum() for c in topic) >= 2 and topic.strip() not in other_words
    return False


def contradicts_speaker(lines: tuple[str, ...], setup: int, line: str, now: str) -> bool:
    """Judge explicit attribution from played cues. Never grant authority to a model's relation label."""
    source = _quote_source(lines)
    if not source:
        return False
    # A question or a two-person joke cannot legitimize a false citation.
    if source.contradicts_citation(lines[setup]):
        return True

    spoken = _comparable(line)
    if _comparable(source.speaker) in spoken or "?" in spoken:
        return False

    # A distant original needs a unique match. The person making the
    # correction is known even if two speakers said the same thing.
    origin = source.origin
    start = 0 if origin is None else origin + 1
    original = lines[origin] if origin is not None else ""
    pair = _comparable(original + "\n" + lines[-1])
    for row in lines[start:-1]:
        other = _SPEAKER.fullmatch(row.strip())
        if not other:
            continue
        name = _comparable(other[1])
        if name in pair or not spoken.startswith(name):
            continue
        claim = spoken[len(name):].lstrip()
        changed = claim.startswith(("改口", "又改口"))
        if origin is not None:
            if changed or _claims_topic(claim, _comparable(source.words), _comparable(other[2])):
                return True
            continue

        # Don't invalidate an independent observation about another speaker.
        if not source.contradicts_citation(row) or any(
            name in _comparable(cue) for cue in lines[:-1] if cue != row
        ):
            continue
        if changed:
            return True
        detail = _comparable(now)
        if detail in _comparable(source.payoff) and detail in claim and detail not in _comparable(row):
            if _claims_topic(claim, _comparable(lines[setup]), _comparable(other[2]), direct_object=True):
                return True
    return False
