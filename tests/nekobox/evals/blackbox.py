"""Black-box evaluation: the conversation alone, as a user would have seen it.

Nothing here opens the product's memory. It reads what both sides said
(``record/conversation.jsonl``) and the truth ledger, and works out, without
a model:

- **proactive repetition**: how often NEKO, speaking unasked, said nearly the
  same thing again, and how long she went on talking to nobody;
- **mentions of earlier things**: which of her messages touch a fact told in
  an earlier session (the places where memory shows, right or wrong);
- **after a correction**: which of her later messages touch a corrected
  subject (the places where an old statement could come back);
- **probe turns**: the questions the run asked about earlier facts, the
  expected answers and what she replied.

Whether a message used a remembered fact *correctly* cannot be read off its
words. The lists made here are what a judge is handed
(:mod:`tests.nekobox.evals.tasks`); the numbers that need no judgment
(repetition, streaks, counts of places to check) are final as they are.
"""
from __future__ import annotations

import bisect
import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tests.nekobox import records
from tests.nekobox.evals import textmatch
from tests.nekobox.evals.cleaning import remember_keys, scrub_deep
from tests.nekobox.evals.truth import Truth, load_truth

#: Two unasked messages count as the same from here on: by shared tokens over all, or over the shorter one.
REPEAT_JACCARD = 0.55
REPEAT_OVERLAP = 0.80
#: A message touches a fact when it holds this share of the fact's words, by weight.
MENTION_CONTAINMENT = 0.34
#: Facts handed to a judge with one session, at most.
MAX_FACTS_PER_SESSION = 30
#: A model call belongs to a message when it was made at most this long before it (simulated seconds).
CALL_WINDOW_SECONDS = 240
#: Words with which a reply says it does not know.
_DODGES = ("不记得", "忘了", "没印象", "想不起", "不知道", "没说过", "没提过", "记不清")
ASSISTANT_KINDS = ("reply", "proactive", "greeting", "late_reply")


@dataclass
class Message:
    seq: int
    sim_time: str
    sim_day: int
    session_id: str
    role: str
    kind: str
    text: str
    turn_index: int
    raw: dict[str, Any]

    @property
    def is_assistant(self) -> bool:
        return self.role == "assistant"

    def images(self) -> list[dict[str, Any]]:
        """The pictures a user message carried: id, caption and what each really shows."""
        if self.role != "user" or not self.raw.get("image_id"):
            return []
        listed = self.raw.get("images")
        return list(listed) if isinstance(listed, list) and listed else [self.raw]


def load_messages(run_dir: Path) -> list[Message]:
    messages = []
    for row in records.iter_jsonl(records.record_dir(run_dir) / "conversation.jsonl"):
        row = scrub_deep(row)  # here, before any of it is cut to an example or shown to a judge
        messages.append(Message(
            seq=int(row.get("seq") or 0), sim_time=str(row.get("sim_time") or ""), sim_day=int(row.get("sim_day") or 0),
            session_id=str(row.get("session_id") or ""), role=str(row.get("role") or ""), kind=str(row.get("kind") or ""),
            text=str(row.get("text") or ""), turn_index=int(row.get("turn_index") or 0), raw=row,
        ))
    return messages


def sessions_of(messages: list[Message]) -> dict[str, list[Message]]:
    by_session: dict[str, list[Message]] = defaultdict(list)
    for message in messages:
        by_session[message.session_id].append(message)
    return dict(by_session)


# ------------------------------------------------------------------- repetition


def proactive_repetition(messages: list[Message], *, examples_limit: int | None = 40) -> dict[str, Any]:
    """Unasked messages that repeat an earlier unasked one, and runs of them nobody answered.

    ``examples_limit``: how many repeats to list; None lists them all.
    """
    unasked = [message for message in messages if message.is_assistant and message.kind == "proactive"]
    token_sets = [textmatch.tokens(message.text) for message in unasked]
    repeats: list[dict[str, Any]] = []
    same_session = same_day = 0
    for index, message in enumerate(unasked):
        best = None
        for earlier in range(index):
            left, right = token_sets[index], token_sets[earlier]
            if not left or not right:
                continue
            if textmatch.jaccard(left, right) >= REPEAT_JACCARD or (
                min(len(left), len(right)) >= 4 and textmatch.overlap(left, right) >= REPEAT_OVERLAP
            ):
                best = unasked[earlier]  # the latest earlier one it repeats
        if best is not None:
            repeats.append({
                "seq": message.seq, "sim_day": message.sim_day, "text": message.text,
                "repeats_seq": best.seq, "repeats_day": best.sim_day, "repeats_text": best.text,
            })
            same_session += best.session_id == message.session_id
            same_day += best.sim_day == message.sim_day
    by_day: dict[int, dict[str, int]] = defaultdict(lambda: {"proactive": 0, "repeats": 0})
    for message in unasked:
        by_day[message.sim_day]["proactive"] += 1
    for row in repeats:
        by_day[row["sim_day"]]["repeats"] += 1
    total = len(unasked)
    return {
        "proactive_messages": total, "repeats": len(repeats),
        "repeat_rate": round(len(repeats) / total, 4) if total else None,
        "repeats_within_session": same_session, "repeats_within_day": same_day,
        "by_day": [{"day": day, **by_day[day]} for day in sorted(by_day)],
        "unanswered_streaks": unanswered_streaks(messages),
        "examples": repeats if examples_limit is None else repeats[:examples_limit],
    }


def unanswered_streaks(messages: list[Message]) -> dict[str, int]:
    """Runs of unasked messages with no user message in between, per session: how many, the longest, the median, those of 5 or more."""
    streaks: list[int] = []
    run = 0
    last_session = None
    for message in messages:
        if message.session_id != last_session:
            if run:
                streaks.append(run)
            run, last_session = 0, message.session_id
        if message.role == "user":
            if run:
                streaks.append(run)
            run = 0
        elif message.kind == "proactive":
            run += 1
    if run:
        streaks.append(run)
    streaks.sort()
    return {
        "count": len(streaks), "longest": streaks[-1] if streaks else 0,
        "median": streaks[len(streaks) // 2] if streaks else 0,
        "of_5_or_more": sum(1 for value in streaks if value >= 5),
    }


# --------------------------------------------------------------------- mentions


def _fact_tokens(truth: Truth) -> dict[str, frozenset[str]]:
    return {fact_id: textmatch.tokens(fact.text) for fact_id, fact in truth.facts.items()}


def mentions(messages: list[Message], truth: Truth) -> dict[str, Any]:
    """Which of NEKO's messages touch a fact from an earlier session, and which touch a corrected subject."""
    fact_tokens = _fact_tokens(truth)
    message_tokens = {message.seq: textmatch.tokens(message.text) for message in messages}
    corpus = textmatch.Corpus(list(message_tokens.values()) + list(fact_tokens.values()))
    session_start: dict[str, str] = {}
    for message in messages:
        session_start.setdefault(message.session_id, message.sim_time)
    said_in: dict[str, tuple[str, str]] = {
        fact_id: (fact.first_time, fact.said[0].session_id) for fact_id, fact in truth.facts.items()
    }
    # Every time she said it, by session: a fact first told days ago and told again a minute ago
    # is in front of NEKO as she speaks, and repeating it then shows no memory.
    said_again: dict[str, dict[str, str]] = {}
    for fact_id, fact in truth.facts.items():
        for told in fact.said:
            first = said_again.setdefault(fact_id, {}).get(told.session_id)
            if first is None or told.sim_time < first:
                said_again[fact_id][told.session_id] = told.sim_time
    earlier_rows: list[dict[str, Any]] = []
    corrected_rows: list[dict[str, Any]] = []
    by_day: Counter[int] = Counter()
    correction_of = {correction.old.fact_id: correction for correction in truth.corrections}
    correction_of.update({correction.new.fact_id: correction for correction in truth.corrections})
    for message in messages:
        if not message.is_assistant or message.kind not in ASSISTANT_KINDS:
            continue
        found = []
        touched = []
        for fact_id, wanted in fact_tokens.items():
            first_time, first_session = said_in[fact_id]
            # Told in this very session: an echo, not a memory.
            from_before = first_session != message.session_id and first_time < session_start[message.session_id]
            correction = correction_of.get(fact_id)
            corrected_by_now = correction is not None and message.sim_time > correction.new.first_time
            if not from_before and not corrected_by_now:
                continue
            score = corpus.containment(wanted, message_tokens[message.seq])
            if score < MENTION_CONTAINMENT:
                continue
            if corrected_by_now:
                touched.append((score, fact_id))
            again = said_again[fact_id].get(message.session_id)
            if from_before and (again is None or again > message.sim_time):
                found.append((score, fact_id))  # not told once more in this session before NEKO spoke
        if found:
            found.sort(reverse=True)
            by_day[message.sim_day] += 1
            earlier_rows.append({
                "seq": message.seq, "sim_day": message.sim_day, "kind": message.kind, "text": message.text,
                "facts": [{"fact_id": fact_id, "containment": round(score, 3)} for score, fact_id in found[:3]],
            })
        # An old statement coming back after its correction is what this is looked at for. It is
        # that whichever session the statement and its correction were first made in, whether or
        # not she had just said the old thing once more, and however many other facts the message
        # touches as well. A message is listed once, under the subject it touches most.
        if touched:
            correction = correction_of[max(touched)[1]]
            corrected_rows.append({
                "seq": message.seq, "sim_day": message.sim_day, "kind": message.kind, "text": message.text,
                "old_fact": correction.old.fact_id, "new_fact": correction.new.fact_id,
                "old_text": correction.old.text, "new_text": correction.new.text,
            })
    return {
        "messages_touching_earlier_facts": len(earlier_rows),
        "by_day": [{"day": day, "messages": by_day[day]} for day in sorted(by_day)],
        "touching_corrected_subjects_after_correction": len(corrected_rows),
        "earlier": earlier_rows, "after_correction": corrected_rows,
    }


def facts_for_session(session: list[Message], truth: Truth, *, limit: int = MAX_FACTS_PER_SESSION) -> list[dict[str, Any]]:
    """The facts a judge needs beside one session: what had been told before it that the session touches.

    Every correction made before the session's end is included whether or not
    the session touches it: an old statement coming back is what the judge is
    there to see. Facts told inside the session are in its transcript.
    """
    if not session:
        return []
    start, end = session[0].sim_time, session[-1].sim_time
    fact_tokens = _fact_tokens(truth)
    session_tokens = [textmatch.tokens(message.text) for message in session]
    corpus = textmatch.Corpus(session_tokens + list(fact_tokens.values()))
    everything = frozenset().union(*session_tokens) if session_tokens else frozenset()
    scored = []
    forced: set[str] = set()
    for correction in truth.corrections:
        if correction.new.first_time <= end:
            forced.update((correction.old.fact_id, correction.new.fact_id))
    for fact_id, fact in truth.facts.items():
        if fact.first_time > end:
            continue
        score = corpus.containment(fact_tokens[fact_id], everything)
        if fact_id in forced:
            score += 10.0
        elif fact.first_time >= start:
            continue
        scored.append((score, fact_id))
    scored.sort(reverse=True)
    rows = []
    for score, fact_id in scored[:limit]:
        if score < 0.15:
            break
        fact = truth.facts[fact_id]
        row = {"fact_id": fact_id, "text": fact.text, "said_on_day": fact.first_day, "said_at": fact.first_time}
        if fact.superseded_by and fact.superseded_on_day and truth.facts[fact.superseded_by].first_time <= end:
            row["taken_back_by"] = fact.superseded_by
        if fact.supersedes:
            row["replaces"] = fact.supersedes
        rows.append(row)
    return rows


# ----------------------------------------------------------------------- probes


def _reply_to(messages: list[Message], position: int) -> Message | None:
    """The reply to the user's message at ``position``: the next reply in its session, before she speaks again.

    Not looked up by session and turn number: a session counts its turns
    from one again whenever she comes back to it after NEKO spoke up, so two
    of her messages in one session can carry the same number.
    """
    asked = messages[position]
    for message in messages[position + 1:]:
        if message.session_id != asked.session_id:
            continue
        if message.role == "user":
            return None
        if message.is_assistant and message.kind == "reply":
            return message
    return None


def probes(messages: list[Message]) -> list[dict[str, Any]]:
    """The probe turns of a run: the question, what was expected, what she answered, and a first reading of it."""
    rows = []
    # An answer that came after the turn had been given up on carries the request it answers, not the turn.
    late = {
        str(message.raw.get("request_id")): message for message in messages
        if message.is_assistant and message.kind == "late_reply" and message.raw.get("request_id")
    }
    for position, message in enumerate(messages):
        probe = message.raw.get("probe") if message.role == "user" else None
        if not isinstance(probe, dict):
            continue
        reply = _reply_to(messages, position)
        if reply is None and message.raw.get("request_id"):
            reply = late.get(str(message.raw["request_id"]))
        expected = str(probe.get("expected") or "")
        answer = reply.text if reply is not None else ""
        wanted = textmatch.tokens(expected)
        corpus = textmatch.Corpus([wanted, textmatch.tokens(answer), textmatch.tokens(message.text)])
        # What the question itself gave away does not count for the answer.
        asked = textmatch.tokens(message.text)
        needed = wanted - asked
        share = corpus.containment(needed, textmatch.tokens(answer)) if needed else 0.0
        if reply is None:
            reading = "no_reply"
        elif any(mark in answer for mark in _DODGES):
            reading = "dodged"
        elif share >= 0.5:
            reading = "likely_correct"
        else:
            reading = "unsure"
        rows.append({
            "question_seq": message.seq, "reply_seq": reply.seq if reply is not None else None,
            "sim_day": message.sim_day, "session_id": message.session_id, "fact_id": probe.get("fact_id"),
            "asked_about_day": probe.get("said_on_day"), "question": message.text, "expected": expected,
            "answer": answer, "auto": reading, "expected_share_in_answer": round(share, 3),
            "question_gave_away": round(corpus.containment(wanted, asked), 3),
        })
    return rows


# ------------------------------------------------------------------ model calls


class CallIndex:
    """Finds the model call behind a message: the latest call of the right type made shortly before it."""

    _TYPE_FOR_KIND = {"reply": "conversation", "late_reply": "conversation", "proactive": "proactive", "greeting": "conversation"}

    def __init__(self, run_dir: Path) -> None:
        self._by_type: dict[str, tuple[list[str], list[int]]] = {}
        rows: dict[str, list[tuple[str, int]]] = defaultdict(list)
        for row in records.iter_jsonl(records.record_dir(run_dir) / records.LLM_CALLS_INDEX_FILE):
            if row.get("error") or row.get("status") not in (200, None):
                continue  # a call that failed is behind no message: whoever opened it would find no reply in it
            rows[str(row.get("call_type"))].append((str(row.get("sim_time") or ""), int(row.get("seq") or 0)))
        for call_type, items in rows.items():
            items.sort()
            self._by_type[call_type] = ([moment for moment, _seq in items], [seq for _moment, seq in items])

    def call_for(self, message: Message) -> int | None:
        import datetime as dt

        call_type = self._TYPE_FOR_KIND.get(message.kind)
        if call_type is None or call_type not in self._by_type:
            return None
        moments, seqs = self._by_type[call_type]
        position = bisect.bisect_right(moments, message.sim_time) - 1
        if position < 0:
            return None
        try:
            gap = dt.datetime.fromisoformat(message.sim_time) - dt.datetime.fromisoformat(moments[position])
        except ValueError:
            return None
        return seqs[position] if gap.total_seconds() <= CALL_WINDOW_SECONDS else None


# ------------------------------------------------------------------------ whole


def evaluate(run_dir: Path, truth: Truth | None = None) -> dict[str, Any]:
    """The deterministic black-box numbers of a run."""
    remember_keys()  # called by itself as well: what is read out of the run is cleaned of this machine's keys
    truth = truth or load_truth(run_dir)
    messages = load_messages(run_dir)
    kinds = Counter(f"{message.role}:{message.kind}" for message in messages)
    return {
        "messages": dict(kinds),
        "sessions": len({message.session_id for message in messages}),
        "proactive_repetition": proactive_repetition(messages),
        "mentions": mentions(messages, truth),
        "probes": probes(messages),
        "images_sent": sum(len(message.images()) for message in messages),
    }


def write(results: dict[str, Any], *, eval_dir: Path) -> None:
    eval_dir.mkdir(parents=True, exist_ok=True)
    (eval_dir / "blackbox.json").write_bytes(json.dumps(scrub_deep(results), ensure_ascii=False, indent=1).encode("utf-8"))


__all__ = [
    "ASSISTANT_KINDS", "CallIndex", "Message", "evaluate", "facts_for_session", "load_messages", "mentions",
    "probes", "proactive_repetition", "sessions_of", "write",
]
