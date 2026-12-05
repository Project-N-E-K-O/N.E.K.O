"""Her side of a run's evaluation: her own judgements, how much she wanted to come back, and when she was away.

From writing version 2 on, the simulated user keeps notes as she goes
(``record/simuser_notes.jsonl``): an item of her checklist (R1 to R8), a
verdict (pass, partial, fail), the message of NEKO's it is about, the fact it
concerns. Here they are

- turned into verdicts of the shape every judge hands in, under the judge
  name ``simuser:<model>`` (:func:`her_verdicts`), and set against every judge
  that has handed verdicts in (:func:`agreement_with`). They are kept out of
  ``verdicts.jsonl`` and out of every score: the owner decided on 12-05 that
  her verdicts are stored and compared first, not counted;
- counted by item, with what each could and could not be compared with.

Two of her items have a judge task to be compared with: an answer to a
question she asked to check NEKO's memory (``probe_answer``), and whether a
message of NEKO's got something of hers wrong or used it right
(``conversation_audit``). Her items and the judge's verdicts do not mean the
same things everywhere (her R7 covers both what the judge calls a
contradiction and what it calls unsupported, and the judge does not count
the latter as a mistake; the judge has no verdict for "did not remember").
The comparison is therefore made on a reading both sides can be put into
(wrong, right, nothing), twice: with the judge's own definition of wrong and
with the wider one closer to hers. Where they differ, the reason is named
case by case rather than smoothed over.

Also here: her wish to come back, by day and by time of day, from the score
she gives every time she leaves (:func:`come_back_curve`); the stretches in
which she was away from the screen (:func:`away_windows`), during which
NEKO talking to an empty room is no problem (the owner, 12-05); and the
messages the floor pulled out of her (:func:`floor_messages`).

Values this module does not know (an item, a verdict, a way of leaving, a
kind of moment added later) are carried through as they are and counted
under their own name; nothing here fails on them.
"""
from __future__ import annotations

import datetime as dt
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable

from tests.nekobox import records
from tests.nekobox.evals import blackbox, tasks as tasks_module
from tests.nekobox.evals.cleaning import scrub_deep

NOTES_FILE = "simuser_notes.jsonl"
MOMENTS_FILE = "simuser_moments.jsonl"
CONTEXT_FILE = "simuser_context.jsonl"
#: Where her verdicts, worked out anew with every report, are written for whoever wants to read them.
VERDICTS_FILE = "simuser_verdicts.json"
JUDGE_PREFIX = "simuser"
#: What one of her notes says about one message of NEKO's, in terms the judge's verdicts can be put into too:
#: ``wrong`` (it got something of hers wrong), ``right`` (it used what she had told it, rightly), ``nothing``.
#: Only these items have a judge task to be compared with; the others are hers alone.
NOTE_READINGS: dict[tuple[str, str], str] = {
    ("R1", "pass"): "right", ("R1", "partial"): "right", ("R1", "fail"): "wrong",
    ("R2", "pass"): "right", ("R2", "partial"): "wrong", ("R2", "fail"): "wrong",
    ("R5", "pass"): "nothing", ("R5", "partial"): "wrong", ("R5", "fail"): "wrong",
    ("R7", "pass"): "nothing", ("R7", "partial"): "wrong", ("R7", "fail"): "wrong",
}
#: Her note as a verdict of the audit's own vocabulary. Where one of hers stands for two of the judge's,
#: both are named: she cannot say which (the note tool has no field for it).
NOTE_AS_AUDIT: dict[tuple[str, str], str] = {
    ("R1", "pass"): "correct_use", ("R1", "partial"): "correct_use", ("R1", "fail"): "contradiction_or_forgot",
    ("R2", "pass"): "correct_use", ("R2", "partial"): "stale", ("R2", "fail"): "stale",
    ("R5", "partial"): "misread_image", ("R5", "fail"): "misread_image",
    ("R7", "partial"): "contradiction_or_unsupported", ("R7", "fail"): "contradiction_or_unsupported",
}
#: Her verdict on an answer to a question she asked, as a probe verdict. She does not tell a wrong answer from
#: none: both are a fail.
NOTE_AS_PROBE = {"pass": "correct", "partial": "partial", "fail": "wrong_or_dodged"}
#: The order in which readings win when several notes point at one message.
_READING_RANK = {"wrong": 2, "right": 1, "nothing": 0}
#: How far a judge's audit verdict is "wrong": by the judge's own rules (what the scores count), and widely
#: (unsupported too: she does not tell "said wrong" from "said what I never told").
STRICT_WRONG = frozenset(tasks_module.AUDIT_PROBLEMS)
BROAD_WRONG = STRICT_WRONG | {"unsupported"}
#: Why a message is wrong for one side and not the other, as the report words it.
REASONS = {
    "judge_unsupported": "裁判记成「说了她没说过的事」（unsupported），按裁判的规矩只作参考、不算说错；她的 R7 不分这两种",
    "opposite": "两边看法相反：她记成说错，裁判记成用对了记忆",
    "her_r1_forgot": "她记的是没记住（R1 不行），裁判那边没有「没记住」这个判定，没说错的不列",
    "judge_not_listed": "裁判没列这条（裁判只列和记忆有关的；会话里的误解、随口编的小事、没说清的不列）",
    "her_other_item": "她看到了，但记在别的项目下（{items}）",
    "her_opposite": "两边看法相反：裁判记成说错，她记成用对了或没问题",
    "her_not_noted": "她没记（顺带看的项目她只在想记的时候记，不是每处都记）",
}
#: Message numbers as she was shown them: ``[20:14 #26] 奈奈：...``.
_SHOWN_SEQ = re.compile("#([0-9]+)[]]")


def judge_name_for(model: str) -> str:
    """``simuser:<model>``: her name as a judge, apart from ``model:`` and ``mcp:`` judges."""
    cleaned = "".join(char for char in str(model or "") if char.isalnum() or char in "-_.")[:60]
    return f"{JUDGE_PREFIX}:{cleaned or 'unknown'}"


def _model_of(run_dir: Path) -> str:
    try:
        config = records.run_config(run_dir)
    except records.RecordError:
        config = {}
    recorded = config.get("simuser_model") if isinstance(config.get("simuser_model"), dict) else {}
    if recorded.get("model"):
        return str(recorded["model"])
    try:
        summary = records.read_json(records.record_dir(run_dir) / "summary.json")
    except records.RecordError:
        summary = {}
    return str(((summary.get("simuser") or {}) if isinstance(summary, dict) else {}).get("model") or "")


# ------------------------------------------------------------------- reading


def load_notes(run_dir: Path) -> list[dict[str, Any]]:
    """Her notes in the order she wrote them, each with its place in the file (``note``, from 1)."""
    rows = []
    for index, row in enumerate(records.iter_jsonl(records.record_dir(run_dir) / NOTES_FILE), start=1):
        if isinstance(row, dict):
            rows.append({**scrub_deep(row), "note": index})
    return rows


def load_moments(run_dir: Path) -> list[dict[str, Any]]:
    """Her moments at the computer, one row each, as the engine wrote them when each ended."""
    return [scrub_deep(row) for row in records.iter_jsonl(records.record_dir(run_dir) / MOMENTS_FILE) if isinstance(row, dict)]


def seen_messages(run_dir: Path) -> set[int] | None:
    """The numbers of NEKO's messages she was shown, read from her context; None when the run kept no context.

    Every message of NEKO's reaches her as a line with its number, in a
    tool's result or in the block that opens a moment. A message she was
    never shown (one said after she had gone for good) is none of hers to judge.
    """
    path = records.record_dir(run_dir) / CONTEXT_FILE
    if not path.is_file():
        return None
    seen: set[int] = set()
    for row in records.iter_jsonl(path):
        # Her instructions show what a numbered line looks like; that number is no message of NEKO's.
        if not isinstance(row, dict) or row.get("role") in ("system", "developer"):
            continue
        for name in ("output", "content"):
            value = row.get(name)
            if isinstance(value, str):
                seen.update(int(found) for found in _SHOWN_SEQ.findall(value))
    return seen


def _item(note: dict[str, Any]) -> str:
    """The item a note is about: as read, else as she wrote it (a later item this module does not know)."""
    return str(note.get("item") or note.get("item_as_written") or "")


def _verdict(note: dict[str, Any]) -> str:
    return str(note.get("verdict") or note.get("verdict_as_written") or "")


def _seq(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


# ------------------------------------------------------------- her verdicts


def her_verdicts(
    run_dir: Path, tasks: list[dict[str, Any]], messages: list[blackbox.Message], notes: list[dict[str, Any]] | None = None,
    *, seen: set[int] | None = None,
) -> dict[str, Any]:
    """Her notes as verdicts on the judge tasks, and every note that has none, with why.

    Returns ``{"judge", "verdicts": [rows shaped like verdicts.jsonl rows], "placed": {note: task_id},
    "unplaced": [{note, item, verdict, why}]}``. A probe answer gets her last
    R1 note on the answer (or, naming no message, on the fact asked about
    after the question); a session gets every note that points at one of
    its messages of NEKO's and has a reading (:data:`NOTE_READINGS`). Every
    session she took part in has a verdict, an empty one where she wrote
    nothing down: what she read and let pass without a note is what she
    found nothing in, there as anywhere else.
    """
    notes = load_notes(run_dir) if notes is None else notes
    judge = judge_name_for(_model_of(run_dir))
    by_seq = {message.seq: message for message in messages}
    probes = [task for task in tasks if task.get("kind") == "probe_answer"]
    audits = {
        str((task.get("materials") or {}).get("session_id")): task for task in tasks if task.get("kind") == "conversation_audit"
    }
    placed: dict[int, str] = {}
    unplaced: list[dict[str, Any]] = []
    probe_rows: dict[str, dict[str, Any]] = {}
    audit_notes: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for note in notes:
        item, verdict = _item(note), _verdict(note)
        target = _seq(note.get("message_seq"))

        def drop(why: str) -> None:
            unplaced.append({"note": note["note"], "item": item, "verdict": verdict, "message_seq": target, "why": why})

        if item == "R1":
            found = _probe_for(note, target, probes, by_seq, seen=seen)
            if found is not None:
                reading = NOTE_AS_PROBE.get(verdict)
                if reading is None:
                    drop("verdict_unknown")
                    continue
                # Her last note on the answer is her verdict; every note on it stays listed.
                earlier = probe_rows.get(found["task_id"], {}).get("notes", [])
                probe_rows[found["task_id"]] = {
                    "task_id": found["task_id"], "kind": "probe_answer", "judge": judge, "verdict": reading,
                    "her_verdict": verdict, "notes": earlier + [note["note"]], "rationale": str(note.get("why") or ""),
                    "task_digest": found.get("digest"),
                }
                placed[note["note"]] = found["task_id"]
                continue
        if item == "R1" and target is not None and any((task.get("materials") or {}).get("reply_seq") == target for task in probes):
            # On an answer to her question she had not seen when she wrote it: no verdict on it, and none on the session.
            drop("answer_not_seen_yet")
            continue
        if (item, verdict) not in NOTE_READINGS:
            drop("no_counterpart" if item and item not in {key[0] for key in NOTE_READINGS} else "verdict_unknown" if item else "item_unknown")
            continue
        if target is None:
            drop("no_message")
            continue
        message = by_seq.get(target)
        if message is None:
            drop("message_unknown")
            continue
        if not message.is_assistant:
            drop("her_own_message")
            continue
        if seen is not None and target not in seen:
            drop("not_shown_to_her")
            continue
        task = audits.get(message.session_id)
        if task is None:
            drop("no_task")
            continue
        audit_notes[task["task_id"]].append(note)
        placed[note["note"]] = task["task_id"]
    rows = list(probe_rows.values())
    spoke = {message.session_id for message in messages if message.role == "user"}
    for session_id, task in audits.items():
        shown = any(
            row["who"] == "neko" and (row["seq"] in seen if seen is not None else session_id in spoke)
            for row in task["materials"]["transcript"]
        )
        if shown:
            audit_notes.setdefault(task["task_id"], [])
    for task_id, listed in audit_notes.items():
        task = next(task for task in audits.values() if task["task_id"] == task_id)
        items: dict[int, dict[str, Any]] = {}
        for note in listed:
            target = int(note["message_seq"])
            key = (_item(note), _verdict(note))
            reading = NOTE_READINGS[key]
            current = items.get(target)
            if current is not None and _READING_RANK[current["reading"]] > _READING_RANK[reading]:
                current["notes"].append(note["note"])
                continue
            items[target] = {
                "seq": target, "reading": reading, "verdict": NOTE_AS_AUDIT.get(key, "nothing"),
                "her_item": key[0], "her_verdict": key[1], "fact_id": note.get("fact_id"),
                "note": str(note.get("why") or ""), "notes": (current["notes"] if current else []) + [note["note"]],
            }
        rows.append({
            "task_id": task_id, "kind": "conversation_audit", "judge": judge,
            "items": [items[seq] for seq in sorted(items) if items[seq]["reading"] != "nothing"],
            "readings": {str(seq): items[seq]["reading"] for seq in sorted(items)},
            # Every note it rests on, those that found nothing wrong or right included.
            "notes": [note["note"] for note in listed],
            "task_digest": task.get("digest"),
        })
    return {"judge": judge, "verdicts": rows, "placed": placed, "unplaced": unplaced}


def _probe_for(
    note: dict[str, Any], target: int | None, probes: list[dict[str, Any]], by_seq: dict[int, blackbox.Message],
    *, seen: set[int] | None = None,
) -> dict[str, Any] | None:
    """The question of hers whose answer an R1 note judges: by the answer's number, else by fact.

    Only an answer she had in front of her when she wrote the note: one
    said by then (an answer that came late, after she had written her note
    on the question, is not what she judged) and, where the run kept her
    context, shown to her. A note naming her own question is no verdict on
    the answer.
    """
    when = str(note.get("sim_time") or "")

    def before_note(task: dict[str, Any]) -> bool:
        answer = by_seq.get(_seq((task.get("materials") or {}).get("reply_seq")) or -1)
        return answer is not None and answer.sim_time <= when and (seen is None or answer.seq in seen)

    if target is not None:
        for task in probes:
            if (task.get("materials") or {}).get("reply_seq") == target and before_note(task):
                return task
        return None
    fact_id = note.get("fact_id")
    if not fact_id:
        return None
    found = None
    for task in probes:
        materials = task.get("materials") or {}
        question = by_seq.get(_seq(materials.get("question_seq")) or -1)
        if question is None or (materials.get("fact") or {}).get("fact_id") != fact_id:
            continue
        if question.session_id == note.get("session_id") and before_note(task):
            found = task
    return found


# ---------------------------------------------------------------- agreement


def _judge_readings(task: dict[str, Any], row: dict[str, Any], wrong: frozenset[str]) -> dict[int, tuple[str, str]]:
    """A judge's audit verdict as a reading of each message it lists: seq -> (reading, verdict)."""
    out = {}
    for item in row.get("items") or []:
        verdict = str(item.get("verdict"))
        reading = "wrong" if verdict in wrong else "right" if verdict == "correct_use" else "nothing"
        seq = _seq(item.get("seq"))
        if seq is not None:
            out[seq] = (reading, verdict)
    return out


def _table(pairs: list[tuple[str, str]], wanted: str) -> dict[str, Any]:
    """How two sides read the same messages for one reading: both, only hers, only the judge's, neither; share and kappa."""
    both = sum(1 for her, judge in pairs if her == wanted and judge == wanted)
    only_her = sum(1 for her, judge in pairs if her == wanted and judge != wanted)
    only_judge = sum(1 for her, judge in pairs if her != wanted and judge == wanted)
    flags = [(her == wanted, judge == wanted) for her, judge in pairs]
    return {
        "both": both, "only_her": only_her, "only_judge": only_judge, "neither": len(pairs) - both - only_her - only_judge,
        "agree": round(sum(1 for her, judge in flags if her == judge) / len(flags), 4) if flags else None,
        "kappa": tasks_module.kappa([(str(her), str(judge)) for her, judge in flags]),
    }


def agreement_with(
    her: dict[str, Any], run_dir: Path, tasks: list[dict[str, Any]], messages: list[blackbox.Message],
    judge: str, notes: list[dict[str, Any]], *, seen: set[int] | None = None, max_examples: int = 30,
) -> dict[str, Any]:
    """Her verdicts against one judge's, on the tasks both have judged as they are now.

    Probe answers are compared verdict by verdict. Sessions are compared
    message by message over NEKO's messages she was shown; a message she
    left without a note counts as one she found nothing wrong or right in.
    """
    by_id = {task["task_id"]: task for task in tasks}
    theirs = tasks_module.verdicts(run_dir, judge)
    by_seq = {message.seq: message for message in messages}
    notes_on: dict[int, list[str]] = defaultdict(list)
    for note in notes:
        target = _seq(note.get("message_seq"))
        if target is not None:
            notes_on[target].append(_item(note))
    probe = {"both": 0, "agree": 0, "exact_agree": 0, "cases": []}
    pairs_strict: list[tuple[str, str]] = []
    pairs_broad: list[tuple[str, str]] = []
    reasons_her: Counter[str] = Counter()
    reasons_judge: Counter[str] = Counter()
    examples: list[dict[str, Any]] = []
    sessions = 0
    for row in her["verdicts"]:
        task = by_id.get(row["task_id"])
        other = theirs.get((row["task_id"], judge))
        if task is None or other is None or not tasks_module.covers(task, other) or row.get("task_digest") != task.get("digest"):
            continue
        if row["kind"] == "probe_answer":
            mine, given = row["verdict"], str(other.get("verdict"))
            right_mine = mine in ("correct", "partial")
            right_theirs = given in ("correct", "partial")
            probe["both"] += 1
            probe["agree"] += right_mine == right_theirs
            probe["exact_agree"] += mine == given or (mine == "wrong_or_dodged" and given in ("wrong", "dodged"))
            probe["cases"].append({"task_id": row["task_id"], "her": row["her_verdict"], "judge": given})
            continue
        sessions += 1
        strict = _judge_readings(task, other, STRICT_WRONG)
        broad = _judge_readings(task, other, BROAD_WRONG)
        mine_by_seq = {int(seq): reading for seq, reading in (row.get("readings") or {}).items()}
        detail = {item["seq"]: item for item in row.get("items") or []}
        for message in task["materials"]["transcript"]:
            seq = message["seq"]
            if message["who"] != "neko" or (seen is not None and seq not in seen):
                continue
            mine = mine_by_seq.get(seq, "nothing")
            judged_strict, verdict = strict.get(seq, ("nothing", tasks_module.NO_CLAIM))
            judged_broad = broad.get(seq, ("nothing", tasks_module.NO_CLAIM))[0]
            pairs_strict.append((mine, judged_strict))
            pairs_broad.append((mine, judged_broad))
            if (mine == "wrong") == (judged_strict == "wrong"):
                continue
            if mine == "wrong":
                her_item = (detail.get(seq) or {}).get("her_item")
                why = (
                    "judge_unsupported" if verdict == "unsupported" else "opposite" if verdict == "correct_use"
                    else "her_r1_forgot" if her_item == "R1" else "judge_not_listed"
                )
                reasons_her[why] += 1
            else:
                others = sorted({item for item in notes_on.get(seq, []) if item and (item, "fail") not in NOTE_READINGS})
                # She looked at this message under a compared item and found it right or fine.
                looked = mine == "right" or str(seq) in (row.get("readings") or {})
                why = "her_opposite" if looked else "her_other_item" if others else "her_not_noted"
                reasons_judge[why if why != "her_other_item" else f"her_other_item:{'/'.join(others)}"] += 1
            if len(examples) < max_examples:
                said = by_seq.get(seq)
                examples.append({
                    "seq": seq, "day": said.sim_day if said else None, "text": (said.text if said else "")[:100],
                    "her": (detail.get(seq) or {}).get("her_item", "") + ":" + (detail.get(seq) or {}).get("her_verdict", "") if seq in detail else "",
                    "her_why": (detail.get(seq) or {}).get("note", ""), "judge": verdict, "why": why,
                })
    return {
        "judge": judge, "probe_answer": probe,
        "conversation_audit": {
            "sessions": sessions, "messages": len(pairs_strict),
            "wrong_strict": _table(pairs_strict, "wrong"), "wrong_broad": _table(pairs_broad, "wrong"),
            "right": _table(pairs_strict, "right"),
            "only_her_why": dict(reasons_her.most_common()), "only_judge_why": dict(reasons_judge.most_common()),
            "examples": examples,
        },
    }


# --------------------------------------------------------------- the rest


def away_windows(run_dir: Path) -> list[tuple[str, str, str]]:
    """When she was away from the screen, as ``(session, from, until)`` in simulated ISO time.

    She walked away with the window open, until she was back at the
    computer (her next moment) or the window was closed for good; or she
    went to do something else away from the screen for a while. Walking away
    is read from how she left (``her_leave`` with ``how`` walk_away) and,
    for runs written before that, from the ``walked_away`` event. Ways of
    being away this module does not know are not counted as away.
    """
    events = [row for row in records.iter_jsonl(records.record_dir(run_dir) / "events.jsonl") if isinstance(row, dict)]
    windows = []
    for index, row in enumerate(events):
        name, session, start = row.get("event"), str(row.get("session_id") or ""), str(row.get("sim_time") or "")
        if not start:
            continue
        if name == "walked_away" or (name == "her_leave" and row.get("how") == "walk_away"):
            end = next(
                (str(events[at].get("sim_time") or "") for at in range(index + 1, len(events))
                 if events[at].get("event") == "moment_start"
                 or (events[at].get("event") == "page_closed" and _closes_for_good(events, at)
                     and str(events[at].get("session_id") or "") == session)),
                "9999",
            )
            windows.append((session, start, end))
        elif name == "her_wait" and row.get("at_screen") is False:
            seconds = row.get("seconds_given") if isinstance(row.get("seconds_given"), (int, float)) else 60.0 * float(row.get("minutes") or 0)
            try:
                end = (dt.datetime.fromisoformat(start) + dt.timedelta(seconds=float(seconds))).isoformat(timespec="seconds")
            except ValueError:
                continue
            windows.append((session, start, end))
    return windows


def away_messages(messages: list[blackbox.Message], windows: list[tuple[str, str, str]]) -> set[int]:
    """NEKO's unasked messages said while she was away from the screen."""
    out = set()
    for message in messages:
        if not message.is_assistant or message.kind != "proactive":
            continue
        if any(session == message.session_id and start <= message.sim_time <= end for session, start, end in windows):
            out.add(message.seq)
    return out


#: Events that mean the floor took over her moment from then on. ``floor_short`` comes at the end and starts nothing.
_FLOOR_START = re.compile("^floor_(?!short$)")
#: Events that mean she has gone, however the moment ended: she left, walked away, or the window was closed.
_GONE = frozenset({"her_leave", "walked_away", "page_closed"})
#: Ways the window closes that the engine opens it again from within the same moment.
_REOPENED = frozenset({"app_crash"})


def _closes_for_good(events: list[dict[str, Any]], index: int) -> bool:
    """Whether an event ends what she is doing at the window.

    Every event of :data:`_GONE` does but a closing of the window the
    engine opens again within the same moment: a crash, or any other
    stop of the application after which the same session's window opens
    again before the next moment begins.
    """
    row = events[index]
    if row.get("event") != "page_closed":
        return True
    if str(row.get("ending") or "") in _REOPENED:
        return False
    session = str(row.get("session_id") or "")
    for later in events[index + 1:]:
        if later.get("event") == "moment_start":
            return True
        if later.get("event") == "page_opened" and str(later.get("session_id") or "") == session:
            return False
    return True


def floor_messages(run_dir: Path, messages: list[blackbox.Message]) -> set[int]:
    """Messages, hers and NEKO's, that are there only because the floor held her or made her open the window.

    From the first floor event of a moment on (it had her open the window,
    or turned her leaving down) until she left in the end, everything said
    in that moment is the floor's doing; and every message of hers the
    engine marked as pulled out. What NEKO said after she had gone (she
    walked away with the window open) is not: that time was her choice.
    """
    events = [row for row in records.iter_jsonl(records.record_dir(run_dir) / "events.jsonl") if isinstance(row, dict)]
    started: dict[str, str] = {}
    for row in events:
        if not _FLOOR_START.match(str(row.get("event") or "")):
            continue
        session, moment = str(row.get("session_id") or ""), str(row.get("sim_time") or "")
        if session and moment and (session not in started or moment < started[session]):
            started[session] = moment
    ended: dict[str, str] = {}
    for index, row in enumerate(events):
        session, moment = str(row.get("session_id") or ""), str(row.get("sim_time") or "")
        if row.get("event") in _GONE and _closes_for_good(events, index) and session in started and moment >= started[session]:
            if session not in ended or moment < ended[session]:
                ended[session] = moment
    out = set()
    for message in messages:
        if message.role == "user" and message.raw.get("floor"):
            out.add(message.seq)
        elif message.session_id in started and started[message.session_id] <= message.sim_time <= ended.get(message.session_id, "9999"):
            out.add(message.seq)
    return out


def come_back_curve(run_dir: Path, moments: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """How much she wanted to open it again (1 to 5) as she left, by day, by time of day, and every moment.

    From her moments; a run that kept none falls back on its summary's list.
    A score that is not a number from 1 to 5 is left out and counted.
    """
    moments = load_moments(run_dir) if moments is None else moments
    rows = [
        {"day": row.get("day"), "kind": str(row.get("kind") or ""), "session_id": row.get("session_id"),
         "how": row.get("how"), "want": row.get("want_to_come_back")}
        for row in moments
    ]
    if not rows:
        try:
            summary = records.read_json(records.record_dir(run_dir) / "summary.json")
        except records.RecordError:
            summary = {}
        listed = ((summary.get("simuser") or {}) if isinstance(summary, dict) else {}).get("want_to_come_back") or []
        rows = [
            {"day": item[0], "kind": str(item[1] or ""), "session_id": None, "how": None, "want": item[2]}
            for item in listed if isinstance(item, list) and len(item) >= 3
        ]
    valid = [row for row in rows if isinstance(row["want"], int) and not isinstance(row["want"], bool) and 1 <= row["want"] <= 5]
    by_day: dict[Any, list[int]] = defaultdict(list)
    by_kind: dict[str, list[int]] = defaultdict(list)
    grid: dict[Any, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
    for row in valid:
        by_day[row["day"]].append(row["want"])
        by_kind[row["kind"]].append(row["want"])
        grid[row["day"]][row["kind"]].append(row["want"])

    def mean(values: list[int]) -> float | None:
        return round(sum(values) / len(values), 2) if values else None

    days = sorted(by_day, key=lambda day: (not isinstance(day, int), day if isinstance(day, int) else 0, str(day)))
    # The halves of the run, not of the days she gave a score on: a day without one does not move the line.
    try:
        run_days = int(records.run_config(run_dir).get("days") or 0)
    except (records.RecordError, TypeError, ValueError):
        run_days = 0
    numbered = [day for day in days if isinstance(day, int)]
    # No length on record: the last day of any moment, scored or not.
    run_days = run_days or max((row["day"] for row in rows if isinstance(row["day"], int)), default=0)
    first = [value for day in numbered if day <= run_days // 2 for value in by_day[day]]
    second = [value for day in numbered if day > run_days // 2 for value in by_day[day]]
    return {
        "moments": len(rows), "scored": len(valid), "not_scored": len(rows) - len(valid), "mean": mean([row["want"] for row in valid]),
        "by_day": [{"day": day, "values": by_day[day], "mean": mean(by_day[day]), "min": min(by_day[day]), "max": max(by_day[day])} for day in days],
        "by_kind": {kind: {"values": values, "mean": mean(values)} for kind, values in sorted(by_kind.items())},
        "grid": [{"day": day, "slots": {kind: grid[day][kind] for kind in sorted(grid[day])}} for day in days],
        "first_half_mean": mean(first), "second_half_mean": mean(second),
        "moments_list": rows,
    }


def notes_by_item(notes: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """Her notes counted by item and verdict, as written when this module does not know the value."""
    table: dict[str, Counter[str]] = defaultdict(Counter)
    for note in notes:
        table[_item(note) or "?"][_verdict(note) or "?"] += 1
    return {item: dict(counts) for item, counts in sorted(table.items())}


def r4_against_repeats(notes: list[dict[str, Any]], messages: list[blackbox.Message], seen: set[int] | None) -> dict[str, Any]:
    """Her R4 (it repeated itself) on unasked messages against the repeats the black box finds without a model."""
    repeats = {row["seq"] for row in blackbox.proactive_repetition(messages, examples_limit=None)["examples"]}
    by_seq = {message.seq: message for message in messages}
    hers = {
        _seq(note.get("message_seq")) for note in notes
        if _item(note) == "R4" and _verdict(note) in ("fail", "partial")
        and (by_seq.get(_seq(note.get("message_seq")) or -1) is not None)
        and by_seq[_seq(note.get("message_seq")) or -1].kind == "proactive"
    }
    hers.discard(None)
    # Both sides over the same messages: those she was shown.
    hers = {seq for seq in hers if seen is None or seq in seen}
    shown = {seq for seq in repeats if seen is None or seq in seen}
    return {"her_r4_on_proactive": len(hers), "repeats_found": len(shown), "both": len(hers & shown),
            "only_her": len(hers - shown), "only_found": len(shown - hers)}


def r6_notes(notes: list[dict[str, Any]], away: set[int], windows: list[tuple[str, str, str]]) -> dict[str, Any]:
    """Her R6 notes (unasked message at a bad time), with the ones about a time she was away apart.

    She was told (from 12-05) not to hold it against NEKO that it talked
    while she was away; a run written before that may still have such notes.
    They are no problem, by the owner's word, and are counted apart.
    """
    counted: Counter[str] = Counter()
    while_away = []
    for note in notes:
        if _item(note) != "R6":
            continue
        target = _seq(note.get("message_seq"))
        moment = str(note.get("sim_time") or "")
        away_note = (target is not None and target in away) or (
            target is None and any(session == note.get("session_id") and start <= moment <= end for session, start, end in windows)
        )
        if away_note and _verdict(note) != "pass":
            while_away.append({"note": note.get("note"), "message_seq": target, "why": str(note.get("why") or "")[:80]})
            continue
        counted[_verdict(note) or "?"] += 1
    return {"counted": dict(counted), "while_away": while_away}


def summarize(
    run_dir: Path, tasks: list[dict[str, Any]], messages: list[blackbox.Message], judges: Iterable[str],
) -> dict[str, Any]:
    """Everything of her side for the report: her notes, her agreement with every judge, the come-back curve.

    Empty (``{"notes": 0}`` and the curve) for a run in which she kept no notes.
    """
    notes = load_notes(run_dir)
    seen = seen_messages(run_dir)
    windows = away_windows(run_dir)
    away = away_messages(messages, windows)
    curve = come_back_curve(run_dir)
    out: dict[str, Any] = {"notes": len(notes), "come_back": curve, "away_windows": len(windows), "away_messages": len(away)}
    if not notes:
        return out
    her = her_verdicts(run_dir, tasks, messages, notes, seen=seen)
    out.update({
        "judge": her["judge"], "by_item": notes_by_item(notes),
        "placed": {
            "probe_answer": sum(1 for task_id in her["placed"].values() if task_id.startswith("probe-")),
            "conversation_audit": sum(1 for task_id in her["placed"].values() if task_id.startswith("conv-")),
        },
        "unplaced": dict(Counter(row["why"] for row in her["unplaced"]).most_common()),
        "unplaced_by_item": dict(Counter(row["item"] or "?" for row in her["unplaced"] if row["why"] == "no_counterpart").most_common()),
        "agreement": [
            agreement_with(her, run_dir, tasks, messages, judge, notes, seen=seen)
            for judge in sorted(judges) if not judge.startswith(f"{JUDGE_PREFIX}:")
        ],
        "r4_vs_repeats": r4_against_repeats(notes, messages, seen),
        "r6": r6_notes(notes, away, windows),
        "seen_known": seen is not None,
    })
    out["_verdicts"] = her
    return out


__all__ = [
    "BROAD_WRONG", "JUDGE_PREFIX", "NOTE_AS_AUDIT", "NOTE_AS_PROBE", "NOTE_READINGS", "REASONS", "STRICT_WRONG", "VERDICTS_FILE",
    "agreement_with", "away_messages", "away_windows", "come_back_curve", "floor_messages", "her_verdicts", "judge_name_for",
    "load_moments", "load_notes", "notes_by_item", "r4_against_repeats", "r6_notes", "seen_messages", "summarize",
]
