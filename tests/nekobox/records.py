"""Reading what a run recorded: by day, by session, by model call.

The orchestrator uses this for the per-day part of its summary; the MCP
server uses all of it. Everything here only reads files below one run
directory, so it works on a run that is finished, one that is still going,
and one that died.

Days are simulated days of the run, counted from 1 and rolling over at
04:00, the same way the orchestrator counts them.
"""
from __future__ import annotations

import datetime as dt
import json
import os
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Iterator

from tests.nekobox import loops, snapshots

LLM_CALLS_FILE = "neko_llm_calls.jsonl"
LLM_CALLS_INDEX_FILE = "neko_llm_calls.index.jsonl"
FINDINGS_FILE = "findings.jsonl"
DAY_ROLLOVER_HOUR = 4
#: Hosts of the free tier's two entries.
FREE_TIER_HOSTS = ("lanlan.tech", "lanlan.app")


class RecordError(RuntimeError):
    """A run directory does not hold what was asked for."""


def record_dir(run_dir: Path) -> Path:
    return run_dir / "record"


def iter_jsonl(path: Path) -> Iterator[dict[str, Any]]:
    """The rows of a JSON-lines file; a missing file has none, a broken last line is skipped."""
    try:
        handle = path.open("rb")
    except FileNotFoundError:
        return
    with handle:
        for raw in handle:
            if not raw.strip():
                continue
            try:
                row = json.loads(raw.decode("utf-8"))
            except ValueError:
                continue  # the line a run was cut off in
            if isinstance(row, dict):
                yield row


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_bytes().decode("utf-8"))
    except FileNotFoundError as exc:
        raise RecordError(f"no such file in the run record: {path.name}") from exc
    except ValueError as exc:
        raise RecordError(f"{path.name} is not valid JSON") from exc


def run_config(run_dir: Path) -> dict[str, Any]:
    return read_json(record_dir(run_dir) / "run_config.json")


def run_start(run_dir: Path) -> dt.datetime:
    return dt.datetime.fromisoformat(str(run_config(run_dir)["start"]))


def day_of(moment: str | dt.datetime, start: dt.datetime) -> int:
    """The 1-based simulated day a moment belongs to."""
    if isinstance(moment, str):
        moment = dt.datetime.fromisoformat(moment.replace(" ", "T")[:19])
    first_midnight = start.replace(hour=0, minute=0, second=0, microsecond=0)
    return max(1, ((moment - dt.timedelta(hours=DAY_ROLLOVER_HOUR)) - first_midnight).days + 1)


# -------------------------------------------------------------------- per day


def loop_activity_by_day(run_dir: Path, *, start: dt.datetime) -> dict[str, dict[str, int]]:
    """For every background loop that logged work: on which simulated days, and how many lines."""
    hits = loops.scan_logs(run_dir / "root" / "logs", {spec.name: spec.work_patterns for spec in loops.BACKGROUND_LOOPS})
    table: dict[str, dict[str, int]] = {}
    for name, stamps in hits.items():
        by_day: Counter[int] = Counter(day_of(stamp, start) for stamp in stamps)
        if by_day:
            table[name] = {str(day): by_day[day] for day in sorted(by_day)}
    return table


def daily_table(run_dir: Path, *, start: dt.datetime, days: int) -> list[dict[str, Any]]:
    """One row per simulated day: what was said, what was asked of the models, what memory holds."""
    record = record_dir(run_dir)
    rows: dict[int, dict[str, Any]] = {
        day: {
            "day": day,
            "sessions": 0,
            "user_messages": 0,
            "replies": 0,
            "greetings": 0,
            "proactive_messages": 0,
            "late_replies": 0,
            "turns_without_reply": 0,
            "images_sent": 0,
            "proactive_requests": 0,
            "proactive_with_screenshot": 0,
            "model_calls": 0,
            "model_calls_by_type": {},
            "free_tier_requests": 0,
            "free_tier_not_200": 0,
            "rate_limited": 0,
            "waits": 0,
            "app_started": 0,
            "app_stopped": 0,
            "memory": None,
        }
        for day in range(1, days + 1)
    }

    def row_for(moment: Any) -> dict[str, Any] | None:
        try:
            return rows.get(day_of(str(moment), start))
        except ValueError:
            return None

    for item in iter_jsonl(record / "conversation.jsonl"):
        row = rows.get(int(item.get("sim_day") or 0))
        if row is None:
            continue
        role, kind = item.get("role"), item.get("kind")
        if role == "user":
            row["user_messages"] += 1
            if item.get("image_id"):
                row["images_sent"] += len(item.get("images") or [item])
        elif kind == "reply":
            row["replies"] += 1
        elif kind == "greeting":
            row["greetings"] += 1
        elif kind == "proactive":
            row["proactive_messages"] += 1
        elif kind == "late_reply":
            row["late_replies"] += 1
    for event in iter_jsonl(record / "events.jsonl"):
        row = row_for(event.get("sim_time")) if event.get("sim_time") else None
        if row is None:
            continue
        name = event.get("event")
        if name == "session_start":
            row["sessions"] += 1
        elif name == "reply_failed":
            row["turns_without_reply"] += 1
        elif name == "proactive_request":
            row["proactive_requests"] += 1
            if event.get("screenshot"):
                row["proactive_with_screenshot"] += 1
        elif name == "waiting":
            row["waits"] += 1
        elif name in ("app_started", "app_stopped"):
            row[name] += 1
    for call in iter_jsonl(record / LLM_CALLS_INDEX_FILE):
        row = row_for(call.get("sim_time"))
        if row is None:
            continue
        row["model_calls"] += 1
        call_type = str(call.get("call_type") or "unknown")
        row["model_calls_by_type"][call_type] = row["model_calls_by_type"].get(call_type, 0) + 1
    for call in iter_jsonl(record / "neko_calls.jsonl"):
        row = row_for(call.get("sim_time"))
        if row is None:
            continue
        if call.get("status") == 429:
            row["rate_limited"] += 1
        if is_free_tier_host(str(call.get("host") or "")):
            row["free_tier_requests"] += 1
            if call.get("status") != 200:
                row["free_tier_not_200"] += 1
    for day in snapshots.list_days(run_dir):
        if day in rows:
            meta = snapshots.read_meta(run_dir, day)
            rows[day]["memory"] = {"counts": meta.get("counts"), "changes": meta.get("changes"), "at": meta.get("sim_time")}
    return [rows[day] for day in sorted(rows)]


# --------------------------------------------------------------- conversation


def conversation(
    run_dir: Path, *, day: int | None = None, session_id: str | None = None, offset: int = 0, limit: int = 200
) -> dict[str, Any]:
    """Messages of both sides, in order, optionally of one day or one session."""
    matched = [
        item for item in iter_jsonl(record_dir(run_dir) / "conversation.jsonl")
        if (day is None or item.get("sim_day") == day) and (session_id is None or item.get("session_id") == session_id)
    ]
    page = matched[max(0, offset): max(0, offset) + max(1, limit)]
    return {"total": len(matched), "offset": offset, "returned": len(page), "messages": page}


def sessions(run_dir: Path) -> list[dict[str, Any]]:
    """Every session that started: its plan, its message counts, how its window closed."""
    table: dict[str, dict[str, Any]] = {}
    for event in iter_jsonl(record_dir(run_dir) / "events.jsonl"):
        name = event.get("event")
        if name == "session_start":
            plan = event.get("session") or {}
            table[plan.get("session_id", "?")] = {
                **plan, "started_at": event.get("sim_time"), "user_messages": 0, "assistant_messages": 0,
                "closed_at": None, "ending": None,
            }
        elif name == "page_closed" and event.get("session_id") in table:
            table[event["session_id"]].update(closed_at=event.get("sim_time"), ending=event.get("ending"))
    for item in iter_jsonl(record_dir(run_dir) / "conversation.jsonl"):
        row = table.get(item.get("session_id"))
        if row is not None:
            row["user_messages" if item.get("role") == "user" else "assistant_messages"] += 1
    return list(table.values())


def ledger(run_dir: Path, *, day: int | None = None, source: str | None = None) -> list[dict[str, Any]]:
    return [
        entry for entry in iter_jsonl(record_dir(run_dir) / "ledger.jsonl")
        if (day is None or entry.get("sim_day") == day) and (source is None or entry.get("source") == source)
    ]


def ledger_truth(run_dir: Path) -> list[dict[str, Any]]:
    """One row per fact she told, with whether a later one took it back; pictures listed separately."""
    entries = list(iter_jsonl(record_dir(run_dir) / "ledger.jsonl"))
    said = {entry["fact_id"] for entry in entries if entry.get("source") != "image"}
    superseded_by = {entry["supersedes"]: entry["fact_id"] for entry in entries if entry.get("supersedes") in said}
    rows: dict[str, dict[str, Any]] = {}
    for entry in entries:
        if entry.get("source") == "image":
            continue
        row = rows.get(entry["fact_id"])
        if row is None:
            rows[entry["fact_id"]] = {
                "fact_id": entry["fact_id"], "text": entry.get("text"), "kind": entry.get("kind"),
                "source": entry.get("source"), "first_said_at": entry.get("sim_time"),
                "first_said_day": entry.get("sim_day"), "times_said": 1, "supersedes": entry.get("supersedes") or "",
                "superseded_by": superseded_by.get(entry["fact_id"], ""),
            }
        else:
            row["times_said"] += 1
    return list(rows.values())


# ------------------------------------------------------------------ model calls


def llm_calls(
    run_dir: Path,
    *,
    call_type: str | None = None,
    day: int | None = None,
    since: str | None = None,
    until: str | None = None,
    model: str | None = None,
    only_failed: bool = False,
    offset: int = 0,
    limit: int = 100,
) -> dict[str, Any]:
    """The index of the stack's model calls, filtered. Times are simulated, ISO ``YYYY-MM-DDTHH:MM:SS``."""
    start = run_start(run_dir) if day is not None else None
    matched: list[dict[str, Any]] = []
    by_type: Counter[str] = Counter()
    for row in iter_jsonl(record_dir(run_dir) / LLM_CALLS_INDEX_FILE):
        moment = str(row.get("sim_time") or "")
        if call_type is not None and row.get("call_type") != call_type:
            continue
        if model is not None and row.get("model") != model:
            continue
        if since is not None and moment < since:
            continue
        if until is not None and moment > until:
            continue
        if day is not None and start is not None and day_of(moment, start) != day:
            continue
        if only_failed and row.get("status") == 200 and not row.get("error"):
            continue
        by_type[str(row.get("call_type"))] += 1
        matched.append({key: value for key, value in row.items() if key not in ("offset", "length")})
    page = matched[max(0, offset): max(0, offset) + max(1, limit)]
    return {"total": len(matched), "by_call_type": dict(by_type), "offset": offset, "returned": len(page), "calls": page}


def read_llm_call(run_dir: Path, seq: int) -> dict[str, Any]:
    """One model call in full: the request body with its prompts, and the reply."""
    record = record_dir(run_dir)
    for row in iter_jsonl(record / LLM_CALLS_INDEX_FILE):
        if row.get("seq") == seq:
            with (record / LLM_CALLS_FILE).open("rb") as handle:
                handle.seek(int(row["offset"]))
                return json.loads(handle.read(int(row["length"])).decode("utf-8"))
    raise RecordError(f"no model call numbered {seq} in this run")


# ------------------------------------------------------------------------ search


def is_free_tier_host(host: str) -> bool:
    """Whether ``host`` is one of the free tier's entries or a name below one of them."""
    host = host.lower().rstrip(".")
    return any(host == name or host.endswith("." + name) for name in FREE_TIER_HOSTS)


def _snippet(text: str, needle: str, *, width: int = 80) -> str:
    position = text.lower().find(needle)
    if position < 0:
        return text[: 2 * width]
    return text[max(0, position - width): position + len(needle) + width]


def memory_dir(run_dir: Path, *, day: int | None, character_name: str) -> Path:
    """The character's memory directory: of one day's snapshot, or as it is now."""
    if day is None:
        return run_dir / "root" / "memory" / character_name
    path = snapshots.day_dir(run_dir, day) / "root" / "memory" / character_name
    if not path.is_dir():
        raise RecordError(f"no snapshot of day {day} in this run; days with one: {snapshots.list_days(run_dir)}")
    return path


def search(
    run_dir: Path, query: str, *, scope: str = "all", day: int | None = None, limit: int = 60,
    clean: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Find ``query`` (case-insensitive substring) in the conversation and in memory.

    ``scope``: ``conversation``, ``memory`` or ``all``. ``day`` narrows the
    conversation to that simulated day and reads memory from that day's
    snapshot; without it memory is read as it is now. ``clean`` is applied to
    a text before it is looked into and before the snippet is cut out of it:
    something that must not be shown has to be taken out while it is still
    whole, and must not be found either, or asking for it piece by piece
    would say whether it is there.
    """
    clean = clean or (lambda text: text)
    needle = query.strip().lower()
    if not needle:
        raise RecordError("the search text is empty")
    if scope not in ("conversation", "memory", "all"):
        raise RecordError("scope must be 'conversation', 'memory' or 'all'")
    hits: list[dict[str, Any]] = []
    if scope in ("conversation", "all"):
        for item in iter_jsonl(record_dir(run_dir) / "conversation.jsonl"):
            if day is not None and item.get("sim_day") != day:
                continue
            text = clean(str(item.get("text") or ""))
            if needle in text.lower():
                hits.append({
                    "where": "conversation", "seq": item.get("seq"), "sim_time": item.get("sim_time"),
                    "sim_day": item.get("sim_day"), "session_id": item.get("session_id"),
                    "role": item.get("role"), "kind": item.get("kind"), "text": _snippet(text, needle, width=200),
                })
    if scope in ("memory", "all"):
        character_name = str((run_config(run_dir).get("neko") or {}).get("character_name") or "")
        directory = memory_dir(run_dir, day=day, character_name=character_name)
        index = snapshots.memory_index(directory)
        for collection, entries in index["collections"].items():
            for entry_id, entry in entries.items():
                shown = clean(entry["text"])
                if needle in shown.lower():
                    hits.append({"where": "memory", "collection": collection, "id": entry_id, "text": shown})
        for name in sorted(index["files"]):
            path = directory / name
            if path.suffix not in (".json", ".ndjson", ".txt", ".md"):
                continue
            try:
                text = clean(path.read_bytes().decode("utf-8", errors="replace"))
            except OSError:
                continue
            count = text.lower().count(needle)
            if count:
                hits.append({"where": "memory_file", "file": name, "occurrences": count, "snippet": _snippet(text, needle)})
    return {"query": query, "scope": scope, "day": day, "total": len(hits), "hits": hits[: max(1, limit)]}


# ---------------------------------------------------------------------- findings


def add_finding(run_dir: Path, finding: dict[str, Any]) -> dict[str, Any]:
    """Append one finding of an outside reviewer to the run's findings file. Returns it with its number."""
    path = record_dir(run_dir) / FINDINGS_FILE
    number = sum(1 for _row in iter_jsonl(path)) + 1
    row = {"number": number, "noted_at": dt.datetime.now().isoformat(timespec="seconds"), **finding}
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        # A write that was cut off leaves a line without its end. This one goes
        # on a line of its own, or it would be one unreadable line with that.
        handle.seek(0, os.SEEK_END)
        if handle.tell():
            handle.seek(-1, os.SEEK_END)
            if handle.read(1) != b"\n":
                handle.write(b"\n")
        handle.write(json.dumps(row, ensure_ascii=False).encode("utf-8") + b"\n")
    return row


def findings(run_dir: Path) -> list[dict[str, Any]]:
    return list(iter_jsonl(record_dir(run_dir) / FINDINGS_FILE))


__all__ = [
    "FINDINGS_FILE",
    "FREE_TIER_HOSTS",
    "LLM_CALLS_FILE",
    "LLM_CALLS_INDEX_FILE",
    "RecordError",
    "add_finding",
    "conversation",
    "daily_table",
    "day_of",
    "findings",
    "is_free_tier_host",
    "iter_jsonl",
    "ledger",
    "ledger_truth",
    "llm_calls",
    "loop_activity_by_day",
    "memory_dir",
    "read_json",
    "read_llm_call",
    "record_dir",
    "run_config",
    "run_start",
    "search",
    "sessions",
]
