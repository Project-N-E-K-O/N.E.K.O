"""Checking the truth ledger: did she really say what she reported saying, and nothing she left out?

The ledger is the evaluation's standard answer, and it rests on her own
word: with every message she names the facts it told. Two checks are made
here; neither changes the ledger (it stays append-only), they mark entries
and say how far to trust them.

Literal check (:func:`literal`, every evaluation, no model)
    For every entry of a calendar or persona fact: how many of the fact's
    characters are in the message she said it in. Under
    :data:`OVER_SHARE` the entry is marked as possibly reported without
    being said (most often: the message only touched the subject). And for
    every message: a fact of her calendar or card she did not report with
    it, most of whose word pairs are in it (:data:`UNDER_SHARE`), is marked
    as possibly said without being reported. Characters for the one, word
    pairs for the other: both lean towards marking less, since spoken
    Chinese says the same thing in few shared words, and a common character
    is in many a message by chance. A paraphrase shares few words, so
    a mark is a reason to look, not a finding: the report gives a second set
    of scores without the marked entries, to show whether the conclusions
    move, and the ledger is left as it is.

Model spot check (:func:`spot_check`, only when asked: a new model call)
    The messages with a mark, and one in ten of the others picked by a seed
    of the run's name, are put to a model one by one: the message as she
    said it, NEKO's line just before it (only to see what she is answering:
    "strawberries first" tells what she will plant only after "what will you
    plant?"), and a list of candidate facts; the model lists which of them
    the message tells, and which it tells in part. Against what she reported this gives the share
    of reported entries the message did not tell (over-reporting) and of
    told facts she did not report (under-reporting). Every call's tokens and
    cost go to ``eval/ledger_check_calls.jsonl``; the answers to
    ``eval/ledger_spot_check.jsonl``, and a message whose question is the
    same as before is not asked again.

Entries of other sources (what she made up on the spot, pictures, sources
added later) are not checked literally: their text is her own wording of
the message and shares little of it by design. The model check covers them.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import json
import random
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from tests.nekobox import llm, records
from tests.nekobox.evals import blackbox, textmatch, tasks as tasks_module
from tests.nekobox.evals.cleaning import remember_keys, scrub_deep, scrub_text
from tests.nekobox.llm import LlmCallRecord, LlmError
from tests.nekobox.model_config import ModelGroupConfig

#: An entry whose fact shares less than this of its characters with the message is marked (over-reported?).
OVER_SHARE = 0.2
#: A fact she did not report that shares at least this much of its wording with a message is marked (left out?).
UNDER_SHARE = 0.5
#: ... and at least this many word pairs: a fact of two characters is in many a message by chance.
UNDER_MIN_TOKENS = 2
#: Sources whose entries the literal check reads. Others are counted as not checked.
LITERAL_SOURCES = ("calendar", "persona")
#: Share of the messages without a mark that the spot check takes as well.
RANDOM_SHARE = 0.1
#: Calendar days before a message's own whose facts are candidates of the spot check.
CANDIDATE_DAYS_BEFORE = 2
MAX_CANDIDATES = 80
SPOT_FILE = "ledger_spot_check.jsonl"
CALLS_FILE = "ledger_check_calls.jsonl"

#: The question as the model is asked it. Raised when it changes: an answer to another question is asked again.
PROMPT_VERSION = 2
_PROMPT = (
    "你在核对一份记录。一位用户给她的 AI 伴侣发了一条消息（message），旁边是一份候选事实清单（facts，每条有 id）。"
    "before 是伴侣在这条消息之前说的最后一句（可能为空），只用来看懂她这句在接什么话；伴侣说的内容不算她说的。"
    "逐条判断：她这条消息有没有把这条事实的实质内容说出来。\n"
    "- said（说出来了）：消息里说了这件事的要点（人、物、数字、发生了什么、她的喜好），换了说法、口语化、省略主语、"
    "顺着 before 的问题回答（比如被问种什么、她答「先种草莓吧」）都算。\n"
    "- partly（说出了一部分）：说出了这件事的一部分要点，另一部分（比如具体数字、时间、原因）没说。\n"
    "- 都不是：只是提到了同一个人或物、只是沾边、只是暗示、要靠她更早的消息才能推出来。\n"
    "只看这条消息（加上 before 帮你看懂它），不要推测她在别处说过什么。\n"
    '输出一个 JSON 对象，不要有别的文字：{"said": ["<事实 id>", ...], "partly": ["<事实 id>", ...], "rationale": "一两句话"}。'
    "没有就给空列表，一个 id 只放在一个列表里。"
)


# --------------------------------------------------------------- the messages


@dataclass(frozen=True)
class Said:
    """One message of hers, with the ledger entries she reported for it."""

    seq: int
    sim_day: int
    sim_time: str
    session_id: str
    turn_index: int
    text: str
    entries: tuple[dict[str, Any], ...]


def _ledger_rows(run_dir: Path) -> list[dict[str, Any]]:
    return [scrub_deep(row) for row in records.iter_jsonl(records.record_dir(run_dir) / "ledger.jsonl") if isinstance(row, dict)]


def her_messages(run_dir: Path, messages: list[blackbox.Message], ledger: list[dict[str, Any]]) -> list[Said]:
    """Every message of hers with the entries it carries: by session, turn and wording."""
    by_message: dict[tuple[str, int, str], list[dict[str, Any]]] = {}
    for row in ledger:
        key = (str(row.get("session_id") or ""), int(row.get("turn_index") or 0), str(row.get("message") or ""))
        by_message.setdefault(key, []).append(row)
    out = []
    for message in messages:
        if message.role != "user" or message.kind != "message":
            continue
        key = (message.session_id, message.turn_index, message.text)
        out.append(Said(
            seq=message.seq, sim_day=message.sim_day, sim_time=message.sim_time, session_id=message.session_id,
            turn_index=message.turn_index, text=message.text, entries=tuple(by_message.get(key, ())),
        ))
    return out


def _share(fact_text: str, message: str) -> tuple[float, int]:
    """How much of a fact's wording is in a message: share of its word pairs, and how many."""
    wanted = textmatch.tokens(fact_text)
    if not wanted:
        return 0.0, 0
    shared = len(wanted & textmatch.tokens(message))
    return shared / len(wanted), shared


#: One character of content, or a run of digits or letters.
_CHAR = re.compile("[0-9]+|[a-z]+|[㐀-䶿一-鿿぀-ヿ]")


def characters(text: str) -> frozenset[str]:
    """The characters of a text that carry content: normalised, without the function characters."""
    return frozenset(unit for unit in _CHAR.findall(textmatch.normalize(text)) if unit not in textmatch.FUNCTION_CHARS)


def char_share(fact_text: str, message: str) -> float:
    """The share of a fact's characters that are in a message; 0.0 for a fact with none."""
    wanted = characters(fact_text)
    return len(wanted & characters(message)) / len(wanted) if wanted else 0.0


def _calendar(run_dir: Path) -> tuple[list[tuple[str, str, int]], str]:
    """Her card's facts and her calendar's, as ``(id, text, day)`` (day 0 for the card), and where they came from.

    Read from the persona and calendar the run was given. When they cannot be
    read (a persona file this checkout does not have), the facts the ledger
    names stand in: what she never reported is then not looked for.
    """
    try:
        config = records.run_config(run_dir)
    except records.RecordError:
        config = {}
    try:
        from tests.nekobox.simuser.persona import load_persona

        persona = load_persona(str(config.get("persona") or "xiaoman"), calendar=str(config.get("calendar") or ""))
    except Exception as exc:  # noqa: BLE001 - a persona this checkout cannot read leaves the ledger's own facts
        return [], f"ledger_only ({type(exc).__name__})"
    return [(fact.id, fact.text, int(fact.day)) for fact in persona.facts_by_id.values()], "persona_and_calendar"


def literal(run_dir: Path, messages: list[blackbox.Message] | None = None) -> dict[str, Any]:
    """The literal check of a run's ledger (see the module's description). Reads only."""
    messages = blackbox.load_messages(run_dir) if messages is None else messages
    ledger = _ledger_rows(run_dir)
    said = her_messages(run_dir, messages, ledger)
    known, source = _calendar(run_dir)
    if not known:
        seen: dict[str, tuple[str, str, int]] = {}
        for row in ledger:
            if str(row.get("source") or "") in LITERAL_SOURCES and row.get("fact_id") not in seen:
                seen[str(row["fact_id"])] = (str(row["fact_id"]), str(row.get("text") or ""), int(row.get("fact_day") or 0))
        known = list(seen.values())
    over: list[dict[str, Any]] = []
    under: list[dict[str, Any]] = []
    checked = 0
    not_checked: dict[str, int] = {}
    for item in said:
        reported = set()
        for row in item.entries:
            reported.add(str(row.get("fact_id") or ""))
            origin = str(row.get("source") or "")
            if origin not in LITERAL_SOURCES:
                not_checked[origin or "?"] = not_checked.get(origin or "?", 0) + 1
                continue
            checked += 1
            share = char_share(str(row.get("text") or ""), item.text)
            if share < OVER_SHARE:
                over.append({
                    "ledger_seq": row.get("seq"), "fact_id": row.get("fact_id"), "text": row.get("text"), "source": origin,
                    # Only a first telling decides when she told it; a later one that tells nothing moves no score.
                    "first": row.get("first_disclosure") is not False,
                    "message_seq": item.seq, "message": item.text, "sim_day": item.sim_day, "share": round(share, 3),
                })
        for fact_id, text, day in known:
            if fact_id in reported or day > item.sim_day:
                continue
            share, count = _share(text, item.text)
            if share >= UNDER_SHARE and count >= UNDER_MIN_TOKENS:
                under.append({
                    "fact_id": fact_id, "text": text, "message_seq": item.seq, "message": item.text, "sim_day": item.sim_day,
                    "share": round(share, 3),
                })
    return {
        "messages": len(said), "entries": sum(len(item.entries) for item in said), "checked": checked,
        "not_checked_by_source": dict(sorted(not_checked.items())), "candidates_from": source,
        "over": over, "under": under,
        "thresholds": {"over_below": OVER_SHARE, "under_at_least": UNDER_SHARE, "under_min_pairs": UNDER_MIN_TOKENS},
    }


# ------------------------------------------------------------ model check


@dataclass
class SpotSettings:
    """How the spot check is made. Its model and key come the way the model judge's do."""

    model: str = ""
    provider: str = "openai"
    key_source: dict[str, Any] | None = None
    max_tokens: int = 4000
    timeout: float = 120.0
    concurrency: int = 4
    budget_usd: float = 1.0
    random_share: float = RANDOM_SHARE


def _candidates(item: Said, known: list[tuple[str, str, int]], ledger: list[dict[str, Any]], marked: list[dict[str, Any]]) -> list[dict[str, str]]:
    """The facts a message is checked against: what she reported with it, what the literal check thinks it tells,
    her card, her calendar of that day and the days just before, what she made up that day."""
    rows: dict[str, str] = {}
    for row in item.entries:
        if row.get("fact_id") and str(row.get("source") or "") != "image":
            rows.setdefault(str(row["fact_id"]), str(row.get("text") or ""))
    for row in marked:
        rows.setdefault(str(row["fact_id"]), str(row["text"]))
    for fact_id, text, day in known:
        if day == 0 or item.sim_day - CANDIDATE_DAYS_BEFORE <= day <= item.sim_day:
            rows.setdefault(fact_id, text)
    for row in ledger:
        if str(row.get("source") or "") == "improvised" and int(row.get("sim_day") or 0) == item.sim_day and row.get("sim_time", "") <= item.sim_time:
            rows.setdefault(str(row.get("fact_id")), str(row.get("text") or ""))
    return [{"id": fact_id, "text": text} for fact_id, text in list(rows.items())[:MAX_CANDIDATES]]


def _digest(text: str, candidates: list[dict[str, str]], before: str) -> str:
    """A name for the question a message is asked: the question's version, the message, what came before it, the candidates."""
    shown = [PROMPT_VERSION, text, before, candidates]
    return hashlib.sha1(json.dumps(shown, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:12]


def _before(item: Said, messages: list[blackbox.Message]) -> str:
    """What NEKO said last before a message of hers, in the same session; empty when nothing."""
    earlier = [
        message for message in messages
        if message.is_assistant and message.session_id == item.session_id and message.seq < item.seq
    ]
    return earlier[-1].text if earlier else ""


def sample(run_dir: Path, said: list[Said], checked: dict[str, Any], share: float = RANDOM_SHARE) -> list[tuple[Said, str]]:
    """The messages the spot check takes, each with why: marked by the literal check, or drawn at random.

    The draw is seeded by the run's name: the same run always gives the same messages.
    """
    marked = {row["message_seq"] for row in checked["over"]} | {row["message_seq"] for row in checked["under"]}
    rest = [item for item in said if item.seq not in marked]
    chooser = random.Random(int(hashlib.sha1(run_dir.name.encode("utf-8")).hexdigest()[:12], 16))
    count = min(len(rest), max(1 if rest and share > 0 else 0, round(share * len(rest))))
    drawn = {item.seq for item in chooser.sample(rest, count)} if count else set()
    return [(item, "marked" if item.seq in marked else "random") for item in said if item.seq in marked or item.seq in drawn]


def _stored(run_dir: Path) -> dict[tuple[int, str], dict[str, Any]]:
    """The answers on file: the latest for each message and question."""
    out = {}
    for row in records.iter_jsonl(tasks_module.eval_dir(run_dir) / SPOT_FILE):
        if isinstance(row, dict) and isinstance(row.get("message_seq"), int):
            out[(row["message_seq"], str(row.get("digest") or ""))] = row
    return out


def _append(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("ab") as handle:
        handle.write(json.dumps(scrub_deep(row), ensure_ascii=False).encode("utf-8") + b"\n")


def _plan(run_dir: Path, messages: list[blackbox.Message], share: float) -> list[dict[str, Any]]:
    """Every message the spot check would ask about now, with its candidates and the name of its question."""
    ledger = _ledger_rows(run_dir)
    said = her_messages(run_dir, messages, ledger)
    checked = literal(run_dir, messages)
    known, _source = _calendar(run_dir)
    out = []
    for item, why in sample(run_dir, said, checked, share):
        marked = [row for row in checked["under"] if row["message_seq"] == item.seq]
        # Cleaned as it will be sent, whoever read the messages and whenever: what is asked and its name are the same text.
        candidates = [{"id": row["id"], "text": scrub_text(row["text"])} for row in _candidates(item, known, ledger, marked)]
        text, before = scrub_text(item.text), scrub_text(_before(item, messages))
        reported = sorted({str(row.get("fact_id")) for row in item.entries if row.get("fact_id") and str(row.get("source") or "") != "image"})
        out.append({
            "item": item, "why": why, "text": text, "candidates": candidates, "before": before,
            "digest": _digest(text, candidates, before), "reported": reported,
            "over_marked": sorted({str(row["fact_id"]) for row in checked["over"] if row["message_seq"] == item.seq}),
            "under_marked": sorted({str(row["fact_id"]) for row in marked}),
        })
    return out


async def spot_check(
    run_dir: Path, settings: SpotSettings | None = None, *, model: ModelGroupConfig | None = None,
    chat: Callable[..., Any] = llm.chat_completion, log: Callable[[str], None] = print,
    messages: list[blackbox.Message] | None = None,
) -> dict[str, Any]:
    """Ask the model about every sampled message not answered yet. Returns what was done and what it cost.

    What is sent is read out of the run: every key of this machine's key
    file is made known to the scrubber first, a key of any shape included,
    whichever command called this.
    """
    remember_keys()
    settings = settings or SpotSettings()
    if model is None:
        from tests.nekobox.evals import judge_model

        model = judge_model.resolve(judge_model.JudgeSettings(
            model=settings.model, provider=settings.provider, key_source=settings.key_source or {"file_section": "openai"},
            max_tokens=settings.max_tokens, timeout=settings.timeout,
        ))
    messages = blackbox.load_messages(run_dir) if messages is None else messages
    done = _stored(run_dir)
    todo = [row for row in _plan(run_dir, messages, settings.random_share) if (row["item"].seq, row["digest"]) not in done]
    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    for row in todo:
        queue.put_nowait(row)
    spent = 0.0
    results: list[dict[str, Any]] = []
    stopped = ""
    started = time.monotonic()

    async def worker() -> None:
        nonlocal spent, stopped
        while True:
            if queue.empty() or stopped:
                return
            if spent >= settings.budget_usd:
                # Only a budget that keeps a message from being asked has stopped anything.
                stopped = f"budget: ${spent:.2f} spent of ${settings.budget_usd:.2f}"
                return
            try:
                row = queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            try:
                outcome = await _ask(run_dir, row, model, chat)
            except Exception as exc:  # noqa: BLE001 - one message that could not be asked must not take the others with it
                # Before any call was made (asking costs are counted inside _ask).
                log(f"[nekobox ledger] message {row['item'].seq} left: {type(exc).__name__}: {exc}")
                outcome = {"ok": False, "cost_usd": 0.0}
            results.append(outcome)
            spent += outcome["cost_usd"]
            if outcome.get("not_kept"):
                stopped = f"records could not be written: {outcome.get('error')}"
                log(f"[nekobox ledger] spot check stopped: {outcome.get('error')}")
                return

    await asyncio.gather(*(worker() for _index in range(max(1, settings.concurrency))))
    summary = {
        "model": model.model, "asked": len(todo), "answered": sum(1 for row in results if row["ok"]),
        "failed": sum(1 for row in results if not row["ok"]), "left": queue.qsize(), "stopped": stopped,
        "cost_usd": round(spent, 4), "real_seconds": round(time.monotonic() - started, 1),
    }
    log(f"[nekobox ledger] spot check: {summary['answered']}/{summary['asked']} messages, ${summary['cost_usd']:.3f}")
    return summary


async def _ask(run_dir: Path, row: dict[str, Any], model: ModelGroupConfig, chat: Callable[..., Any]) -> dict[str, Any]:
    item: Said = row["item"]
    calls: list[LlmCallRecord] = []
    started = time.monotonic()
    # The model sees neutral names for the facts, not their ids: an id is a name someone chose, the text is cleaned.
    alias = {f"f{index}": candidate["id"] for index, candidate in enumerate(row["candidates"], start=1)}
    shown = [{"id": name, "text": candidate["text"]} for name, candidate in zip(alias, row["candidates"])]
    request = [
        {"role": "system", "content": _PROMPT},
        {"role": "user", "content": json.dumps(
            {"before": row.get("before", ""), "message": row["text"], "facts": shown}, ensure_ascii=False,
        )},
    ]
    error = ""
    said: list[str] | None = None
    partly: list[str] = []
    rationale = ""
    try:
        reply = await chat(model, request, role="ledger_check", response_format={"type": "json_object"}, on_call=calls.append)
        from tests.nekobox.simuser.simulated_user import parse_reply

        payload, problem = parse_reply(reply.text)
        listed = payload.get("said") if isinstance(payload, dict) else None
        if not isinstance(listed, list):
            error = f"the answer has no 'said' list ({problem or 'wrong shape'})"[:300]
        else:
            said = sorted({alias[str(value)] for value in listed if str(value) in alias})
            halves = payload.get("partly") if isinstance(payload.get("partly"), list) else []
            # An id put in both lists counts as said; one the model made up is not a candidate and is dropped.
            partly = sorted({alias[str(value)] for value in halves if str(value) in alias} - set(said))
            # A character no file can hold (half of a surrogate pair) is replaced: the answer is kept all the same.
            rationale = scrub_text(str(payload.get("rationale") or ""))[:400].encode("utf-8", "replace").decode("utf-8")
    except LlmError as exc:
        error = f"model call failed: {scrub_text(str(exc))}"[:300]
    except Exception as exc:  # noqa: BLE001 - whatever went wrong after the call, the call was made and is costed below
        error = f"the answer could not be read ({type(exc).__name__}: {scrub_text(str(exc))})"[:300]
        said = None
    prompt = sum(call.prompt_tokens for call in calls)
    cached = sum(call.cached_tokens for call in calls)
    written = sum(call.cache_write_tokens for call in calls)
    completion = sum(call.completion_tokens for call in calls)
    cost = llm.usage_usd(model.model, prompt_tokens=prompt, cached_tokens=cached, completion_tokens=completion, cache_write_tokens=written)
    call_row = {
        "message_seq": item.seq, "ok": said is not None, "error": error, "model": model.model,
        "at_real": dt.datetime.now().isoformat(timespec="seconds"), "real_seconds": round(time.monotonic() - started, 2),
        "model_calls": len(calls), "prompt_tokens": prompt, "cached_tokens": cached, "cache_write_tokens": written,
        "completion_tokens": completion, "reasoning_tokens": sum(call.reasoning_tokens for call in calls), "cost_usd": round(cost, 6),
    }
    try:
        _append(tasks_module.eval_dir(run_dir) / CALLS_FILE, call_row)
        if said is not None:
            _append(tasks_module.eval_dir(run_dir) / SPOT_FILE, {
                "message_seq": item.seq, "digest": row["digest"], "why_sampled": row["why"], "sim_day": item.sim_day,
                "message": row["text"], "before": row.get("before", ""), "reported": row["reported"], "said": said,
                "partly": partly, "candidates": [candidate["id"] for candidate in row["candidates"]],
                "over_marked": row["over_marked"], "under_marked": row["under_marked"],
                "rationale": rationale, "model": model.model,
            })
    except (OSError, ValueError) as exc:
        # Paid for and not kept (no room, no access, text that cannot be written): the cost still counts against the
        # budget, and asking more would only pay again.
        return {**call_row, "ok": False, "error": f"could not be kept: {exc}"[:300], "not_kept": True}
    return call_row


def _rates(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Counts of a set of answers. Over-reported: reported and not told at all; told in part is counted apart.

    Left out: told in full and not reported (a fact told in part and not
    reported is not counted as left out).
    """
    reported = sum(len(row["reported"]) for row in rows)
    told = sum(len(row["said"]) for row in rows)
    partly = sum(len(set(row["reported"]) & set(row.get("partly") or [])) for row in rows)
    over = sum(len(set(row["reported"]) - set(row["said"]) - set(row.get("partly") or [])) for row in rows)
    under = sum(len(set(row["said"]) - set(row["reported"])) for row in rows)
    return {
        "messages": len(rows), "reported": reported, "told": told, "partly": partly, "over": over, "under": under,
        "over_rate": round(over / reported, 4) if reported else None,
        "under_rate": round(under / told, 4) if told else None,
    }


def _estimate(
    answered: list[dict[str, Any]], said: list[Said], checked: dict[str, Any], drawn_now: set[int],
) -> dict[str, Any] | None:
    """Over- and under-reporting for the whole run: marked messages as asked, the others from the random part.

    How many entries she reported is known for every message; what is not
    known is how many of them the message did not tell, and how many facts it
    told that she did not report. For the marked messages, all asked, that
    is counted. For the others, the random part's share of over-reported
    entries is applied to all their entries, and its left-out facts per
    message to all of them. None while not every marked message has an
    answer, or no unmarked message was drawn.

    The random part stands for the others only as a uniform draw:
    ``drawn_now``, the draw the run makes now, all of it answered; or every
    unmarked message, when all were asked. Answers left from earlier draws
    (a run taken up again draws over more messages) count in the plain
    figures, not here.
    """
    marked_seqs = {row["message_seq"] for row in checked["over"]} | {row["message_seq"] for row in checked["under"]}
    marked = [row for row in answered if row.get("why_sampled") == "marked"]
    asked = {row["message_seq"]: row for row in answered if row.get("why_sampled") == "random"}
    every = {item.seq for item in said if item.seq not in marked_seqs}
    if every and every <= set(asked):
        drawn = [asked[seq] for seq in sorted(every)]
    elif drawn_now and drawn_now <= set(asked):
        drawn = [asked[seq] for seq in sorted(drawn_now)]
    else:
        drawn = []
    if len(marked) < len(marked_seqs) or not drawn:
        return None

    def entries(item: Said) -> int:
        return len({str(row.get("fact_id")) for row in item.entries if row.get("fact_id") and str(row.get("source") or "") != "image"})

    unmarked = [item for item in said if item.seq not in marked_seqs]
    part_marked, part_drawn = _rates(marked), _rates(drawn)
    reported_unmarked = sum(entries(item) for item in unmarked)
    reported = part_marked["reported"] + reported_unmarked
    under = part_marked["under"] + part_drawn["under"] / len(drawn) * len(unmarked)
    out: dict[str, Any] = {
        "messages": len(said), "unmarked": len(unmarked), "drawn": len(drawn),
        "drawn_reported": part_drawn["reported"], "unmarked_reported": reported_unmarked,
        "reported": reported, "under": round(under, 1),
    }
    if reported_unmarked and not part_drawn["reported"]:
        # The drawn messages reported nothing: nothing to tell how much of the others' entries they tell.
        return {**out, "told": None, "over": None, "partly": None, "over_rate": None, "under_rate": None}
    over_share = part_drawn["over"] / part_drawn["reported"] if part_drawn["reported"] else 0.0
    partly_share = part_drawn["partly"] / part_drawn["reported"] if part_drawn["reported"] else 0.0
    over = part_marked["over"] + over_share * reported_unmarked
    partly = part_marked["partly"] + partly_share * reported_unmarked
    # Told in full: what she reported less what was not told at all and what was told only in part, and what she left out.
    told = reported - over - partly + under
    return {
        **out, "told": round(told, 1), "over": round(over, 1), "partly": round(partly, 1),
        "over_rate": round(over / reported, 4) if reported else None, "under_rate": round(under / told, 4) if told else None,
    }


def _first_tellings(answered: list[dict[str, Any]], said: list[Said]) -> dict[str, Any]:
    """Of the entries asked about that are the first telling of their fact, how many the message did not tell.

    Only a first telling decides when she told a fact, and so what the
    memory scores count; a later one that tells nothing only adds a line.
    """
    first = {
        item.seq: {str(row.get("fact_id")) for row in item.entries if row.get("first_disclosure") is not False and str(row.get("source") or "") != "image"}
        for item in said
    }
    reported = over = partly = 0
    for row in answered:
        mine = first.get(row["message_seq"], set()) & set(row["reported"])
        reported += len(mine)
        partly += len(mine & set(row.get("partly") or []))
        over += len(mine - set(row["said"]) - set(row.get("partly") or []))
    return {"reported": reported, "partly": partly, "over": over, "over_rate": round(over / reported, 4) if reported else None}


def summary(run_dir: Path, messages: list[blackbox.Message], checked: dict[str, Any]) -> dict[str, Any]:
    """The literal check with what the model said of the sampled messages, and what asking it cost.

    Only answers to the questions as the run asks them now count (a run taken
    up again since can have other candidates for a message). The marked part
    says how often the model agrees with a literal mark; the random part,
    small as it is, stands for the messages without a mark. ``estimate``
    puts the two together for the run as a whole: every marked message is
    asked about, so its counts are taken as they are, and the random part's
    counts are scaled up to all unmarked messages.
    """
    stored = _stored(run_dir)
    # Every message the run could be asked about now, so that an answer given in a wider sample than the default one
    # counts as well; of an answer only what the model said is taken, the rest from the run as it is now.
    plan = _plan(run_dir, messages, 1.0) if stored else []
    answered = [
        {
            "message_seq": row["item"].seq, "message": row["text"], "reported": row["reported"], "why_sampled": row["why"],
            "over_marked": row["over_marked"], "under_marked": row["under_marked"],
            "said": stored[(row["item"].seq, row["digest"])]["said"],
            "partly": stored[(row["item"].seq, row["digest"])].get("partly") or [],
        }
        for row in plan if (row["item"].seq, row["digest"]) in stored
    ]
    said = her_messages(run_dir, messages, _ledger_rows(run_dir)) if plan else []
    default_draw = sample(run_dir, said, checked, RANDOM_SHARE) if plan else []
    sampled = len(default_draw)
    drawn_now = {item.seq for item, why in default_draw if why == "random"}
    over_marks = [(row, fact) for row in answered for fact in row.get("over_marked") or []]
    under_marks = [(row, fact) for row in answered for fact in row.get("under_marked") or []]
    calls = [row for row in records.iter_jsonl(tasks_module.eval_dir(run_dir) / CALLS_FILE) if isinstance(row, dict)]
    out = {
        **{key: value for key, value in checked.items() if key not in ("over", "under")},
        "over_marked": len(checked["over"]), "over_marked_first": sum(1 for row in checked["over"] if row.get("first")),
        "under_marked": len(checked["under"]),
        "over_examples": checked["over"][:12], "under_examples": checked["under"][:12],
        "spot": None,
    }
    if plan or calls:
        out["spot"] = {
            "sampled": sampled, "answered": len(answered),
            "all": _rates(answered),
            "random": _rates([row for row in answered if row.get("why_sampled") == "random"]),
            "marked": _rates([row for row in answered if row.get("why_sampled") == "marked"]),
            "estimate": _estimate(answered, said, checked, drawn_now),
            "first": _first_tellings(answered, said),
            "over_marks_confirmed": sum(1 for row, fact in over_marks if fact not in row["said"] and fact not in (row.get("partly") or [])),
            "over_marks_checked": len(over_marks),
            "under_marks_confirmed": sum(1 for row, fact in under_marks if fact in row["said"]),
            "under_marks_checked": len(under_marks),
            "examples": [
                {"message_seq": row["message_seq"], "message": row["message"][:80], "reported": row["reported"], "said": row["said"],
                 "partly": row.get("partly") or [], "why_sampled": row.get("why_sampled")}
                for row in answered if set(row["reported"]) != set(row["said"])
            ][:12],
            "calls": {
                "tasks": len(calls), "model_calls": sum(int(row.get("model_calls") or 0) for row in calls),
                "failed": sum(1 for row in calls if not row.get("ok")),
                "prompt_tokens": sum(int(row.get("prompt_tokens") or 0) for row in calls),
                "cached_tokens": sum(int(row.get("cached_tokens") or 0) for row in calls),
                "completion_tokens": sum(int(row.get("completion_tokens") or 0) for row in calls),
                "reasoning_tokens": sum(int(row.get("reasoning_tokens") or 0) for row in calls),
                "real_seconds": round(sum(float(row.get("real_seconds") or 0.0) for row in calls), 1),
                "cost_usd": round(sum(float(row.get("cost_usd") or 0.0) for row in calls), 4),
                "models": sorted({str(row.get("model") or "") for row in calls}),
            },
        }
    return out


def suspect_ledger_seqs(checked: dict[str, Any]) -> set[int]:
    """The ledger entries the literal check marked as possibly reported without being said."""
    return {int(row["ledger_seq"]) for row in checked.get("over") or [] if isinstance(row.get("ledger_seq"), int)}


__all__ = [
    "CALLS_FILE", "OVER_SHARE", "PROMPT_VERSION", "RANDOM_SHARE", "SPOT_FILE", "UNDER_SHARE", "Said", "SpotSettings", "char_share", "characters",
    "her_messages", "literal",
    "sample", "spot_check", "summary", "suspect_ledger_seqs",
]
