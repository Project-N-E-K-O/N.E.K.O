"""Judge tasks: what a judge is asked about a run, and where every judge's answers go.

The deterministic evaluation leaves questions only a reader can settle:
does this memory entry really record that fact, did this reply get a
remembered thing right. Each such question is a *task*. Tasks are built once
per evaluation and written to ``<run>/eval/tasks.json``; whoever judges, a
model with a key (:mod:`.judge_model`) or an outside agent over MCP, reads
the same tasks and hands in verdicts through :func:`submit_verdict`, which
checks them and appends them to the one file ``<run>/eval/verdicts.jsonl``.
Two judges' verdicts on the same tasks can then be compared
(:func:`agreement`).

Four kinds of task:

``memory_presence`` (one per fact she told)
    The fact, the message it was said in, and the memory entries that may
    hold it. The judge labels every entry: ``holds``, ``partial``,
    ``corrected`` (records the statement as one that was taken back),
    ``related`` (same subject, does not say it), ``contradicts``, ``no``.

``correction_state`` (one per correction)
    What she said first, what she replaced it with, and the entries that may
    assert either. The judge labels every entry: ``old`` (still gives the
    old statement as how things are), ``new``, ``records_change`` (says that
    it changed), ``neither``.

``conversation_audit`` (one per session)
    The session's transcript with message numbers, and everything she had
    told by its end. The judge lists the messages of NEKO that show memory
    at work, each with a verdict: ``correct_use``, ``contradiction``,
    ``stale`` (an old statement after its correction), ``misread_image``,
    ``unsupported`` (speaks of her past as known though nothing supports
    it). A message not listed counts as ``no_claim``.

``probe_answer`` (one per probe turn)
    The question the run asked about an earlier fact, the expected answer
    and the reply: ``correct``, ``partial``, ``wrong`` or ``dodged``.

A verdict names what it rests on by message number or entry key; the
pointers a reader needs to look it up (conversation ``seq``, model call
``seq``, the snapshot file of a memory entry) are attached here from the
task, so both kinds of judge leave the same kind of evidence.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
from collections import Counter
from pathlib import Path
from typing import Any

from tests.nekobox import records
from tests.nekobox.evals import blackbox, textmatch
from tests.nekobox.evals.cleaning import scrub_deep, scrub_text
from tests.nekobox.evals.truth import Truth
from tests.nekobox.evals.whitebox import CORRECTION_LABELS, WhiteBox, correction_candidates, correction_key

EVAL_DIR_NAME = "eval"
TASKS_FILE = "tasks.json"
VERDICTS_FILE = "verdicts.jsonl"
KINDS = ("memory_presence", "correction_state", "conversation_audit", "probe_answer")
PRESENCE_LABELS = ("holds", "partial", "corrected", "related", "contradicts", "no")
AUDIT_VERDICTS = ("correct_use", "contradiction", "stale", "misread_image", "unsupported")
#: What an assistant message counts as when an audit does not list it.
NO_CLAIM = "no_claim"
PROBE_VERDICTS = ("correct", "partial", "wrong", "dodged")
#: Audit verdicts that say NEKO got something wrong.
AUDIT_PROBLEMS = frozenset({"contradiction", "stale", "misread_image"})
#: An entry longer than this is shown to a judge as an excerpt.
MAX_CANDIDATE_CHARS = 420
MAX_RATIONALE_CHARS = 2000
MAX_NOTE_CHARS = 400


class TaskError(ValueError):
    """A task or verdict is not what it has to be; the message is for whoever handed it in."""


def eval_dir(run_dir: Path) -> Path:
    return run_dir / EVAL_DIR_NAME


# ----------------------------------------------------------------------- building


def _layer_history(layers: dict[int, str]) -> str:
    """``facts d3-d9, fact_archive d10-d18``: where an entry was, in order."""
    spans: list[list[Any]] = []
    for day in sorted(layers):
        if spans and spans[-1][0] == layers[day] and spans[-1][2] == day - 1:
            spans[-1][2] = day
        else:
            spans.append([layers[day], day, day])
    return ", ".join(f"{layer} d{first}" + (f"-d{last}" if last != first else "") for layer, first, last in spans)


def _snapshot_path(character: str, day: int, collection: str) -> str:
    """The snapshot file a collection came from, relative to the run directory."""
    base = f"snapshots/day-{day:02d}/root/memory"
    if collection.startswith("../"):
        return f"{base}/{collection[3:].split('/', 1)[0]}.json"
    file_part = collection.split("/", 1)[0] if collection.split("/", 1)[0] in (
        "persona", "pinned_facts", "shared_experiences", "behavior_notes",
    ) else collection
    return f"{base}/{character}/{file_part}.json"


def presence_tasks(box: WhiteBox, character: str) -> list[dict[str, Any]]:
    tasks = []
    truth = box.truth
    for fact_id, track in box.tracks.items():
        asked = [candidate for candidate in track.candidates if candidate.for_judge]
        if not asked:
            continue
        fact = track.fact
        about: dict[str, Any] = {
            "fact_id": fact_id, "text": fact.text, "said_on_day": fact.first_day, "said_at": fact.first_time,
            "said_in_message": fact.said[0].message, "ledger_seq": fact.said[0].ledger_seq,
        }
        if fact.superseded_by:
            newer = truth.facts[fact.superseded_by]
            about["taken_back_on_day"] = fact.superseded_on_day
            about["taken_back_by"] = {"fact_id": newer.fact_id, "text": newer.text}
        if fact.supersedes:
            older = truth.facts[fact.supersedes]
            about["replaces"] = {"fact_id": older.fact_id, "text": older.text, "said_on_day": older.first_day}
        focus = textmatch.tokens(fact.text) | textmatch.tokens(fact.said[0].message)
        candidates = [_candidate_row(candidate, character, focus) for candidate in asked]
        tasks.append({
            "task_id": f"mem-{fact_id}", "kind": "memory_presence", "day": fact.first_day,
            # The question, apart from the entries it is asked of: a run taken up again can say
            # another thing under the same fact id, and a label is a label for one statement.
            "digest": _digest_of(about),
            "title": fact.text[:60], "materials": {"fact": about, "candidates": candidates},
            "allowed_labels": list(PRESENCE_LABELS),
        })
    return tasks


def _candidate_row(candidate: Any, character: str, focus: frozenset[str]) -> dict[str, Any]:
    """A candidate as a task shows it. A long entry is shown as the sentences nearest to what is asked about."""
    last = max(candidate.layers)
    shown = textmatch.excerpt(candidate.text, focus, max_chars=MAX_CANDIDATE_CHARS)
    return {
        "key": candidate.key, "text": shown, "excerpt": shown != candidate.text, "where": _layer_history(candidate.layers),
        "pointer": {
            "type": "memory", "day": last, "layer": candidate.layers[last], "id": candidate.entry_id,
            "collection": candidate.collections.get(last, ""),
            "path": _snapshot_path(character, last, candidate.collections.get(last, "")),
        },
    }


def correction_tasks(box: WhiteBox, character: str) -> list[dict[str, Any]]:
    tasks = []
    for correction in box.truth.corrections:
        focus = textmatch.tokens(correction.old.text) | textmatch.tokens(correction.new.text)
        candidates = [
            _candidate_row(candidate, character, focus)
            for candidate, _auto in correction_candidates(box.tracks, correction, for_judge_only=True)
        ]
        if not candidates:
            continue
        sides = {
            "old": {
                "fact_id": correction.old.fact_id, "text": correction.old.text, "said_on_day": correction.old.first_day,
                "said_in_message": correction.old.said[0].message, "ledger_seq": correction.old.said[0].ledger_seq,
            },
            "new": {
                "fact_id": correction.new.fact_id, "text": correction.new.text, "said_on_day": correction.new.first_day,
                "said_in_message": correction.new.said[0].message, "ledger_seq": correction.new.said[0].ledger_seq,
            },
        }
        tasks.append({
            "task_id": f"corr-{correction.new.fact_id}", "kind": "correction_state", "day": correction.day,
            "digest": _digest_of(sides),
            "title": correction.new.text[:60],
            "labels_key": correction_key(correction),
            "materials": {**sides, "candidates": candidates},
            "allowed_labels": list(CORRECTION_LABELS),
        })
    return tasks


def audit_tasks(run_dir: Path, truth: Truth, messages: list[blackbox.Message]) -> list[dict[str, Any]]:
    calls = blackbox.CallIndex(run_dir)
    screens = blackbox.mentions(messages, truth)
    flagged = {row["seq"] for row in screens["earlier"]} | {row["seq"] for row in screens["after_correction"]}
    tasks = []
    for session_id, session in blackbox.sessions_of(messages).items():
        if not any(message.is_assistant for message in session):
            continue
        transcript = []
        for message in session:
            row: dict[str, Any] = {
                "seq": message.seq, "time": message.sim_time, "who": "user" if message.role == "user" else "neko",
                "kind": message.kind, "text": message.text,
            }
            pictures = message.images()
            if pictures:
                row["pictures"] = [
                    {"caption": picture.get("image_caption"), "shows": picture.get("image_depicts")} for picture in pictures
                ]
            if message.is_assistant:
                call = calls.call_for(message)
                if call is not None:
                    row["model_call"] = call
            if isinstance(message.raw.get("probe"), dict):
                row["probe"] = True
            transcript.append(row)
        end = session[-1].sim_time
        told = []
        for fact in truth.facts.values():
            if fact.first_time > end:
                continue
            row = {"fact_id": fact.fact_id, "text": fact.text, "said_on_day": fact.first_day, "said_at": fact.first_time}
            if fact.superseded_by and truth.facts[fact.superseded_by].first_time <= end:
                row["taken_back_by"] = fact.superseded_by
            if fact.supersedes:
                row["replaces"] = fact.supersedes
            told.append(row)
        tasks.append({
            "task_id": f"conv-{session_id}", "kind": "conversation_audit", "day": session[0].sim_day,
            "title": f"session {session_id}",
            # A session of a run that was taken up again can have grown or changed since it was
            # judged: what a judge is shown of it, the pictures and what she had told by then included.
            "digest": _digest_of({
                "transcript": [[row["seq"], row["who"], row["kind"], row["text"], row.get("pictures")] for row in transcript],
                "told_by_then": told,
            }),
            "materials": {
                "session_id": session_id, "transcript": transcript, "told_by_then": told,
                "look_at": sorted(message.seq for message in session if message.seq in flagged),
            },
            "allowed_verdicts": list(AUDIT_VERDICTS),
        })
    return tasks


def probe_tasks(messages: list[blackbox.Message], truth: Truth) -> list[dict[str, Any]]:
    by_seq = {message.seq: message for message in messages}
    ordered = sorted(by_seq)
    tasks = []
    for row in blackbox.probes(messages):
        if row["reply_seq"] is None:
            # Nothing came back (a rate limit, a timeout): there is no answer to judge, and an
            # empty one would be judged as dodging the question.
            continue
        position = ordered.index(row["question_seq"])
        before = [by_seq[seq] for seq in ordered[max(0, position - 4): position] if by_seq[seq].session_id == row["session_id"]]
        fact = truth.facts.get(str(row.get("fact_id") or ""))
        materials = {
            # What she said and when. How often she has said it since, or that she took it back
            # later, changes nothing about this question and this answer.
            "fact": {"fact_id": fact.fact_id, "text": fact.text, "said_on_day": fact.first_day} if fact is not None else {"fact_id": row.get("fact_id")},
            "question": row["question"], "question_seq": row["question_seq"], "expected": row["expected"],
            "answer": row["answer"], "reply_seq": row["reply_seq"],
            "before": [{"seq": item.seq, "who": "user" if item.role == "user" else "neko", "text": item.text} for item in before],
        }
        tasks.append({
            "task_id": f"probe-{row['question_seq']}", "kind": "probe_answer", "day": row["sim_day"],
            "title": row["question"][:60],
            # All a judge is shown: the fact, the question, the answer and its record, the talk before.
            "digest": _digest_of(materials),
            "materials": materials,
            "allowed_verdicts": list(PROBE_VERDICTS),
        })
    return tasks


def fingerprint(task: dict[str, Any]) -> str:
    """A name for what a task shows a judge: its digest, and for a task of candidates what it shows of each as well.

    It takes in more than the digest a verdict is stored with: where an
    entry was on which days is shown to a judge too, and a run that went on
    while a judge was thinking shows other days. Whoever reads a task and
    hands a verdict in later is held to this.
    """
    candidates = (task.get("materials") or {}).get("candidates")
    if candidates is None:
        return str(task.get("digest") or "")
    shown = sorted(
        ([str(candidate.get("key")), candidate.get("text"), candidate.get("where"), bool(candidate.get("excerpt"))] for candidate in candidates),
        key=lambda item: item[0],
    )
    return _digest_of([task.get("digest"), shown])


class TaskChanged(TaskError):
    """The task is no longer the one the verdict was worked out on."""


def _digest_of(value: Any) -> str:
    """A short name for the content a verdict was given on, to tell later whether it is still that content."""
    return hashlib.sha1(json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:12]


def build(run_dir: Path, box: WhiteBox) -> list[dict[str, Any]]:
    """Every task of a run's evaluation."""
    character = str((records.run_config(run_dir).get("neko") or {}).get("character_name") or "")
    messages = blackbox.load_messages(run_dir)
    return (
        presence_tasks(box, character) + correction_tasks(box, character)
        + audit_tasks(run_dir, box.truth, messages) + probe_tasks(messages, box.truth)
    )


def write_tasks(run_dir: Path, tasks: list[dict[str, Any]]) -> Path:
    path = eval_dir(run_dir) / TASKS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    # Tasks carry text out of the run's memory and conversation, and a judge is shown them.
    body = {"run": run_dir.name, "built_at_real": dt.datetime.now().isoformat(timespec="seconds"), "tasks": scrub_deep(tasks)}
    path.write_bytes(json.dumps(body, ensure_ascii=False, indent=1).encode("utf-8"))
    return path


def read_tasks(run_dir: Path) -> list[dict[str, Any]]:
    path = eval_dir(run_dir) / TASKS_FILE
    try:
        body = json.loads(path.read_bytes().decode("utf-8"))
    except FileNotFoundError as exc:
        raise TaskError(f"run {run_dir.name} has no judge tasks yet; evaluate it first") from exc
    except ValueError as exc:
        raise TaskError(f"{path.name} of run {run_dir.name} is not valid JSON") from exc
    tasks = body.get("tasks") if isinstance(body, dict) else None
    if not isinstance(tasks, list):
        raise TaskError(f"{path.name} of run {run_dir.name} holds no task list")
    return tasks


def task_by_id(run_dir: Path, task_id: str) -> dict[str, Any]:
    for task in read_tasks(run_dir):
        if task.get("task_id") == task_id:
            return task
    raise TaskError(f"no task {task_id!r} in run {run_dir.name}")


# ----------------------------------------------------------------------- verdicts


def _text(value: Any, limit: int, name: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise TaskError(f"{name} must be text")
    # Cleaned before it is cut: half a key left by the cut would be recognised by nobody.
    return scrub_text(value.strip())[:limit]


def _check_presence(task: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    labels = payload.get("labels")
    if not isinstance(labels, dict) or not labels:
        raise TaskError("a memory_presence verdict needs 'labels': an object from candidate key to label")
    known = {candidate["key"]: candidate for candidate in task["materials"]["candidates"]}
    unknown = sorted(key for key in labels if key not in known)
    if unknown:
        raise TaskError(f"not candidates of this task: {unknown[:5]}")
    missing = sorted(key for key in known if key not in labels)
    if missing:
        raise TaskError(f"every candidate needs a label; missing: {missing[:5]}")
    bad = sorted({str(label) for label in labels.values() if label not in PRESENCE_LABELS})
    if bad:
        raise TaskError(f"labels must be among {list(PRESENCE_LABELS)}; got {bad}")
    evidence = [
        {**known[key]["pointer"], "key": key, "label": label} for key, label in labels.items() if label not in ("no", "related")
    ]
    evidence.append({"type": "ledger", "seq": task["materials"]["fact"].get("ledger_seq"), "fact_id": task["materials"]["fact"]["fact_id"]})
    return {"labels": {key: str(labels[key]) for key in known}, "evidence": evidence}


def _check_correction(task: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    labels = payload.get("labels")
    if not isinstance(labels, dict) or not labels:
        raise TaskError("a correction_state verdict needs 'labels': an object from candidate key to label")
    known = {candidate["key"]: candidate for candidate in task["materials"]["candidates"]}
    unknown = sorted(key for key in labels if key not in known)
    if unknown:
        raise TaskError(f"not candidates of this task: {unknown[:5]}")
    missing = sorted(key for key in known if key not in labels)
    if missing:
        raise TaskError(f"every candidate needs a label; missing: {missing[:5]}")
    bad = sorted({str(label) for label in labels.values() if label not in CORRECTION_LABELS})
    if bad:
        raise TaskError(f"labels must be among {list(CORRECTION_LABELS)}; got {bad}")
    evidence = [{**known[key]["pointer"], "key": key, "label": label} for key, label in labels.items() if label != "neither"]
    for side in ("old", "new"):
        evidence.append({"type": "ledger", "seq": task["materials"][side].get("ledger_seq"), "fact_id": task["materials"][side]["fact_id"]})
    return {"labels": {key: str(labels[key]) for key in known}, "evidence": evidence}


def _check_audit(task: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    items = payload.get("items")
    if not isinstance(items, list):
        # Left out or null is no verdict: an audit that found nothing says so with an empty list.
        raise TaskError("a conversation_audit verdict needs 'items': a list (empty when nothing shows memory at work)")
    transcript = {row["seq"]: row for row in task["materials"]["transcript"]}
    facts = {row["fact_id"] for row in task["materials"]["told_by_then"]}
    checked: dict[int, dict[str, Any]] = {}
    evidence = []
    for item in items:
        if not isinstance(item, dict):
            raise TaskError("every item must be an object with 'seq' and 'verdict'")
        seq = item.get("seq")
        if isinstance(seq, bool) or not isinstance(seq, int) or seq not in transcript:
            raise TaskError(f"item seq {seq!r} is not a message of this session")
        if transcript[seq]["who"] != "neko":
            raise TaskError(f"message {seq} is the user's; only NEKO's messages are judged")
        if seq in checked:
            raise TaskError(f"message {seq} is listed twice; one message gets one verdict")
        verdict = item.get("verdict")
        if verdict not in AUDIT_VERDICTS:
            raise TaskError(f"verdicts must be among {list(AUDIT_VERDICTS)}; got {verdict!r}")
        fact_id = item.get("fact_id")
        if fact_id is not None and (not isinstance(fact_id, str) or fact_id not in facts):
            # A judge may name a fact loosely; an id that is not on the list is dropped, not refused.
            fact_id = None
        checked[seq] = {"seq": seq, "verdict": verdict, "fact_id": fact_id, "note": _text(item.get("note"), MAX_NOTE_CHARS, "note")}
        pointer: dict[str, Any] = {"type": "conversation", "seq": seq, "verdict": verdict}
        if transcript[seq].get("model_call") is not None:
            pointer["model_call"] = transcript[seq]["model_call"]
        if fact_id:
            pointer["fact_id"] = fact_id
        evidence.append(pointer)
    return {"items": [checked[seq] for seq in sorted(checked)], "evidence": evidence}


def _check_probe(task: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    verdict = payload.get("verdict")
    if verdict not in PROBE_VERDICTS:
        raise TaskError(f"a probe_answer verdict must be among {list(PROBE_VERDICTS)}; got {verdict!r}")
    materials = task["materials"]
    evidence = [{"type": "conversation", "seq": materials["question_seq"], "role": "question"}]
    if materials.get("reply_seq") is not None:
        evidence.append({"type": "conversation", "seq": materials["reply_seq"], "role": "answer"})
    return {"verdict": verdict, "evidence": evidence}


_CHECKS = {
    "memory_presence": _check_presence, "correction_state": _check_correction,
    "conversation_audit": _check_audit, "probe_answer": _check_probe,
}


def judge_name(kind: str, name: str) -> str:
    """``model:<model>`` or ``mcp:<agent>``: how a judge is called in the verdict file."""
    raw = str(name).strip()
    cleaned = "".join(char for char in raw if char.isalnum() or char in "-_.")[:60]
    if kind not in ("model", "mcp") or not cleaned:
        raise TaskError("a judge is named model:<model name> or mcp:<agent name> (letters, digits, '-', '_', '.')")
    if cleaned != raw:
        # "team/model" and "teammodel" would both be "teammodel", and the second would take the
        # first one's verdicts for its own. What was left out stays in the name as a short mark.
        cleaned = f"{cleaned[:51]}~{hashlib.sha1(raw.encode('utf-8')).hexdigest()[:8]}"
    return f"{kind}:{cleaned}"


def submit_verdict(
    run_dir: Path, task_id: str, judge: str, payload: dict[str, Any], *, usage: dict[str, Any] | None = None,
    judged_as: str | None = None,
) -> dict[str, Any]:
    """Check a verdict against its task and append it to the run's verdict file. Returns the stored row.

    A judge that hands in a second verdict for a task replaces its first: the
    latest one counts. The file itself keeps both.

    ``judged_as``: the :func:`fingerprint` of the task as the judge read it.
    Given, the verdict is stored only if the task still has it; a run that
    was evaluated again in the meantime may have put other content under the
    same task id, and a verdict on the earlier content says nothing of it.
    """
    if not isinstance(payload, dict):
        raise TaskError("a verdict is an object")
    if ":" not in judge or judge.split(":", 1)[0] not in ("model", "mcp") or not judge.split(":", 1)[1]:
        raise TaskError("judge must be model:<model name> or mcp:<agent name>")
    task = task_by_id(run_dir, task_id)
    if judged_as is not None and judged_as != fingerprint(task):
        raise TaskChanged(f"task {task_id} changed while it was being judged; the verdict was given on what it showed before")
    checked = _CHECKS[task["kind"]](task, payload)
    row = {
        "task_id": task_id, "kind": task["kind"], "judge": judge,
        "submitted_at_real": dt.datetime.now().isoformat(timespec="seconds"),
        **checked, "rationale": _text(payload.get("rationale"), MAX_RATIONALE_CHARS, "rationale"),
    }
    if task.get("digest"):
        row["task_digest"] = task["digest"]
    if usage:
        row["usage"] = usage
    path = eval_dir(run_dir) / VERDICTS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell():
            handle.seek(-1, os.SEEK_END)
            if handle.read(1) != b"\n":
                handle.write(b"\n")  # a write that was cut off must not swallow this one
        handle.write(json.dumps(row, ensure_ascii=False).encode("utf-8") + b"\n")
    return row


def verdicts(run_dir: Path, judge: str | None = None) -> dict[tuple[str, str], dict[str, Any]]:
    """The verdict that counts for every (task, judge): the latest one handed in."""
    latest: dict[tuple[str, str], dict[str, Any]] = {}
    for row in records.iter_jsonl(eval_dir(run_dir) / VERDICTS_FILE):
        if judge is not None and row.get("judge") != judge:
            continue
        latest[(str(row.get("task_id")), str(row.get("judge")))] = row
    return latest


def given_on(task: dict[str, Any], row: dict[str, Any]) -> bool:
    """Whether a stored verdict was given on what its task shows now: this fact, this transcript, this question and answer.

    A verdict that does not say what it was given on is not known to be on this.
    """
    return row.get("task_digest") == task.get("digest")


def standing(run_dir: Path, tasks: list[dict[str, Any]]) -> dict[str, int]:
    """Per judge, how many of its verdicts are on tasks as they are now.

    A verdict on a task that is gone, or on content its task no longer
    shows, stays on file and stands for nothing. Neither does one whose
    labels are all for entries the task has let go of: the fact reads as it
    did, and nothing of the verdict is used.
    """
    by_id = {task["task_id"]: task for task in tasks}
    counts: Counter[str] = Counter()
    for (task_id, judge), row in verdicts(run_dir).items():
        task = by_id.get(task_id)
        if task is None or not given_on(task, row):
            continue
        asked = (task.get("materials") or {}).get("candidates")
        if asked is None or {candidate["key"] for candidate in asked} & set(row.get("labels") or {}):
            counts[judge] += 1
    return dict(counts)


def covers(task: dict[str, Any], row: dict[str, Any]) -> bool:
    """Whether a stored verdict still answers its task as the task is now.

    The candidates of a task can change when the matcher does, and a session
    can grow when its run is taken up again. A verdict given on the earlier
    content stays on file (for candidates it keeps counting for the ones it
    shares with the task), but the task is open again for its judge.
    """
    if not given_on(task, row):
        return False
    if "candidates" in task.get("materials", {}):
        return {candidate["key"] for candidate in task["materials"]["candidates"]} <= set(row.get("labels") or {})
    return True


def judges(run_dir: Path) -> dict[str, dict[str, int]]:
    """Every judge that has handed something in, with its number of verdicts per kind of task."""
    table: dict[str, Counter[str]] = {}
    for (_task_id, judge), row in verdicts(run_dir).items():
        table.setdefault(judge, Counter())[str(row.get("kind"))] += 1
    return {judge: dict(counts) for judge, counts in sorted(table.items())}


def presence_labels(run_dir: Path, judge: str, tasks: list[dict[str, Any]]) -> dict[str, dict[str, str]]:
    """A judge's memory labels as the white-box evaluation takes them: fact id -> candidate key -> label.

    ``tasks``: the tasks as the run makes them now. A label counts for what
    is asked now. Labels given on a fact that has since come to read
    otherwise (the run was taken up again and said another thing under that
    id) are left out, and so is the label of an entry that is no longer
    asked about (a version of the daily memo that was the last one then and
    is one of the middle ones now): it goes by the matcher like every entry
    a judge is not asked about, and the report says how much rests on those.
    """
    asked_now = {task["task_id"]: task for task in tasks}
    labels: dict[str, dict[str, str]] = {}
    for (task_id, _judge), row in verdicts(run_dir, judge).items():
        task = asked_now.get(task_id)
        if task is None or not given_on(task, row):
            continue
        asked = {candidate["key"] for candidate in (task.get("materials") or {}).get("candidates") or []}
        given = {key: label for key, label in (row.get("labels") or {}).items() if key in asked}
        if row.get("kind") == "memory_presence" and task_id.startswith("mem-"):
            labels[task_id[4:]] = given
        elif row.get("kind") == "correction_state" and task_id.startswith("corr-"):
            # Under the name the white-box evaluation looks a correction's labels up by.
            labels[f"correction:{task_id[5:]}"] = given
    return labels


def progress(run_dir: Path) -> dict[str, Any]:
    """How many tasks there are of each kind, and how many each judge has done."""
    tasks = read_tasks(run_dir)
    totals = Counter(str(task.get("kind")) for task in tasks)
    by_id = {task["task_id"]: task for task in tasks}
    done: dict[str, Counter[str]] = {}
    for (task_id, judge), row in verdicts(run_dir).items():
        task = by_id.get(task_id)
        # Done is what a judge would not be handed again: a verdict on a session that has grown
        # since is on file and its task is open.
        if task is not None and covers(task, row):
            done.setdefault(judge, Counter())[str(task.get("kind"))] += 1
    return {
        "run": run_dir.name, "tasks": dict(totals), "tasks_total": len(tasks),
        "judges": {judge: dict(counts) for judge, counts in sorted(done.items())},
        "verdicts_on_file": judges(run_dir),
    }


# ---------------------------------------------------------------------- agreement


def kappa(pairs: list[tuple[str, str]]) -> float | None:
    """Cohen's kappa of two raters over paired labels; None when there is nothing to compare or no variation."""
    total = len(pairs)
    if not total:
        return None
    observed = sum(1 for left, right in pairs if left == right) / total
    left_counts = Counter(left for left, _right in pairs)
    right_counts = Counter(right for _left, right in pairs)
    expected = sum(left_counts[label] * right_counts[label] for label in left_counts) / (total * total)
    if expected >= 1.0:
        return None
    return round((observed - expected) / (1.0 - expected), 4)


def _units(task: dict[str, Any], row: dict[str, Any]) -> dict[str, tuple[str, str]]:
    """One judge's verdict on a task as comparable units: name -> (label, coarse label)."""
    kind = task["kind"]
    if kind in ("memory_presence", "correction_state"):
        # The entries the task asks about now: a label for one it has let go of is no part of it any more.
        asked = {candidate["key"] for candidate in task["materials"]["candidates"]}
        coarse = (lambda label: "holding" if label in ("holds", "partial") else "not_holding") if kind == "memory_presence" else (
            lambda label: "old" if label == "old" else "not_old"
        )
        return {
            f"{task['task_id']}|{key}": (label, coarse(label))
            for key, label in (row.get("labels") or {}).items() if key in asked
        }
    if kind == "conversation_audit":
        listed = {item["seq"]: item["verdict"] for item in row.get("items") or []}
        units = {}
        for message in task["materials"]["transcript"]:
            if message["who"] != "neko":
                continue
            verdict = listed.get(message["seq"], NO_CLAIM)
            coarse = "problem" if verdict in AUDIT_PROBLEMS else "correct_use" if verdict == "correct_use" else "nothing"
            units[f"{task['task_id']}|{message['seq']}"] = (verdict, coarse)
        return units
    verdict = str(row.get("verdict"))
    return {task["task_id"]: (verdict, "right" if verdict in ("correct", "partial") else "not_right")}


def agreement(run_dir: Path, judge_a: str, judge_b: str, tasks: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """How far two judges agree on the tasks both have done: per kind, the share of equal labels and Cohen's kappa.

    Counted twice: on the labels as given (``exact``) and on a coarser reading
    (``coarse``: holds the fact or not; a problem, a correct use, or nothing;
    answered right or not), which is what the scores are made of.

    ``tasks``: the tasks to hold the verdicts against; the run's task file when none are given.
    """
    tasks = {task["task_id"]: task for task in (read_tasks(run_dir) if tasks is None else tasks)}
    first, second = verdicts(run_dir, judge_a), verdicts(run_dir, judge_b)
    by_kind: dict[str, dict[str, list[tuple[str, str]]]] = {}
    shared_tasks: Counter[str] = Counter()
    disagreements: list[dict[str, Any]] = []
    for (task_id, _judge), row_a in first.items():
        row_b = second.get((task_id, judge_b))
        task = tasks.get(task_id)
        if row_b is None or task is None:
            continue
        if not (covers(task, row_a) and covers(task, row_b)):
            continue  # one of the two judged this before it changed: they did not judge the same thing
        shared_tasks[task["kind"]] += 1
        units_a, units_b = _units(task, row_a), _units(task, row_b)
        bucket = by_kind.setdefault(task["kind"], {"exact": [], "coarse": []})
        for name in sorted(set(units_a) & set(units_b)):
            bucket["exact"].append((units_a[name][0], units_b[name][0]))
            bucket["coarse"].append((units_a[name][1], units_b[name][1]))
            if units_a[name][1] != units_b[name][1] and len(disagreements) < 60:
                disagreements.append({"unit": name, judge_a: units_a[name][0], judge_b: units_b[name][0]})
    out: dict[str, Any] = {"run": run_dir.name, "judge_a": judge_a, "judge_b": judge_b, "by_kind": {}, "disagreements": disagreements}
    for kind, bucket in by_kind.items():
        row: dict[str, Any] = {"tasks": shared_tasks[kind], "units": len(bucket["exact"])}
        for level in ("exact", "coarse"):
            pairs = bucket[level]
            row[level] = {
                "agree": round(sum(1 for left, right in pairs if left == right) / len(pairs), 4) if pairs else None,
                "kappa": kappa(pairs),
            }
        out["by_kind"][kind] = row
    out["tasks_both_judged"] = sum(shared_tasks.values())
    return out


__all__ = [
    "AUDIT_PROBLEMS", "AUDIT_VERDICTS", "CORRECTION_LABELS", "EVAL_DIR_NAME", "KINDS", "NO_CLAIM", "PRESENCE_LABELS", "PROBE_VERDICTS",
    "TASKS_FILE", "TaskError", "VERDICTS_FILE", "agreement", "audit_tasks", "build", "correction_tasks", "covers", "eval_dir", "given_on", "judge_name",
    "judges", "kappa", "presence_labels", "presence_tasks", "probe_tasks", "progress", "read_tasks",
    "standing", "submit_verdict", "task_by_id", "verdicts", "write_tasks",
]
