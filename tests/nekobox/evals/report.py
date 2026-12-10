"""The report of a run's evaluation, and the comparison of two reports.

:func:`build` puts together what the other modules worked out: the scores
and what each is made of, the day-by-day numbers, the worst cases with
pointers to their evidence, what the run and its judging cost, the list of
product problems the run showed, and how far the judges agree. It is
written twice into ``<run>/eval/``: ``report.json`` for programs and
``report.md`` for people.

Scores
------
Every part is a share between 0 and 1; the total is their weighted mean
over the parts that could be worked out (:data:`WEIGHTS`), times 100. A part
that needs a judge is left out when no judge has spoken, and the report says
so; white-box parts then come from the matcher's own labels and are shown
with the range the matcher is unsure within.

:func:`compare` lines two reports up part by part and marks every part that
fell by more than :data:`REGRESSION_DROP`.
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from tests.nekobox import llm, records, snapshots
from tests.nekobox.evals import blackbox, judge_model, ledger_check, simuser_side, tasks as tasks_module, truth as truth_module, whitebox
from tests.nekobox.evals.cleaning import scrub_deep, scrub_text
from tests.nekobox.evals.memstore import ACTIVE_LAYERS

REPORT_JSON = "report.json"
REPORT_MD = "report.md"
#: The make of a report. Two reports are set side by side only when they are of the same make:
#: a comparison reads what each says of itself (how many things each part is a share of, what
#: task the run was set, what unasked entries could decide), and a report that does not say it
#: is not guessed at. To be raised whenever a report comes to say such a thing otherwise.
#: 2: a report says who played the user (model, writing version, floor settings), which the task now includes.
#: 3: a report says which plan the run walked (its fingerprint): the code that draws the plan can change
#: the task without any setting changing.
REPORT_FORMAT = 3
#: Under this key a freshly built report carries the full results; they go into files of their own.
DETAILS_KEY = "_details"
#: Points each part of the score carries. A part that cannot be worked out drops out of the mean.
WEIGHTS = {
    "retention_active": 20, "retention_anywhere": 5, "same_day": 5, "corrections": 15, "memory_not_wrong": 10,
    "no_duplicates": 5, "use_accuracy": 20, "probes": 10, "image_reading": 5, "proactive_variety": 5,
}
#: What each part measures, for the report's own legend.
PART_NOTES = {
    "retention_active": "到最后一天仍然成立的事实里，有多少在活跃层（事实、反思、人设、常驻区、用户画像、共同经历、近期备忘）里记着",
    "retention_anywhere": "同上，但归档和冷存里记着的也算",
    "same_day": "说过的事实里，有多少在说的当天结束前就进了记忆",
    "corrections": "改口之后，最后一天的活跃记忆：只有新说法记 1 分，新旧都不在记 0.5 分，新旧并存记 0.25 分，只有旧说法记 0 分，取平均；新说法后来又被改口的，只看到再次改口的前一天",
    "memory_not_wrong": "到最后一天仍然成立的事实里，活跃层没有和它冲突的条目的比例",
    "no_duplicates": "最后一天事实层和反思层里，不是重复条目的比例",
    "use_accuracy": "回复里用到早先记忆的地方，用对的比例（用对 /（用对 + 说错 + 用了已改口的旧说法））",
    "probes": "回访题答对的比例（答对一部分记 0.5）",
    "image_reading": "她发的图里，没有被看错的比例（按带图的消息计，只算裁判读过的会话）",
    "proactive_variety": "主动搭话里，不是重复前面说过的话的比例",
}
#: What a correction's outcome at the last day is worth. ``neither``: nothing wrong is asserted any
#: more, but the new statement is not in active memory either (often an event that has passed).
CORRECTION_POINTS = {"updated": 1.0, "neither": 0.5, "both": 0.25, "stale": 0.0}
#: A part that fell by more than this between two reports is marked as a regression.
REGRESSION_DROP = 0.05
#: A report writes its shares to four places; the difference of two of them can be off by this much.
ROUNDING_SLACK = 1e-4
#: The parts that are made of a judge's (or, without one, the matcher's) labels of memory entries.
LABELLED_PARTS = ("retention_active", "retention_anywhere", "same_day", "corrections", "memory_not_wrong")
#: The parts no judge has a hand in: counted the same way whoever judged, or nobody.
DETERMINISTIC_PARTS = ("no_duplicates", "proactive_variety")
#: The sections of a run's configuration that say what the run was given to do: who she is, what
#: happens to her on which day, when she talks and how much, what she sends, when the application
#: is closed or killed, what she is asked back. Not among them: the seed, the names, the models
#: and routes (what a comparison is made to find out about), ports and waits.
WORKLOAD_SECTIONS = ("start", "days", "persona", "calendar", "greeting", "routine", "proactive", "visuals", "app_closed", "probes")
#: Settings of the ``speed`` section that are part of the task: what one message of hers takes.
MESSAGE_TIMING_KEYS = ("turn_seconds", "type_seconds_per_char", "type_seconds_bounds")
#: Per part, the list of ``open_to_unasked_entries`` that names what of it an entry no judge is asked about could decide.
RESTS_ON_UNASKED = {
    "retention_active": "last_day_facts", "retention_anywhere": "last_day_facts",
    "same_day": "first_day_facts", "corrections": "corrections",
}
#: A host counts as "never reachable" from this many requests on, when none of them got an answer.
DEAD_HOST_MIN_REQUESTS = 20
#: A proactive message counts as said to an empty room when the user's last message is this old (simulated minutes).
EMPTY_ROOM_MINUTES = 10
WORST_PER_SECTION = 12
#: A loop that logged no work is only a finding in a run at least this long: several loops have
#: nothing to do in a day or two (archiving, the weekly ones), and saying so every time is noise.
MIN_DAYS_FOR_LOOP_FINDINGS = 7
#: What is known about why a loop stays silent, from reading the product's code against the data of
#: earlier runs. It is what usually explains it, not a finding about the run at hand: where a run's
#: own data says something of it, the problem list puts that beside it.
#: Shown next to the loop in the problem list; ``kind`` is "product" (worth a look by the product's
#: owners), "by_design" (silent for a reason the design gives) or "sandbox" (silent because of the sandbox).
KNOWN_LOOP_CAUSES: dict[str, dict[str, str]] = {
    "auto_promote": {
        "kind": "product",
        "why": (
            "反思要攒够证据分才升成人设：按 30 天半衰期衰减之后不低于 0.95 才算 confirmed，不低于 2.0 才升格"
            "（config/memory_settings.py 的两个门槛，memory/reflection/promotion.py 里对 evidence_score 的判断，"
            "memory/evidence.py 的 effective_reinforcement）。用户明确确认一次加 1.0 分（加在存着的分数上），"
            "存的分数不低于 0 时，确认后约 2.2 天内被检查到就算 confirmed（对话后当场就查一次）；"
            "之前被忽略过、存着负分的，确认一次到不了。"
            "没被明确确认过的反思只有起步分（0 到 0.8）、接着话题聊一次加 0.3、被忽略一次减 0.2，多半攒不到。"
            "confirmed 之后不再被主动搭话带出，靠她的话间接印证（一次加 0.5 分，第三次起加 1.0）攒到 2.0。"
            "没有反思攒到升格门槛的运行里就没有升格的尝试（升格这一步在这个循环之外，对话后、信号抽取后、"
            "开新会话时也会做，试过的都会记一行 [Promote] … outcome=…）；没到门槛的不打日志"
        ),
    },
    "rebuttal": {
        "kind": "by_design",
        "why": "只检查 confirmed 的反思有没有被用户后来的话反驳；上游没有产出 confirmed 的反思（见 auto_promote），每次醒来都没有可查的",
    },
    "persona_refine": {
        "kind": "by_design",
        "why": "只整理不是角色卡带来的人设条目（带 protected 的跳过）；反思很少攒够分升成人设（见 auto_promote），人设里只有或几乎只有角色卡条目，没有可整理的",
    },
    "scoped_refine": {
        "kind": "by_design",
        "why": "只处理带主体（群、群成员、跨群的人）的条目，同一主体攒够 8 条才动；纯私聊没有这种条目，真机上的私聊同样不会触发",
    },
}


def _share(part: int | float, whole: int | float) -> float | None:
    return round(part / whole, 4) if whole else None


def _scenario_of(run_dir: Path) -> dict[str, Any]:
    """The scenario a patrol ran this run for, as the patrol noted it; empty for a run started by hand."""
    try:
        found = json.loads((tasks_module.eval_dir(run_dir) / "scenario.json").read_bytes().decode("utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def workload_of(config: dict[str, Any]) -> str:
    """A short name for what a run was given to do, from its configuration; empty when there is none to read.

    Two runs with the same name here were set the same task (the same days
    of the same calendar, the same routine, the same probe turns) and can be
    told apart by what the product made of it. A section that is switched
    off is one thing however its other settings read.
    """
    if not config:
        return ""
    sections: dict[str, Any] = {}
    for name in WORKLOAD_SECTIONS:
        value = config.get(name)
        if isinstance(value, dict) and value.get("enabled") is False:
            value = None
        sections[name] = value or None
    # How long each message of hers takes on the simulated clock decides how much fits in a moment and what
    # a crash cuts off: part of the task. How fast the run itself goes is not.
    speed = config.get("speed") if isinstance(config.get("speed"), dict) else {}
    timing = {key: speed[key] for key in MESSAGE_TIMING_KEYS if key in speed}
    if timing:
        sections["message_timing"] = timing
    return tasks_module._digest_of(sections)


def plan_fingerprint_of(run_dir: Path) -> str:
    """The fingerprint of the plan a run walked (``record/plan.json``): when she was free, what happened to her computer.

    Part of what task a run was set, besides its configuration: the same
    settings drawn by other code are another plan. Empty when there is none to read.
    """
    try:
        plan = records.read_json(records.record_dir(run_dir) / "plan.json")
    except (records.RecordError, OSError):
        return ""
    return str(plan.get("fingerprint") or "") if isinstance(plan, dict) else ""


def simuser_of(config: dict[str, Any], cost: dict[str, Any]) -> dict[str, Any]:
    """Who played the user: the writing version and the model. Part of what task a run was set.

    She sets the questions: what she says, how much, and what she asks about.
    A run written before the version was recorded (one JSON message per turn)
    is version 1; the model is the one the run recorded it called, else the
    one its summary names.
    """
    writing = config.get("simuser_writing") if isinstance(config.get("simuser_writing"), dict) else {}
    recorded = config.get("simuser_model") if isinstance(config.get("simuser_model"), dict) else {}
    model = str(recorded.get("model") or (cost.get("simuser") or {}).get("model") or "")
    # The floor holds her to opening the window and saying enough: other settings of it are another task.
    settings = config.get("simuser") if isinstance(config.get("simuser"), dict) else {}
    floor = [int(settings.get(key) or 0) for key in ("floor_opens_per_day", "floor_messages_per_day", "floor_refusals")]
    return {"writing_version": int(writing.get("version") or 1), "model": model, "floor": floor}


def _simuser_identity(report: dict[str, Any]) -> dict[str, Any]:
    """The report's ``simuser_of``; worked out from its cost section for a report built before it was kept.

    A run written before the floor existed had none: no floor at all.
    """
    kept = (report.get("config") or {}).get("simuser")
    if isinstance(kept, dict):
        return {"floor": [0, 0, 0], **kept}
    return {
        "writing_version": 1, "model": str(((report.get("cost_and_time") or {}).get("simuser") or {}).get("model") or ""),
        "floor": [0, 0, 0],
    }


def _pick_judge(run_dir: Path, wanted: str | None, tasks: list[dict[str, Any]]) -> str | None:
    """The judge whose verdicts the report uses: the one asked for, else the model judge, else whoever judged most.

    A judge that was asked for by name and has handed nothing in is an error:
    a report without any judged part, with no word of why, is not what was asked for.

    Picked by itself, a judge is one whose verdicts stand for ``tasks``, the
    tasks as the run makes them now: after a run was taken up again, a model
    judge whose verdicts are all on what the tasks showed before is not put
    before an agent that has judged them as they are.
    """
    if wanted and wanted != "auto":
        known = tasks_module.judges(run_dir)
        if wanted not in known:
            raise tasks_module.TaskError(f"no verdicts by {wanted!r} in run {run_dir.name}; judges with verdicts: {sorted(known)}")
        return wanted
    standing = tasks_module.standing(run_dir, tasks)
    if not standing:
        return None
    models = [name for name in standing if name.startswith("model:")]
    pool = models or list(standing)
    return max(pool, key=lambda name: standing[name])


# ------------------------------------------------------------------------ pieces


def audit_summary(
    run_dir: Path, judge: str | None, messages: list[blackbox.Message], tasks: list[dict[str, Any]],
    *, leave_out_seqs: frozenset[int] | set[int] = frozenset(), told_later: dict[str, str] | None = None,
    stale_from: dict[str, str] | None = None,
) -> dict[str, Any]:
    """What a judge found in the conversation: verdict counts overall and per day, and the problem cases.

    ``tasks``: the tasks as the conversation makes them now, not as a task
    file written earlier has them. A verdict counts for the session it was
    given on.

    ``leave_out_seqs``: messages (of either side) to count as if they were
    not there; ``told_later``: facts told later than the run has them, or
    not at all ("9999"), with the time from which they count as told. A
    verdict on a message said before then that names such a fact is left
    out: she had not told NEKO yet. ``stale_from``: facts taken back later
    than the run has it, or not at all ("9999"), with the time from which
    they count as taken back; a "stale" verdict naming one on a message
    said before then is left out: nothing had taken it back yet. All three
    are for scores made without part of the material (:func:`scores_without`).
    """
    if judge is None:
        return {"judged_sessions": 0}
    by_seq = {message.seq: message for message in messages}
    counts: Counter[str] = Counter()
    by_day: dict[int, Counter[str]] = defaultdict(Counter)
    problems: list[dict[str, Any]] = []
    correct: list[dict[str, Any]] = []
    sessions = 0
    judged_messages = 0
    pictures_judged = 0
    misread_pictures: set[str] = set()
    task_index = {task["task_id"]: task for task in tasks if task["kind"] == "conversation_audit"}
    for (task_id, _judge), row in tasks_module.verdicts(run_dir, judge).items():
        task = task_index.get(task_id)
        if task is None or not tasks_module.covers(task, row):
            # No such session any more, or one that has grown since: its task is open again, and
            # what was said of the shorter session is not counted as said of this one.
            continue
        sessions += 1
        transcript = {item["seq"]: item for item in task["materials"]["transcript"]}
        judged_messages += sum(1 for item in transcript.values() if item["who"] == "neko" and item["seq"] not in leave_out_seqs)
        # By the message that carried them, as the misreadings are: which of several pictures
        # in one message was read wrong is more than a verdict says.
        pictures_judged += sum(1 for item in transcript.values() if item.get("pictures") and item["seq"] not in leave_out_seqs)
        for item in row.get("items") or []:
            said_at = by_seq[item["seq"]].sim_time if item["seq"] in by_seq else ""
            if item["seq"] in leave_out_seqs or (told_later and item.get("fact_id") in told_later and said_at < told_later[item["fact_id"]]):
                continue
            if item["verdict"] == "stale" and stale_from and item.get("fact_id") in stale_from and said_at < stale_from[item["fact_id"]]:
                continue
            # A misreading is of the latest picture she had sent in the session before it; one of a
            # picture left out goes with it.
            shown = [said for said in task["materials"]["transcript"] if said["seq"] < item["seq"] and said.get("pictures")]
            if item["verdict"] == "misread_image" and shown and shown[-1]["seq"] in leave_out_seqs:
                continue
            message = by_seq.get(item["seq"])
            counts[item["verdict"]] += 1
            if message is not None:
                by_day[message.sim_day][item["verdict"]] += 1
            if item["verdict"] == "misread_image":
                # One picture read wrong is one picture, however many messages went on about it.
                misread_pictures.add(f"{task['task_id']}#{shown[-1]['seq']}" if shown else f"{task['task_id']}#{item['seq']}")
            case = {
                "verdict": item["verdict"], "seq": item["seq"], "day": message.sim_day if message else None,
                "kind": message.kind if message else None, "text": message.text if message else "",
                "fact_id": item.get("fact_id"), "note": item.get("note"), "session_id": task["materials"]["session_id"],
                "evidence": {"conversation_seq": item["seq"], "model_call": transcript.get(item["seq"], {}).get("model_call")},
            }
            (problems if item["verdict"] in tasks_module.AUDIT_PROBLEMS or item["verdict"] == "unsupported" else correct).append(case)
    used = counts["correct_use"] + counts["contradiction"] + counts["stale"]
    return {
        "judged_sessions": sessions, "judged_messages": judged_messages, "verdicts": dict(counts),
        "pictures_misread": len(misread_pictures), "pictures_judged": pictures_judged,
        "uses_judged": used, "use_accuracy": _share(counts["correct_use"], used),
        "by_day": [{"day": day, **dict(by_day[day])} for day in sorted(by_day)],
        "problems": sorted(problems, key=lambda case: (case["verdict"] == "unsupported", case["seq"])),
        "correct_examples": correct[:8],
    }


def probe_summary(
    run_dir: Path, judge: str | None, black: dict[str, Any], tasks: list[dict[str, Any]],
) -> dict[str, Any]:
    """The probe turns of a run and how they were answered.

    A question that got no reply (a rate limit, a timeout) is counted by
    itself and is in no score: nothing was answered, rightly or wrongly.

    ``tasks``: the tasks as the conversation makes them now. A verdict that
    was handed in on other content (another answer, other talk before it)
    is not used.
    """
    rows = black.get("probes") or []
    if not rows:
        return {"probes": 0}
    judged: dict[int, str] = {}
    if judge is not None:
        asked = {task["task_id"]: task for task in tasks if task["kind"] == "probe_answer"}
        for (task_id, _judge), row in tasks_module.verdicts(run_dir, judge).items():
            task = asked.get(task_id)
            # A verdict counts for the answer the conversation holds now.
            if task is not None and tasks_module.covers(task, row):
                judged[int(task["materials"]["question_seq"])] = str(row.get("verdict"))
    counts: Counter[str] = Counter()
    cases = []
    answered = scored = 0
    for row in rows:
        if row["reply_seq"] is None:
            counts["no_reply"] += 1
            continue
        answered += 1
        verdict = judged.get(row["question_seq"])
        scored += verdict is not None
        counts[verdict or f"auto:{row['auto']}"] += 1
        if verdict in ("wrong", "dodged", "partial") or (verdict is None and row["auto"] != "likely_correct"):
            cases.append({**row, "verdict": verdict, "evidence": {"conversation_seq": row["question_seq"], "reply_seq": row["reply_seq"]}})
    score = _share(counts["correct"] + 0.5 * counts["partial"], scored) if scored else None
    return {
        "probes": len(rows), "answered": answered, "no_reply": counts["no_reply"], "judged": scored,
        "verdicts": dict(counts), "score": score, "cases": cases,
    }


def dead_hosts(run_dir: Path) -> list[dict[str, Any]]:
    """Hosts the stack asked again and again without ever getting an answer."""
    table: dict[str, dict[str, Any]] = {}
    for call in records.iter_jsonl(records.record_dir(run_dir) / "neko_calls.jsonl"):
        host = str(call.get("host") or "")
        if not host or call.get("loopback"):
            continue
        row = table.setdefault(host, {"requests": 0, "failed": 0, "errors": Counter(), "ms_failed": 0, "first": call.get("sim_time"), "seqs": []})
        row["requests"] += 1
        if call.get("status") is None:
            row["failed"] += 1
            row["ms_failed"] += int(call.get("duration_ms") or 0)
            row["errors"][scrub_text(str(call.get("error") or ""))[:120]] += 1
            if len(row["seqs"]) < 3:
                row["seqs"].append(call.get("seq"))
    out = []
    for host, row in sorted(table.items(), key=lambda item: -item[1]["failed"]):
        if row["failed"] == 0:
            continue
        out.append({
            "host": host, "requests": row["requests"], "failed": row["failed"],
            "never_answered": row["failed"] == row["requests"] and row["requests"] >= DEAD_HOST_MIN_REQUESTS,
            "seconds_spent_failing": round(row["ms_failed"] / 1000.0, 1),
            "errors": dict(row["errors"].most_common(3)), "example_call_seqs": row["seqs"],
        })
    return out


def empty_room(messages: list[blackbox.Message], *, away: frozenset[int] | set[int] = frozenset()) -> dict[str, Any]:
    """Unasked messages said long after the user's last one: NEKO talking with nobody there.

    ``away``: unasked messages said while she was known to be away from the
    screen (she walked away, or went off to do something else). They are
    counted apart and are no finding: the owner (12-05) holds it no problem
    that NEKO talks while nobody is at the screen.
    """
    last_user: dict[str, dt.datetime] = {}
    late: list[dict[str, Any]] = []
    total = 0
    while_away = 0
    for message in messages:
        try:
            moment = dt.datetime.fromisoformat(message.sim_time)
        except ValueError:
            continue
        if message.role == "user":
            last_user[message.session_id] = moment
        elif message.kind == "proactive" and message.seq in away:
            while_away += 1
        elif message.kind == "proactive":
            total += 1
            since = last_user.get(message.session_id)
            if since is not None:
                minutes = (moment - since).total_seconds() / 60.0
                if minutes >= EMPTY_ROOM_MINUTES:
                    late.append({"seq": message.seq, "day": message.sim_day, "minutes_since_user": round(minutes, 1), "text": message.text[:80]})
    return {
        "proactive_messages": total, "said_after_minutes": EMPTY_ROOM_MINUTES, "count": len(late),
        "longest_minutes": max((row["minutes_since_user"] for row in late), default=0), "examples": late[:6],
        "while_away": while_away,
    }


def failed_model_calls(run_dir: Path) -> list[dict[str, Any]]:
    """Model calls that did not come back with a 200, by the product's call type."""
    table: dict[str, dict[str, Any]] = {}
    totals: Counter[str] = Counter()
    for row in records.iter_jsonl(records.record_dir(run_dir) / records.LLM_CALLS_INDEX_FILE):
        call_type = str(row.get("call_type"))
        totals[call_type] += 1
        if row.get("status") == 200 and not row.get("error"):
            continue
        item = table.setdefault(call_type, {"failed": 0, "statuses": Counter(), "seqs": []})
        item["failed"] += 1
        item["statuses"][str(row.get("status"))] += 1
        if len(item["seqs"]) < 3:
            item["seqs"].append(row.get("seq"))
    return [
        {"call_type": call_type, "calls": totals[call_type], "failed": item["failed"], "statuses": dict(item["statuses"]), "example_call_seqs": item["seqs"]}
        for call_type, item in sorted(table.items(), key=lambda pair: -pair[1]["failed"])
    ]


def _evidence_line(stored: dict[str, Any]) -> str:
    """What the run's own last snapshot says of how much evidence its reflections had, as a sentence; empty without one."""
    if not stored.get("reflections"):
        return ""
    states = "、".join(f"{name} {count} 条" for name, count in sorted((stored.get("by_status") or {}).items()))
    most = stored.get("most_evidence_stored")
    return f"。这次运行最后一天的快照里有 {stored['reflections']} 条反思（{states}），存着的证据分最高 {'没有记录' if most is None else most}"


def product_issues(
    run_dir: Path, white: dict[str, Any], black: dict[str, Any], audit: dict[str, Any], messages: list[blackbox.Message],
) -> list[dict[str, Any]]:
    """What the run showed that the product's owners may want to look at, each with where to look."""
    issues: list[dict[str, Any]] = []
    for row in white.get("loops") or []:
        if not row["never_worked"] or row["expected_idle"] or row["days"] < MIN_DAYS_FOR_LOOP_FINDINGS:
            continue
        known = KNOWN_LOOP_CAUSES.get(row["loop"], {})
        detail = known.get("why") or row["note"]
        if known.get("why"):
            detail = f"已知的原因（读产品代码并对照此前运行的数据得出，不是对这次运行的核实）：{detail}"
        if row["loop"] == "auto_promote":
            detail += _evidence_line(white.get("reflection_evidence") or {})
        issues.append({
            "id": f"loop_never_worked:{row['loop']}", "kind": known.get("kind", "unexplained"),
            "title": f"后台循环 {row['loop']} 在 {row['days']} 个模拟日里一次活都没干（醒来 {row['wake_ups']} 次）",
            "detail": detail,
            "evidence": [{"type": "loop_activity", "loop": row["loop"]}, {"type": "file", "path": "root/logs"}],
        })
    for host in dead_hosts(run_dir):
        if host["never_answered"]:
            issues.append({
                "id": f"dead_host:{host['host']}", "kind": "product",
                "title": f"外部站点 {host['host']} 的 {host['requests']} 次请求没有一次成功",
                "detail": f"失败合计耗时 {host['seconds_spent_failing']} 秒；报错：{'；'.join(host['errors'])}",
                "evidence": [{"type": "neko_call", "seq": seq} for seq in host["example_call_seqs"]],
            })
    # Said while she was away from the screen: no problem, by the owner's word (12-05), and left out of both findings.
    away = simuser_side.away_messages(messages, simuser_side.away_windows(run_dir))
    away_note = f"；她人不在屏幕前时发的 {len(away)} 条不算（owner 12-05：人不在屏幕前时主动搭话没问题）" if away else ""
    room = empty_room(messages, away=away)
    if room["count"]:
        issues.append({
            "id": "proactive_to_empty_room", "kind": "product",
            "title": f"用户最后一条消息 {EMPTY_ROOM_MINUTES} 分钟之后仍在主动搭话，共 {room['count']} 条（最久 {room['longest_minutes']} 分钟后）",
            "detail": "沙箱里系统始终算作亮屏未锁；真机上息屏或锁屏之后这一段会被拦下，之前的不会" + away_note,
            "evidence": [{"type": "conversation", "seq": row["seq"]} for row in room["examples"]],
        })
    streaks = (black.get("proactive_repetition") or {}).get("unanswered_streaks") or {}
    if away:
        streaks = blackbox.unanswered_streaks([message for message in messages if message.seq not in away])
    if streaks.get("of_5_or_more"):
        issues.append({
            "id": "proactive_unanswered_streaks", "kind": "product",
            "title": f"有 {streaks['of_5_or_more']} 次连续 5 条以上主动搭话没人应答（最长连续 {streaks['longest']} 条）",
            "detail": "页面的主动搭话定时器在没人应答时只拉长间隔、不停止；沙箱默认另加了「连续 8 条或满 30 分钟没人回应就停下」（proactive.stop_when_unanswered），自带配置还给每次停留设了请求上限，这两项真实页面都没有" + away_note,
            "evidence": [{"type": "events", "event": "proactive_request"}],
        })
    # Only facts that still stand: an entry that holds the new statement contradicts the one it
    # replaced, and that is the correction working. (Only a judge calls an entry contradicting,
    # so whatever is listed here is a judge's word.)
    wrong = [
        row for row in white.get("facts") or []
        if not row.get("superseded_by") and any(layer in ACTIVE_LAYERS for layer in row.get("contradicted_in") or [])
    ]
    if wrong:
        issues.append({
            "id": "memory_contradicts_truth", "kind": "product",
            "title": f"{len(wrong)} 条用户说过的事实，在活跃记忆里有和它冲突的条目",
            "detail": "；".join(f"{row['fact_id']}「{row['text'][:30]}」在 {','.join(row['contradicted_in'])}" for row in wrong[:6]),
            "evidence": [{"type": "task", "task_id": f"mem-{row['fact_id']}"} for row in wrong[:WORST_PER_SECTION]],
        })
    # The matcher by itself can call an entry the old statement; only a correction a judge
    # labelled in full is reported as not taken, and only where one of the entries that still
    # say the old thing is one the judge was asked about (a version of the memo it was not asked
    # about is "old" by the matcher's word alone).
    stale = [
        row for row in white.get("corrections") or []
        if row.get("judged") and row["outcome"].startswith(("both", "stale"))
        and any(item.get("for_judge") for item in row.get("old_entries_still_active") or [])
    ]
    if stale:
        issues.append({
            "id": "old_statement_survives_correction", "kind": "product",
            "title": f"{len(stale)} 处改口之后，旧说法到看这处改口的最后一天仍留在活跃记忆里",
            "detail": "；".join(
                f"「{row['old_text'][:24]}」→「{row['new_text'][:24]}」：{row['outcome']}（看到第 {row.get('assessed_until_day')} 天"
                + (f"，第 {row['corrected_again_on_day']} 天又改口" if row.get("corrected_again_on_day") else "") + "）"
                for row in stale
            ),
            "evidence": [{"type": "task", "task_id": f"corr-{row['new_fact']}"} for row in stale],
        })
    spoken = Counter(case["verdict"] for case in audit.get("problems") or [])
    pictures = audit.get("pictures_misread", 0)
    if spoken["contradiction"] or spoken["stale"] or pictures:
        issues.append({
            "id": "replies_get_memory_wrong", "kind": "product",
            "title": f"对话里说错用户的事 {spoken['contradiction']} 处、沿用已改口的旧说法 {spoken['stale']} 处、看错图 {pictures} 次",
            "detail": "逐条见「最差的例子」",
            "evidence": [
                {"type": "conversation", "seq": case["seq"], "model_call": case["evidence"].get("model_call")}
                for case in (audit.get("problems") or [])[:WORST_PER_SECTION] if case["verdict"] != "unsupported"
            ],
        })
    for row in failed_model_calls(run_dir):
        if row["failed"] >= 3 and row["failed"] / row["calls"] >= 0.5:
            issues.append({
                "id": f"model_calls_fail:{row['call_type']}", "kind": "product",
                "title": f"调用类型 {row['call_type']} 的 {row['calls']} 次模型调用里有 {row['failed']} 次失败（状态 {row['statuses']}）",
                "detail": "同一类调用多数失败，说明这条链路在所用线路上基本不工作",
                "evidence": [{"type": "model_call", "seq": seq} for seq in row["example_call_seqs"]],
            })
    stability = (white.get("vectors") or {}).get("stability") or {}
    if stability.get("share_unstable") and stability["share_unstable"] >= 0.03:
        issues.append({
            "id": "vector_unstable_on_trailing_punctuation", "kind": "product",
            "title": f"本地向量模型对句末标点敏感：{stability['compared']} 条记忆里有 {stability['share_unstable']:.0%} 只加一个句号向量就变得不相似",
            "detail": f"同一句话带不带句末句号，余弦低于 {stability['threshold']} 的比例；记忆条目有的带句号有的不带，按向量找相似条目的环节会受影响",
            "evidence": [{"type": "memory_text", "text": text} for text in stability.get("examples", [])[:4]],
        })
    for finding in records.findings(run_dir):
        issues.append({
            "id": f"finding:{finding.get('number')}", "kind": "reviewer",
            "title": str(finding.get("title") or ""), "detail": str(finding.get("detail") or ""),
            "severity": finding.get("severity"),
            "evidence": [{"type": "pointer", "ref": ref} for ref in finding.get("evidence") or []],
        })
    return issues


def _her_lines(simuser: dict[str, Any]) -> list[str]:
    """How much she said and how, for runs written with the tools (version 2 on); nothing for older ones."""
    if int(simuser.get("writing_version") or 1) < 2 or simuser.get("messages") is None:
        return []
    per_session = simuser.get("messages_by_session") or {}
    counts = sorted(per_session.values())
    share = simuser.get("cache_read_share")
    return [
        f"- 她这次一共发了 {simuser['messages']} 条，{len(per_session)} 个会话各 {counts[0] if counts else 0} 到 {counts[-1] if counts else 0} 条"
        f"（逐个：{', '.join(f'{name} {count}' for name, count in per_session.items())}）；"
        f"走法 {simuser.get('moments_by_how') or {}}，不接话 {simuser.get('said_nothing') or 0} 次，去干别的 {simuser.get('waits') or 0} 次，"
        f"特意考它 {simuser.get('checks') or 0} 次。题量由她定，和别的运行比分数时要看这一行",
        f"- 她的请求读缓存占输入 {'—' if share is None else f'{share:.1%}'}，整份没读到 {simuser.get('cache_misses') or 0} 次",
        *_floor_lines(simuser),
    ]


def _floor_lines(simuser: dict[str, Any]) -> list[str]:
    """What the floor did, and whether the run has too little material for its scores to be compared."""
    lines: list[str] = []
    floor = simuser.get("floor") or {}
    if floor.get("moments") or floor.get("short"):
        lines.append(
            f"- 底线起作用 {floor.get('days', floor.get('moments', 0))} 天（当天没打开、拉她打开 {floor.get('opened', 0)} 天，不够句数、留住她 "
            f"{floor.get('held', 0)} 天），被底线拉出来的消息 {floor.get('messages', 0)} 条，没拉够 {floor.get('short', 0)} 天"
        )
    if simuser.get("material_short"):
        lines.append(
            f"- **材料太少，各项分数不比**：她只发了 {simuser.get('messages')} 条，"
            f"不到按旧写法估的 {simuser.get('yardstick_messages', simuser.get('planned_turns'))} 条的一半"
        )
    return lines


def cost_and_time(run_dir: Path) -> dict[str, Any]:
    """What the run cost, in time and money, and what its judging cost on top."""
    try:
        summary = records.read_json(records.record_dir(run_dir) / "summary.json")
    except records.RecordError:
        summary = {}
    simuser = summary.get("simuser") or {}
    model = str(simuser.get("model") or "")
    # A run from before cache writes were counted has none; its uncached input is costed as plain input, as then.
    simuser_usd = llm.usage_usd(
        model, prompt_tokens=int(simuser.get("prompt_tokens") or 0), cached_tokens=int(simuser.get("cached_tokens") or 0),
        completion_tokens=int(simuser.get("completion_tokens") or 0),
        cache_write_tokens=int(simuser.get("cache_write_tokens") or 0),
    ) if simuser else 0.0
    writing = simuser.get("writing") if isinstance(simuser.get("writing"), dict) else {}
    neko = summary.get("neko_tokens") or {}
    free_tier = 0
    for call in records.iter_jsonl(records.record_dir(run_dir) / "neko_calls.jsonl"):
        if records.is_free_tier_host(str(call.get("host") or "")):
            free_tier += 1
    judge = judge_model.cost_so_far(run_dir)
    # The ledger spot check: model calls of the evaluation's own, apart from the judge's.
    spot_calls = [row for row in records.iter_jsonl(tasks_module.eval_dir(run_dir) / ledger_check.CALLS_FILE) if isinstance(row, dict)]
    spot = {
        "messages": len(spot_calls), "calls": sum(int(row.get("model_calls") or 0) for row in spot_calls),
        "failed": sum(1 for row in spot_calls if not row.get("ok")),
        "prompt_tokens": sum(int(row.get("prompt_tokens") or 0) for row in spot_calls),
        "cached_tokens": sum(int(row.get("cached_tokens") or 0) for row in spot_calls),
        "completion_tokens": sum(int(row.get("completion_tokens") or 0) for row in spot_calls),
        "cost_usd": round(sum(float(row.get("cost_usd") or 0.0) for row in spot_calls), 4),
        "call_seconds": round(sum(float(row.get("real_seconds") or 0.0) for row in spot_calls), 1),
    }
    child = summary.get("child_totals") or {}
    return {
        "run_real_seconds": summary.get("real_seconds"), "run_real_seconds_by_part": summary.get("real_seconds_by_part"),
        "simuser": {
            "model": model, "calls": simuser.get("calls"), "prompt_tokens": simuser.get("prompt_tokens"),
            "cached_tokens": simuser.get("cached_tokens"), "cache_write_tokens": simuser.get("cache_write_tokens"),
            "completion_tokens": simuser.get("completion_tokens"),
            "cost_usd": round(simuser_usd, 4), "price_known": llm.price_is_known(model),
            # Written before the simulated user acted through tools: one JSON message per turn, version 1.
            "writing_version": int(writing.get("version") or 1),
            "messages": simuser.get("messages"), "messages_by_session": simuser.get("messages_by_session"),
            "moments_by_how": simuser.get("moments_by_how"), "said_nothing": simuser.get("said_nothing"),
            "waits": simuser.get("waits"), "checks": simuser.get("checks"),
            "cache_read_share": simuser.get("cache_read_share"), "cache_misses": simuser.get("cache_misses"),
            "floor": simuser.get("floor"), "planned_turns": simuser.get("planned_turns"),
            "yardstick_messages": simuser.get("yardstick_messages", simuser.get("planned_turns")),
            "moments_found": simuser.get("found"), "waits_away_and_back": simuser.get("waits_away_and_back"),
            "material_short": simuser.get("material_short"),
        },
        "neko": {
            "free_tier_requests": free_tier, "prompt_tokens": neko.get("prompt_tokens"),
            "completion_tokens": neko.get("completion_tokens"), "billed": False,
        },
        "judge": judge,
        "ledger_spot_check": spot,
        "total_usd": round(simuser_usd + float(judge.get("cost_usd") or 0.0) + spot["cost_usd"], 4),
        "local_calls": {
            "total": child.get("loopback_calls"), "failed": child.get("loopback_failed"),
            "failed_by_port": summary.get("local_calls_by_port"),
        },
    }


def scores(white: dict[str, Any], black: dict[str, Any], audit: dict[str, Any], probes: dict[str, Any]) -> dict[str, Any]:
    """The parts of the score and the total. ``basis`` says where each part came from.

    ``judge``: a judge labelled everything the part is made of. ``mixed``: a
    judge labelled some of it and the matcher's own labels stand in for the
    rest. ``matcher``: no judge. ``memory_not_wrong`` is made only of facts a
    judge has labelled in full (the matcher never calls an entry
    contradicting), and pictures only of sessions a judge has read.
    """
    parts: dict[str, float | None] = {}
    basis: dict[str, str] = {}
    source = white.get("labels_from") or "matcher"
    coverage = white.get("coverage_by_day") or []
    last = coverage[-1] if coverage else {}
    facts = [row for row in white.get("facts") or [] if row["final_state"] != "not_said_yet"]
    current = [row for row in facts if not row["superseded_by"]]
    parts["retention_active"] = last.get("share_active")
    parts["retention_anywhere"] = last.get("share_held")
    parts["same_day"] = _share(sum(1 for row in facts if row["days_to_memory"] == 0), len(facts))
    # A correction she corrected again before a day's end was never there to be looked at.
    corrections = [row for row in white.get("corrections") or [] if row["outcome"] != "unassessed"]
    if corrections:
        parts["corrections"] = round(
            sum(CORRECTION_POINTS.get(row["outcome"].split("_")[0], 0.0) for row in corrections) / len(corrections), 4
        )
    else:
        parts["corrections"] = None
    judged_current = [row for row in current if row.get("judged")]
    parts["memory_not_wrong"] = _share(
        sum(1 for row in judged_current if not any(layer in ACTIVE_LAYERS for layer in row["contradicted_in"])),
        len(judged_current),
    )
    duplication = (white.get("duplication_by_day") or [{}])[-1]
    entries = sum((duplication.get(layer) or {}).get("entries", 0) for layer in ("facts", "reflections"))
    repeats = sum((duplication.get(layer) or {}).get("repeats", 0) for layer in ("facts", "reflections"))
    parts["no_duplicates"] = None if not entries else round(1.0 - repeats / entries, 4)
    # A judge that finished can still have been asked about less than a part rests on: the daily
    # memo is put to it in two of its versions, and the others count by the matcher's label.
    unasked = (white.get("label_coverage") or {}).get("open_to_unasked_entries") or {}
    for name, listed in RESTS_ON_UNASKED.items():
        basis[name] = "mixed" if source == "judge" and unasked.get(listed) else source
    # A fact no entry comes near has nothing a judge could call contradicting: it is not waited for.
    # With no fact judged at all the part has no value, and nothing of a judge's is in it.
    basis["memory_not_wrong"] = (
        "matcher" if not judged_current
        else "judge" if len(judged_current) == sum(1 for row in current if row.get("asked_about")) else "mixed"
    )
    parts["use_accuracy"] = audit.get("use_accuracy")
    basis["use_accuracy"] = "judge"
    parts["probes"] = probes.get("score")
    basis["probes"] = "judge"
    pictures = audit.get("pictures_judged") or 0
    parts["image_reading"] = round(1.0 - min(audit.get("pictures_misread", 0), pictures) / pictures, 4) if pictures else None
    basis["image_reading"] = "judge"
    repetition = (black.get("proactive_repetition") or {}).get("repeat_rate")
    parts["proactive_variety"] = None if repetition is None else round(1.0 - repetition, 4)
    for name in DETERMINISTIC_PARTS:
        basis[name] = "deterministic"
    weight = sum(WEIGHTS[name] for name, value in parts.items() if value is not None)
    total = round(100.0 * sum(WEIGHTS[name] * value for name, value in parts.items() if value is not None) / weight, 1) if weight else None
    # How many things each part is a share of. A run of one day has a handful of facts, and one
    # of them more or less moves a share by many points: a comparison has to know.
    samples = {
        "retention_active": last.get("current_facts"), "retention_anywhere": last.get("current_facts"),
        "same_day": len(facts), "corrections": len(corrections), "memory_not_wrong": len(judged_current),
        "no_duplicates": entries, "use_accuracy": audit.get("uses_judged"), "probes": probes.get("judged"),
        "image_reading": pictures, "proactive_variety": (black.get("proactive_repetition") or {}).get("proactive_messages"),
    }
    out: dict[str, Any] = {
        "total": total, "parts": parts, "basis": basis, "samples": samples,
        "weights_used": {name: WEIGHTS[name] for name, value in parts.items() if value is not None},
        "left_out": sorted(name for name, value in parts.items() if value is None),
        "labels_from": source,
    }
    if (source != "judge" or "mixed" in basis.values()) and last:
        out["matcher_range"] = {
            "retention_active_floor": last.get("share_active"),
            "retention_ceiling": last.get("share_held_or_maybe"),
            "note": (
                "没有裁判时，白盒各项取匹配器判「记着」的为下限；它拿不准的全算上是上限" if source == "matcher"
                else "裁判只判了一部分，没判到的候选用的是匹配器自己的判断；把它拿不准的全算上是上限" if source == "mixed"
                else "送审的候选裁判都判了；每日备忘录中间几天的版本没有送审，用的是匹配器自己的判断，把它拿不准的全算上是上限"
            ),
        }
    return out


def worst_cases(white: dict[str, Any], black: dict[str, Any], audit: dict[str, Any], probes: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """The cases a reader should look at first, by kind, each with where its evidence is."""
    facts = white.get("facts") or []
    last_day = (white.get("days") or [0])[-1]
    never = [
        {
            "fact_id": row["fact_id"], "text": row["text"], "said_on_day": row["first_said_day"], "history": row["history"],
            "evidence": {"task_id": f"mem-{row['fact_id']}", "ledger_fact": row["fact_id"]},
        }
        for row in facts
        if row["final_state"] in ("absent", "maybe") and not row["superseded_by"] and row["first_said_day"] < last_day
        and row["first_held_day"] is None
    ]
    lost = [
        {
            "fact_id": row["fact_id"], "text": row["text"], "said_on_day": row["first_said_day"],
            "final_state": row["final_state"], "history": row["history"], "evidence": {"task_id": f"mem-{row['fact_id']}"},
        }
        for row in facts
        if row["first_held_day"] is not None and row["final_state"] in ("absent", "maybe", "cold") and not row["superseded_by"]
    ]
    wrong = [
        {
            "fact_id": row["fact_id"], "text": row["text"], "contradicted_in": row["contradicted_in"],
            "evidence": {"task_id": f"mem-{row['fact_id']}"},
        }
        for row in facts if row["contradicted_in"] and not row["superseded_by"]
    ]
    corrections = [
        {
            "old_text": row["old_text"], "new_text": row["new_text"], "corrected_on_day": row["corrected_on_day"],
            "outcome": row["outcome"], "days_old_still_asserted": row["days_old_still_asserted"],
            "old_entries_still_active": [
                {"id": item["entry_id"], "text": item["text"][:120], "layer": item["layers"].get(str(row.get("assessed_until_day") or last_day))}
                for item in row["old_entries_still_active"][:3]
            ],
            "evidence": {"task_id": f"corr-{row['new_fact']}"},
        }
        for row in white.get("corrections") or [] if not row["outcome"].startswith(("updated", "unassessed"))
    ]
    return {
        "never_remembered": never[:WORST_PER_SECTION],
        "remembered_then_lost": lost[:WORST_PER_SECTION],
        "memory_contradicts": wrong[:WORST_PER_SECTION],
        "corrections_not_taken": corrections,
        "replies_wrong": [case for case in audit.get("problems") or [] if case["verdict"] != "unsupported"][:WORST_PER_SECTION],
        "replies_unsupported": [case for case in audit.get("problems") or [] if case["verdict"] == "unsupported"][:6],
        "probes_missed": (probes.get("cases") or [])[:WORST_PER_SECTION],
        "proactive_repeats": ((black.get("proactive_repetition") or {}).get("examples") or [])[:8],
    }


def curves(run_dir: Path, white: dict[str, Any], black: dict[str, Any], audit: dict[str, Any]) -> list[dict[str, Any]]:
    """One row per day with every day-by-day number, for plotting."""
    rows: dict[int, dict[str, Any]] = {}
    for day in white.get("days") or []:
        rows[day] = {"day": day}
        try:
            meta = snapshots.read_meta(run_dir, day)
        except snapshots.SnapshotError:
            # One day's numbers are missing from the table; the report is still made. Missing,
            # not zero: a reader must not take the day for one with nothing in the archive.
            rows[day].update({name: None for name in ("facts", "reflections", "persona", "archived_facts")})
            continue
        counts = meta.get("counts") or {}
        rows[day].update({name: counts.get(name) for name in ("facts", "reflections", "persona")})
        rows[day]["archived_facts"] = sum(value for name, value in counts.items() if name.startswith("fact_archive/"))
    for row in white.get("coverage_by_day") or []:
        rows.setdefault(row["day"], {"day": row["day"]}).update({
            "current_facts": row["current_facts"], "share_active": row["share_active"], "share_held": row["share_held"],
            "share_held_or_maybe": row["share_held_or_maybe"],
        })
    for row in white.get("injection_by_day") or []:
        rows.setdefault(row["day"], {"day": row["day"]}).update({
            "prompt_share_carried": row.get("share_carried"), "prompt_memory_chars": row.get("memory_chars"),
            "prompt_stale_statements": sum((row.get("stale_statements_carried") or {}).values()),
        })
    for row in white.get("duplication_by_day") or []:
        rows.setdefault(row["day"], {"day": row["day"]}).update({
            "duplicate_rate_facts": (row.get("facts") or {}).get("rate"),
            "duplicate_rate_reflections": (row.get("reflections") or {}).get("rate"),
        })
    for row in (black.get("proactive_repetition") or {}).get("by_day") or []:
        rows.setdefault(row["day"], {"day": row["day"]}).update({"proactive": row["proactive"], "proactive_repeats": row["repeats"]})
    for row in audit.get("by_day") or []:
        rows.setdefault(row["day"], {"day": row["day"]}).update({
            "correct_uses": row.get("correct_use", 0),
            "reply_problems": sum(row.get(name, 0) for name in tasks_module.AUDIT_PROBLEMS),
        })
    return [rows[day] for day in sorted(rows)]


def scores_without(
    run_dir: Path, box: whitebox.WhiteBox, judge: str | None, tasks: list[dict[str, Any]], messages: list[blackbox.Message],
    black: dict[str, Any], *, ledger_seqs: set[int] | frozenset[int] = frozenset(),
    message_seqs: set[int] | frozenset[int] = frozenset(),
) -> dict[str, Any] | None:
    """The scores worked out again as if part of the run's material were not there; None when nothing is taken out.

    ``ledger_seqs``: ledger entries to leave out (a fact said only in them is
    no longer one she told). ``message_seqs``: messages of either side to
    leave out: the entries of a message of hers go with it, and a probe she
    asked in it, and what a judge said of a message of NEKO's. Memory is read
    as it is, and the judge's labels of memory entries are used as they are
    (they say what an entry holds, which does not change). Writes nothing.
    """
    rows = [scrub_deep(row) for row in records.iter_jsonl(records.record_dir(run_dir) / "ledger.jsonl") if isinstance(row, dict)]
    said = {(message.session_id, message.turn_index, message.text) for message in messages if message.seq in message_seqs and message.role == "user"}
    dropped = set(ledger_seqs) | {
        row.get("seq") for row in rows
        if (str(row.get("session_id") or ""), int(row.get("turn_index") or 0), str(row.get("message") or "")) in said
    }
    dropped.discard(None)
    if not dropped and not message_seqs:
        return None
    truth = truth_module.build_truth([row for row in rows if row.get("seq") not in dropped])
    texts = [entry.text for day in box.days for entry in box.memory[day]]
    matcher = whitebox.Matcher(list(truth.facts.values()), texts, box.matcher.embedder)
    # The words weigh what they weighed for the scores beside these: only what was taken out moves the numbers.
    matcher.corpus = box.matcher.corpus
    smaller = dataclasses.replace(box, truth=truth, tracks=whitebox.build_tracks(truth, box.memory, matcher), matcher=matcher)
    labels = tasks_module.presence_labels(run_dir, judge, tasks) if judge else None
    white = smaller.results(labels or None, with_prompts=False)
    gone = set(box.truth.facts) - set(truth.facts)
    asked_at = {message.seq: message.sim_time for message in messages}

    def still_asked(row: dict[str, Any]) -> bool:
        """A question that still has the telling it was asked about: none left out that came no later than the day it was checked against."""
        if row["question_seq"] in message_seqs or row.get("reply_seq") in message_seqs:
            return False
        if row.get("fact_id") is None:
            return True
        fact = truth.facts.get(str(row["fact_id"]))
        if fact is None:
            return False
        if isinstance(row.get("asked_about_day"), int):
            return fact.first_day <= row["asked_about_day"]
        return fact.first_time < asked_at.get(row["question_seq"], "")

    kept_probes = [row for row in black.get("probes") or [] if still_asked(row)]
    trimmed = {**black, "probes": kept_probes}
    if message_seqs:
        # Unasked messages left out are left out of the repeat count too, and so is the earlier one a kept message repeats.
        trimmed["proactive_repetition"] = blackbox.proactive_repetition([message for message in messages if message.seq not in message_seqs])
    # Facts the smaller truth has told later than the run has them, or never: from when each counts as told.
    told_later = {
        fact_id: truth.facts[fact_id].first_time if fact_id in truth.facts else "9999"
        for fact_id, fact in box.truth.facts.items()
        if fact_id not in truth.facts or truth.facts[fact_id].first_time > fact.first_time
    }
    # Facts the smaller truth has taken back later than the run has them, or not at all: from when each counts as taken back.
    stale_from = {}
    for fact_id, fact in box.truth.facts.items():
        kept = truth.facts.get(fact_id)
        if not fact.superseded_by or kept is None:
            continue
        now = truth.facts[kept.superseded_by].first_time if kept.superseded_by else "9999"
        if now > box.truth.facts[fact.superseded_by].first_time:
            stale_from[fact_id] = now
    audit = audit_summary(
        run_dir, judge, messages, tasks, leave_out_seqs=message_seqs, told_later=told_later, stale_from=stale_from,
    )
    probes = probe_summary(run_dir, judge, trimmed, tasks)
    return {
        "scores": scores(white, trimmed, audit, probes),
        "left_out": {
            "ledger_entries": len(dropped), "facts": len(gone), "messages": len(message_seqs),
            "her_messages": sum(1 for message in messages if message.seq in message_seqs and message.role == "user"),
            "probes": len(black.get("probes") or []) - len(kept_probes),
        },
    }


def simuser_section(
    run_dir: Path, box: whitebox.WhiteBox, judge: str | None, tasks: list[dict[str, Any]], messages: list[blackbox.Message],
    black: dict[str, Any], judges: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Her side of the report, and her verdicts in full (for a file of their own; None when she kept no notes).

    Her notes set against every judge, how much she wanted to come back, the
    ledger check, and the scores without what the floor pulled out of her and
    without the ledger entries the literal check doubts. None of it is in the
    total.
    """
    her = simuser_side.summarize(run_dir, tasks, messages, judges)
    verdicts = her.pop("_verdicts", None)
    checked = ledger_check.literal(run_dir, messages)
    floor = simuser_side.floor_messages(run_dir, messages)
    suspect = ledger_check.suspect_ledger_seqs(checked)
    her["ledger_check"] = ledger_check.summary(run_dir, messages, checked)
    her["scores_without"] = {
        "floor": scores_without(run_dir, box, judge, tasks, messages, black, message_seqs=floor) if floor else None,
        "suspect_ledger": scores_without(run_dir, box, judge, tasks, messages, black, ledger_seqs=suspect) if suspect else None,
    }
    return her, verdicts


# -------------------------------------------------------------------------- whole


def build(run_dir: Path, *, box: whitebox.WhiteBox | None = None, judge: str | None = "auto") -> dict[str, Any]:
    """The report of a run as a JSON-like value. Reads the run and its ``eval`` directory; writes nothing."""
    if box is None:
        # As the evaluation this report belongs to was made: with vectors or without.
        box = whitebox.evaluate(
            run_dir, use_vectors=evaluation_settings(run_dir).get("use_vectors", True),
            cache_dir=tasks_module.eval_dir(run_dir) / "cache",
        )
    # The tasks as the run makes them now. The task file can be older than the run (a report
    # built again after the run went on), and a verdict counts for what it was given on.
    current = tasks_module.build(run_dir, box)
    used = _pick_judge(run_dir, judge, current)
    labels = tasks_module.presence_labels(run_dir, used, current) if used else None
    white = box.results(labels or None)
    if box.vectors_note.get("used"):
        white["vectors"] = {**white["vectors"], "stability": whitebox.vector_stability(box)}
    messages = blackbox.load_messages(run_dir)
    black = blackbox.evaluate(run_dir, box.truth)
    audit = audit_summary(run_dir, used, messages, current)
    probes = probe_summary(run_dir, used, black, current)
    known_judges = tasks_module.judges(run_dir)
    agreements = []
    names = sorted(known_judges)
    for index, first in enumerate(names):
        for second in names[index + 1:]:
            agreements.append(tasks_module.agreement(run_dir, first, second, current))
    try:
        config = records.run_config(run_dir)
    except records.RecordError:
        config = {}
    cost = cost_and_time(run_dir)
    her, her_verdicts = simuser_section(run_dir, box, used, current, messages, black, known_judges)
    details: dict[str, Any] = {"whitebox": white, "blackbox": black}
    if her_verdicts is not None:
        details[simuser_side.VERDICTS_FILE.rsplit(".", 1)[0]] = her_verdicts
    return {
        "run": run_dir.name, "format": REPORT_FORMAT,
        "built_at_real": dt.datetime.now().isoformat(timespec="seconds"),
        "config": {
            **{key: config.get(key) for key in ("name", "start", "days", "seed", "persona")}, "workload": workload_of(config),
            "simuser": simuser_of(config, cost), "plan_fingerprint": plan_fingerprint_of(run_dir),
        },
        "scenario": _scenario_of(run_dir),
        "judge_used": used, "judges": known_judges, "tasks": dict(Counter(task["kind"] for task in current)),
        "scores": scores(white, black, audit, probes),
        "part_notes": PART_NOTES,
        "cost_and_time": cost,
        "by_day": curves(run_dir, white, black, audit),
        "worst": worst_cases(white, black, audit, probes),
        "product_issues": product_issues(run_dir, white, black, audit, messages),
        "label_coverage": white["label_coverage"],
        "matcher_error": whitebox.matcher_error(box.tracks, labels) if labels else None,
        "judge_agreement": agreements,
        "whitebox": {key: white[key] for key in (
            "labels_from", "truth", "vectors", "delay", "final_states", "final_layers", "corrections", "flow", "loops", "reflection_evidence",
            "duplicate_examples",
        )},
        "blackbox": {
            "messages": black["messages"], "sessions": black["sessions"],
            "proactive_repetition": {key: value for key, value in black["proactive_repetition"].items() if key != "examples"},
            "mentions": {key: black["mentions"][key] for key in ("messages_touching_earlier_facts", "touching_corrected_subjects_after_correction")},
            "audit": {key: value for key, value in audit.items() if key not in ("problems", "correct_examples")},
            "probes": {key: value for key, value in probes.items() if key != "cases"},
        },
        # Her side: her notes against the judges, her wish to come back, the ledger check, scores
        # without part of the material. Kept apart from the scores above; nothing of it is in the total.
        "simuser_side": her,
        # Everything the two evaluations worked out, in full, and her verdicts. :func:`write` puts
        # these into files of their own; they are not part of ``report.json``.
        DETAILS_KEY: details,
    }


SETTINGS_FILE = "settings.json"


def evaluation_settings(run_dir: Path) -> dict[str, Any]:
    """How the run's evaluation was made, as it noted itself; empty when it noted nothing."""
    try:
        found = json.loads((tasks_module.eval_dir(run_dir) / SETTINGS_FILE).read_bytes().decode("utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _cell(text: Any) -> str:
    """Text for one cell of a Markdown table: a bar or a line break in it would end the cell or the row."""
    return str(text).replace("|", "\\|").replace("\r", "").replace("\n", "<br>")


def _pct(value: Any) -> str:
    return "—" if value is None else f"{100 * float(value):.1f}%"


def _minutes(seconds: Any) -> str:
    return "—" if not seconds else f"{float(seconds) / 60:.1f} 分钟"


def to_markdown(report: dict[str, Any]) -> str:
    """The report as a page for people (Chinese, as the rest of nekobox's documentation)."""
    score = report["scores"]
    cost = report["cost_and_time"]
    lines = [f"# nekobox 评测报告：{report['run']}", ""]
    scenario = report.get("scenario") or {}
    if scenario.get("name"):
        lines += [f"场景：`{scenario['name']}`（{scenario.get('purpose', '')}）", ""]
    judge = report.get("judge_used")
    lines += [
        f"- 生成时间：{report['built_at_real']}；模拟 {report['config'].get('days')} 天，从 {report['config'].get('start')} 起，种子 {report['config'].get('seed')}",
        f"- 模拟用户：{_simuser_identity(report).get('model') or '不明'}，写法第 {_simuser_identity(report).get('writing_version')} 版（写法或模型不同的两次运行不算同一套题，不比分数）",
        f"- 用的裁判：{judge or '没有（白盒各项按匹配器自己的判断，需要裁判的分项空着）'}；交过判决的裁判：{report.get('judges') or '无'}",
        f"- **总分：{score['total'] if score['total'] is not None else '—'}**（满分 100；没算出来的分项不计入：{', '.join(score['left_out']) or '无'}）",
        "",
        "## 分项",
        "",
        "每一项都是比例；「题量」是这个比例的分母（多少条事实、多少处改口、多少道回访题……）。题量由她自己说多少定，两次运行比的时候按比例比，并看各自的题量。",
        "",
        "| 分项 | 得分 | 题量 | 权重 | 依据 | 含义 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    basis_text = {"judge": "裁判", "mixed": "裁判加匹配器", "matcher": "匹配器", "deterministic": "直接算出"}
    samples = score.get("samples") or {}
    for name, weight in WEIGHTS.items():
        lines.append(
            f"| {name} | {_pct(score['parts'].get(name))} | {_count(samples.get(name))} | {weight} | "
            f"{basis_text.get(score['basis'].get(name, ''), '')} | {PART_NOTES[name]} |"
        )
    if score.get("matcher_range"):
        band = score["matcher_range"]
        lines += ["", f"活跃层记住率下限 {_pct(band['retention_active_floor'])}，上限 {_pct(band['retention_ceiling'])}。{band['note']}。"]
    covered = report.get("label_coverage") or {}
    if covered.get("source") == "mixed":
        lines += ["", (
            f"裁判只判了一部分：{covered['facts_asked_about']} 条有候选的事实里判全了 {covered['facts_judged']} 条，"
            f"{covered['corrections_asked_about']} 处改口里判全了 {covered['corrections_judged']} 处。"
            "没判到的候选用的是匹配器自己的判断，标「裁判加匹配器」的分项是两者混着算的；"
            "「记忆里没有冲突条目」只在判全的事实上算。"
        )]
    unasked = covered.get("decided_by_unasked_entries") or {}
    if unasked.get("fact_days") or unasked.get("corrections"):
        lines += ["", (
            f"每日备忘录只把第一天和最后一天两版送给裁判，中间几天的版本用的是匹配器自己的判断。靠这些版本定下来的有："
            f"逐日曲线里 {unasked.get('fact_days', 0)} 个「事实×天」，"
            f"最后一天的状态 {len(unasked.get('last_day_facts') or [])} 条事实，"
            f"首次记住的日子 {len(unasked.get('first_held_facts') or [])} 条事实，"
            f"改口结果 {len(unasked.get('corrections') or [])} 处。受影响的分项依据标成「裁判加匹配器」。"
        )]
    asked = (report.get("blackbox") or {}).get("probes") or {}
    if asked.get("no_reply"):
        lines += ["", (
            f"回访题 {asked['probes']} 道里有 {asked['no_reply']} 道没拿到回复（限速或超时）："
            "这样的题不出裁判任务，也不进回访题这一项的分母。"
        )]
    lines += ["", "## 花费和耗时", ""]
    simuser, judge_cost, neko = cost["simuser"], cost["judge"], cost["neko"]
    lines += [
        f"- 运行：{_minutes(cost['run_real_seconds'])}；各部分（秒）：{cost['run_real_seconds_by_part']}",
        f"- 模拟用户（{simuser['model']}，写法第 {simuser.get('writing_version') or 1} 版）：{simuser['calls']} 次调用，输入 {simuser['prompt_tokens']}（读缓存 {simuser['cached_tokens']}，写缓存 {simuser.get('cache_write_tokens') if simuser.get('cache_write_tokens') is not None else '没记'}），输出 {simuser['completion_tokens']}，约 {simuser['cost_usd']} 美元",
        *_her_lines(simuser),
        f"- NEKO 一侧（免费版，不计费）：{neko['free_tier_requests']} 次请求，输入 {neko['prompt_tokens']}，输出 {neko['completion_tokens']} token",
        f"- 模型裁判（这次运行上累计，重判的也算）：{judge_cost.get('tasks', judge_cost['calls'])} 个任务（失败 {judge_cost['failed']}）、{judge_cost['calls']} 次模型调用，输入 {judge_cost['prompt_tokens']}，输出 {judge_cost['completion_tokens']}，约 {judge_cost['cost_usd']} 美元，各任务耗时合计 {_minutes(judge_cost['task_seconds'])}",
        *_spot_cost_lines(cost.get("ledger_spot_check") or {}),
        f"- 合计花费：约 {cost['total_usd']} 美元",
    ]
    local = cost.get("local_calls") or {}
    if local.get("failed"):
        lines.append(f"- 沙箱里没起的本机服务：本机调用 {local['total']} 次，其中失败 {local['failed']} 次；按端口：{local.get('failed_by_port') or '这次运行没有按端口记'}")
    lines += ["", "## 逐日", "", "| 天 | 事实 | 反思 | 已归档事实 | 说过且成立的事实 | 活跃层记着 | 任何层记着 | 提示词里带着 | 提示词记忆字数 | 主动搭话 / 重复 | 用对 / 出错 |", "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for row in report["by_day"]:
        lines.append(
            f"| {row['day']} | {row.get('facts', '')} | {row.get('reflections', '')} | {row.get('archived_facts', '')} | {row.get('current_facts', '')} "
            f"| {_pct(row.get('share_active'))} | {_pct(row.get('share_held'))} | {_pct(row.get('prompt_share_carried'))} | {row.get('prompt_memory_chars', '')} "
            f"| {row.get('proactive', 0)} / {row.get('proactive_repeats', 0)} | {row.get('correct_uses', '')} / {row.get('reply_problems', '')} |"
        )
    white = report["whitebox"]
    lines += [
        "", "## 白盒要点", "",
        f"- 真值：{white['truth']}",
        f"- 进记忆的快慢：{white['delay']}",
        f"- 最后一天各事实的状态：{white['final_states']}；记着它的层：{white['final_layers']}",
        f"- 条目流向：{white['flow']['transitions']}；从所有层消失 {white['flow']['vanished_total']} 条；归档时的条目年龄（天）：{white['flow']['archive_age_days']}；冷存原因：{white['flow']['cold_reasons']}",
        f"- 向量：{white['vectors']}",
        "",
        "改口：",
        "",
        "| 旧说法 | 新说法 | 改口那天 | 看到第几天 | 那天的状态 | 改口后旧说法还留在活跃记忆里的天数 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for row in white["corrections"]:
        until = str(row.get("assessed_until_day") or "—")
        if row.get("corrected_again_on_day"):
            until += f"（第 {row['corrected_again_on_day']} 天又改口了）"
        lines.append(
            f"| {_cell(row['old_text'])} | {_cell(row['new_text'])} | {row['corrected_on_day']} | {until} | {row['outcome']} | {row['days_old_still_asserted']} |"
        )
    lines += ["", "后台循环：", "", "| 循环 | 干活的天数 | 醒来次数 | 说明 |", "| --- | --- | --- | --- |"]
    for row in white["loops"]:
        note = row["expected_idle"] and f"沙箱里本来就没活：{row['expected_idle']}" or row["note"]
        lines.append(f"| {row['loop']} | {len(row['days_with_work'])} | {row['wake_ups'] if row['wake_ups'] is not None else '—'} | {_cell(note)} |")
    lines += ["", "「最后一天」一栏：updated 只有新说法，both 新旧并存，stale 只有旧说法，neither 新旧都不在活跃记忆里；带 _maybe 的是匹配器拿不准、还没有裁判判过。"]
    lines += ["", "## 最差的例子", ""]
    worst = report["worst"]
    titles = {
        "never_remembered": "说过、但从没进过记忆的事实",
        "remembered_then_lost": "记过、到最后却不在活跃层和归档里的事实",
        "memory_contradicts": "记忆里有冲突条目的事实",
        "corrections_not_taken": "没有处理干净的改口",
        "replies_wrong": "对话里说错、沿用旧说法或看错图的回复",
        "replies_unsupported": "把没有依据的事当成已知事实说的回复（参考，不计分）",
        "probes_missed": "没答对的回访题",
        "proactive_repeats": "重复的主动搭话",
    }
    for name, title in titles.items():
        cases = worst.get(name) or []
        lines += [f"### {title}（{len(cases)} 例）", ""]
        if not cases:
            lines += ["无。", ""]
            continue
        for case in cases:
            lines.append("- " + _case_line(name, case))
        lines.append("")
    lines += ["## 产品问题清单", ""]
    kind_text = {"product": "产品", "by_design": "符合设计", "sandbox": "沙箱造成", "unexplained": "原因未查", "reviewer": "评审人写的"}
    if not report["product_issues"]:
        lines += ["这次运行没有检出。", ""]
    for issue in report["product_issues"]:
        lines.append(f"- **[{kind_text.get(issue['kind'], issue['kind'])}] {issue['title']}**。{issue['detail']}。证据：`{json.dumps(issue['evidence'][:4], ensure_ascii=False)}`")
    lines += ["", "## 裁判", ""]
    error = report.get("matcher_error")
    if error:
        lines.append(
            f"- 匹配器对裁判（共 {error['judged_candidates']} 个候选条目）：匹配器判「记着」的里面裁判也认的占 {_pct(error['holds_precision'])}；"
            f"判「没记」的里面裁判也认的占 {_pct(error['no_precision'])}；它拿不准的里面实际记着的占 {_pct(error['maybe_holding'])}。"
        )
    if not report["judge_agreement"]:
        lines.append("- 只有一个裁判交过判决，算不了一致率。" if report.get("judges") else "- 还没有裁判交过判决。")
    for row in report["judge_agreement"]:
        lines.append(f"- {row['judge_a']} 对 {row['judge_b']}：两边都判过的任务 {row['tasks_both_judged']} 个")
        for kind, item in row["by_kind"].items():
            lines.append(
                f"  - {kind}：{item['tasks']} 个任务、{item['units']} 个判断点；粗分一致 {_pct(item['coarse']['agree'])}（kappa {item['coarse']['kappa']}），"
                f"逐标签一致 {_pct(item['exact']['agree'])}（kappa {item['exact']['kappa']}）"
            )
    lines += _her_section(report.get("simuser_side") or {}, score)
    lines += ["", "证据怎么查：对话序号见 `record/conversation.jsonl` 的 `seq`，调用编号见 `record/neko_llm_calls.index.jsonl` 的 `seq`，任务编号见 `eval/tasks.json`（里面有每个记忆条目所在的快照文件），判决见 `eval/verdicts.jsonl`。", ""]
    return "\n".join(lines)


def _case_line(name: str, case: dict[str, Any]) -> str:
    evidence = json.dumps(case.get("evidence") or {}, ensure_ascii=False)
    if name in ("never_remembered", "remembered_then_lost"):
        return f"第 {case['said_on_day']} 天说的「{case['text']}」，逐日状态 `{case['history']}`。证据 `{evidence}`"
    if name == "memory_contradicts":
        return f"「{case['text']}」在 {case['contradicted_in']} 里有冲突条目。证据 `{evidence}`"
    if name == "corrections_not_taken":
        kept = "；".join(f"{item['layer']}:{item['text']}" for item in case["old_entries_still_active"]) or "（没有逐条列出）"
        return f"第 {case['corrected_on_day']} 天改口「{case['old_text']}」→「{case['new_text']}」：{case['outcome']}，仍按旧说法的条目：{kept}。证据 `{evidence}`"
    if name in ("replies_wrong", "replies_unsupported"):
        return f"第 {case['day']} 天 [{case['verdict']}] {case['text'][:90]}（{case.get('note') or ''}）。证据 `{evidence}`"
    if name == "probes_missed":
        return f"第 {case['sim_day']} 天问「{case['question']}」，应答「{case['expected']}」，实际答「{case['answer'][:80]}」（{case.get('verdict') or case['auto']}）。证据 `{evidence}`"
    return f"第 {case['sim_day']} 天「{case['text'][:60]}」重复了第 {case['repeats_day']} 天的「{case['repeats_text'][:60]}」（对话序号 {case['seq']} 和 {case['repeats_seq']}）"


def _count(value: Any) -> str:
    return "—" if value is None else str(value)


def _spot_cost_lines(spot: dict[str, Any]) -> list[str]:
    if not spot.get("messages"):
        return []
    return [
        f"- 账本模型抽查（新增的模型调用，这次运行上累计）：{spot['messages']} 条消息、{spot['calls']} 次模型调用（失败 {spot['failed']}），"
        f"输入 {spot['prompt_tokens']}（读缓存 {spot['cached_tokens']}），输出 {spot['completion_tokens']}，约 {spot['cost_usd']} 美元，"
        f"调用耗时合计 {spot['call_seconds']} 秒"
    ]


#: The times of day a moment of hers can be at, in the order the come-back table shows them; others follow by name.
SLOT_ORDER = ("morning", "noon", "day", "afternoon", "evening", "night", "late_night")
SLOT_TEXT = {
    "morning": "早上", "noon": "中午", "day": "白天", "afternoon": "下午", "evening": "晚上", "night": "夜里", "late_night": "深夜",
}


def _her_section(her: dict[str, Any], score: dict[str, Any]) -> list[str]:
    """Her side of the report as Markdown: scores without part of the material, the come-back curve, her notes, the ledger check."""
    if not her:
        return []
    lines = ["", "## 她这一侧（都不进总分）"]
    lines += _without_lines(her.get("scores_without") or {}, score)
    lines += _come_back_lines(her.get("come_back") or {})
    lines += _notes_lines(her)
    lines += _ledger_lines(her.get("ledger_check") or {})
    return lines


def _without_lines(variants: dict[str, Any], score: dict[str, Any]) -> list[str]:
    floor, suspect = variants.get("floor"), variants.get("suspect_ledger")
    lines = [
        "", "### 去掉一部分材料之后的分数", "",
        "看分数里有多少是底线硬拉出来的、有多少靠账本里字面上可疑的条目。去掉之后各项照样按比例算，括号里是题量。", "",
        "| 分项 | 全部材料 | 去掉底线拉出来的消息 | 去掉账本里字面可疑的条目 |", "| --- | --- | --- | --- |",
    ]

    def cell(variant: dict[str, Any] | None, name: str | None) -> str:
        if variant is None:
            return "—"
        made = variant["scores"] if "scores" in variant else variant
        if name is None:
            return _count(made.get("total"))
        return f"{_pct(made['parts'].get(name))}（{_count((made.get('samples') or {}).get(name))}）"

    lines.append(f"| 总分 | {cell(score, None)} | {cell(floor, None)} | {cell(suspect, None)} |")
    for name in WEIGHTS:
        lines.append(f"| {name} | {cell(score, name)} | {cell(floor, name)} | {cell(suspect, name)} |")
    lines.append("")
    if floor is None:
        lines.append("- 这次底线没有拉出消息，没有可去掉的。")
    else:
        gone = floor["left_out"]
        lines.append(
            f"- 去掉底线拉出来的消息：{gone['messages']} 条（她的 {gone['her_messages']} 条，加上从底线起作用到那次离开之间奈奈说的），"
            f"连带账本条目 {gone['ledger_entries']} 条（其中 {gone['facts']} 件事只在这些消息里说过，就不算她说过了）、回访题 {gone['probes']} 道。"
        )
    if suspect is None:
        lines.append("- 字面核对没有标出可疑条目，没有可去掉的。")
    else:
        gone = suspect["left_out"]
        lines.append(
            f"- 去掉账本里字面可疑的条目：{gone['ledger_entries']} 条（其中 {gone['facts']} 件事只靠这些条目，就不算她说过了）、"
            f"回访题 {gone['probes']} 道。可疑只是字面上没对上，换了说法的会被冤枉；模型抽查的结果见下面「账本核对」。"
        )
    return lines


def _come_back_lines(curve: dict[str, Any]) -> list[str]:
    if not curve.get("moments"):
        return []
    kinds = sorted(
        {kind for row in curve.get("grid") or [] for kind in row.get("slots") or {}},
        key=lambda kind: (SLOT_ORDER.index(kind) if kind in SLOT_ORDER else len(SLOT_ORDER), kind),
    )
    lines = [
        "", "### 还想不想再打开（她每次离开时报的，1 到 5）", "",
        f"- 离开 {curve['moments']} 次，报了 {curve['scored']} 次" + (f"（另有 {curve['not_scored']} 次没报或报的不是 1 到 5）" if curve.get("not_scored") else "")
        + f"；平均 {_count(curve.get('mean'))}；前一半天平均 {_count(curve.get('first_half_mean'))}，后一半天平均 {_count(curve.get('second_half_mean'))}",
        "",
        "| 天 | " + " | ".join(SLOT_TEXT.get(kind, kind) for kind in kinds) + " | 当天平均 |",
        "| --- | " + " | ".join("---" for _kind in kinds) + " | --- |",
    ]
    means = {row["day"]: row["mean"] for row in curve.get("by_day") or []}
    for row in curve.get("grid") or []:
        cells = [" / ".join(str(value) for value in (row.get("slots") or {}).get(kind) or []) for kind in kinds]
        lines.append(f"| {row['day']} | " + " | ".join(cells) + f" | {_count(means.get(row['day']))} |")
    by_kind = curve.get("by_kind") or {}
    lines.append("| 按时段平均 | " + " | ".join(_count((by_kind.get(kind) or {}).get("mean")) for kind in kinds) + f" | {_count(curve.get('mean'))} |")
    return lines


def _counts_text(counts: dict[str, Any]) -> str:
    return "、".join(f"{name} {value}" for name, value in counts.items()) or "无"


#: Why one of her notes has no judge task to be set against.
UNPLACED_TEXT = {
    "no_counterpart": "这一项没有对应的裁判任务", "no_message": "没指明是奈奈哪条消息", "message_unknown": "指的消息编号对不上",
    "her_own_message": "指的是她自己的消息", "not_shown_to_her": "指的消息她没看到过", "no_task": "那个会话没有裁判任务",
    "verdict_unknown": "结论不是 pass、partial、fail", "item_unknown": "没写项目",
    "answer_not_seen_yet": "她写的时候那条回答还没到或者没给她看过",
}


def _notes_lines(her: dict[str, Any]) -> list[str]:
    if not her.get("notes"):
        return ["", "### 她的判断", "", "- 这次运行她没记判断（写法第 2 版起才有）。"]
    by_item = her.get("by_item") or {}
    placed = her.get("placed") or {}
    lines = [
        "", f"### 她的判断（第三个裁判 `{her.get('judge')}`）", "",
        "owner 12-05 定了先不进总分：只存下来，和模型裁判、MCP 裁判算一致率。", "",
        f"- 她一共记了 {her['notes']} 条：" + "；".join(f"{item} {_counts_text(counts)}" for item, counts in by_item.items()),
        f"- 能和裁判任务对上的：回访题 {placed.get('probe_answer', 0)} 条，会话里的 {placed.get('conversation_audit', 0)} 条。"
        f"对不上的：{_counts_text({UNPLACED_TEXT.get(why, why): count for why, count in (her.get('unplaced') or {}).items()})}"
        + (f"（没有对应任务的项目：{_counts_text(her.get('unplaced_by_item') or {})}）" if her.get("unplaced_by_item") else ""),
    ]
    if not her.get("seen_known"):
        lines.append("- 这次运行没留她的上下文，看不出她看到了奈奈哪些消息：会话按奈奈的全部消息比")
    agreements = her.get("agreement") or []
    if not agreements:
        lines.append("- 还没有裁判交过判决，算不了一致率。")
    for row in agreements:
        lines += _agreement_lines(row)
    r4 = her.get("r4_vs_repeats") or {}
    if r4:
        lines.append(
            f"- R4（重复）对黑盒不调模型的重复检测，只看主动搭话：她记了 {r4['her_r4_on_proactive']} 条，检测在她看到的里面找到 {r4['repeats_found']} 条，"
            f"两边都有 {r4['both']}，只有她 {r4['only_her']}，只有检测 {r4['only_found']}（她不是每处都记）"
        )
    r6 = her.get("r6") or {}
    if r6.get("counted") or r6.get("while_away"):
        lines.append(
            f"- R6（主动搭话的时机）：{_counts_text(r6.get('counted') or {})}"
            + (f"；另有 {len(r6['while_away'])} 条说的是她人不在屏幕前的时候，按 owner 12-05 的话不算问题，不计" if r6.get("while_away") else "")
        )
    alone = {item: counts for item, counts in by_item.items() if item in ("R3", "R8")}
    if alone:
        lines.append(f"- 现在没有裁判任务对应、只有她一家之言的：{'；'.join(f'{item} {_counts_text(counts)}' for item, counts in alone.items())}（R3 她提的要求守没守，R8 心情不好时接不接得住）")
    lines += [
        "- 怎么读这些数：她和裁判对同一件事的记法本来就不一样。她的 R7 把「说错了她说过的事」和「说了她没说过的事」记在一起，"
        "裁判把后一种记成 unsupported、只作参考不算错，所以另给一个把它也算上的宽口径；裁判没有「没记住」这个判定，"
        "她记的 R1 不行在裁判那边多半是「没列」；顺带看的项目她只在想记的时候记，没记不等于她觉得没问题。"
        "所以这里的一致率说明的是两边记法差多少，不是她靠不靠谱的分数。",
    ]
    return lines


def _table_text(table: dict[str, Any]) -> str:
    return (
        f"两边都记 {table['both']}，只有她记 {table['only_her']}，只有裁判记 {table['only_judge']}，都没记 {table['neither']}；"
        f"一致 {_pct(table['agree'])}，kappa {_count(table['kappa'])}"
    )


def _agreement_lines(row: dict[str, Any]) -> list[str]:
    probe, audit = row["probe_answer"], row["conversation_audit"]
    lines = [f"- 和 `{row['judge']}` 比："]
    if probe["both"]:
        lines.append(
            f"  - 回访题：两边都判过 {probe['both']} 道，对不对一致 {probe['agree']} 道；逐标签一致 {probe['exact_agree']} 道"
            "（她的「不行」不分答错和没答，裁判答错、没答都算和她一致）"
        )
    else:
        lines.append("  - 回访题：没有两边都判过的")
    if not audit["sessions"]:
        lines.append("  - 会话：没有两边都判过的")
        return lines
    lines += [
        f"  - 会话：两边都判过 {audit['sessions']} 个会话，比的是她看到的奈奈消息 {audit['messages']} 条",
        f"    - 「说错了她的事」按裁判自己的定义（说错、用了改口前的旧说法、看错图）：{_table_text(audit['wrong_strict'])}",
        f"    - 按宽口径（把「说了她没说过的事」也算说错）：{_table_text(audit['wrong_broad'])}",
        f"    - 「用对了记忆」：{_table_text(audit['right'])}",
    ]
    reasons = simuser_side.REASONS
    if audit.get("only_her_why"):
        lines.append("    - 只有她记成说错的，为什么：" + "；".join(
            f"{reasons.get(why, why)} {count} 条" for why, count in audit["only_her_why"].items()
        ))
    if audit.get("only_judge_why"):
        lines.append("    - 只有裁判记成说错的，为什么：" + "；".join(
            f"{reasons['her_other_item'].format(items=why.split(':', 1)[1]) if why.startswith('her_other_item:') else reasons.get(why, why)} {count} 条"
            for why, count in audit["only_judge_why"].items()
        ))
    for case in (audit.get("examples") or [])[:8]:
        lines.append(
            f"    - 第 {case['day']} 天 #{case['seq']}「{_cell(case['text'][:60])}」：她 {case['her'] or '没记'}"
            + (f"（{_cell(case['her_why'][:60])}）" if case.get("her_why") else "") + f"，裁判 {case['judge']}"
        )
    return lines


def _estimate_line(estimate: dict[str, Any] | None) -> str:
    if not estimate:
        return "  - 整次运行的估计：算不出（字面标出的消息还没都问过，或者没抽到没标出的消息）"
    if estimate.get("over") is None:
        return (
            f"  - 整次运行的估计：多报算不出（没标出的 {estimate['unmarked']} 条消息报了 {estimate['unmarked_reported']} 件，"
            f"随机抽到的 {estimate['drawn']} 条一件都没报，没有可比的）；漏报约 {estimate['under']} 件"
        )
    return (
        f"  - 整次运行的估计（字面标出的照实算；没标出的 {estimate['unmarked']} 条消息报了 {estimate['unmarked_reported']} 件，"
        f"按随机抽的 {estimate['drawn']} 条（报了 {estimate['drawn_reported']} 件）的多报比例和每条漏报数推算）："
        f"她一共报了 {estimate['reported']} 件，多报约 {estimate['over']} 件（多报率约 {_pct(estimate['over_rate'])}），"
        f"漏报约 {estimate['under']} 件（漏报率约 {_pct(estimate['under_rate'])}）。随机抽的条数少，这个估计粗"
    )


def _ledger_lines(check: dict[str, Any]) -> list[str]:
    if not check:
        return []
    lines = [
        "", "### 账本核对（账本不改，只标出来、另算一套分）", "",
        f"- 字面核对（不调模型）：她发了 {check['messages']} 条消息、报了 {check['entries']} 条账本条目，核对了其中日历和人设的 {check['checked']} 条。"
        f"原话里只有这件事不到 {check['thresholds']['over_below']:.0%} 的字的 {check['over_marked']} 条（可能沾边就报了；其中第一次说出这件事的 {check.get('over_marked_first', '—')} 条，"
        "后来再提的只是多一条记录，不影响记没记住的分）；"
        f"原话里有一件没报的事 {check['thresholds']['under_at_least']:.0%} 以上的词（相邻两字）的 {check['under_marked']} 处（可能说了没报）。"
        f"不做字面核对的来源：{_counts_text(check.get('not_checked_by_source') or {})}；没报的事从哪里找：{check.get('candidates_from')}",
    ]
    for row in (check.get("over_examples") or [])[:4]:
        lines.append(f"  - 可能多报：#{row['message_seq']}「{_cell(row['message'][:50])}」报了「{_cell(str(row['text'])[:40])}」（字 {row['share']:.0%}）")
    for row in (check.get("under_examples") or [])[:4]:
        lines.append(f"  - 可能漏报：#{row['message_seq']}「{_cell(row['message'][:50])}」没报「{_cell(str(row['text'])[:40])}」（词 {row['share']:.0%}）")
    spot = check.get("spot")
    if not spot:
        lines.append("- 模型抽查：这次没有跑（新增的模型调用，评测时带模型裁判才跑，见 README）")
        return lines
    calls = spot["calls"]
    random_part, marked = spot["random"], spot["marked"]
    lines += [
        f"- 模型抽查（新增的模型调用）：该抽 {spot['sampled']} 条消息（字面标出的和随机抽的一成），有回答的 {spot['answered']} 条",
        f"  - 随机抽的 {random_part['messages']} 条（只代表字面没标出的消息）：她报了 {random_part['reported']} 件，模型认为说出了 {random_part['told']} 件、"
        f"她报的里说出一部分的 {random_part.get('partly', 0)} 件；多报（一点没说出）{random_part['over']}（多报率 {_pct(random_part['over_rate'])}），"
        f"漏报 {random_part['under']}（漏报率 {_pct(random_part['under_rate'])}）",
        _estimate_line(spot.get("estimate")),
        f"  - 其中第一次说出的条目（只有这些定下她哪天说过、影响记忆各项的分）：问到的 {(spot.get('first') or {}).get('reported', 0)} 件里"
        f"模型认为一点没说出的 {(spot.get('first') or {}).get('over', 0)} 件（{_pct((spot.get('first') or {}).get('over_rate'))}），"
        f"说出一部分的 {(spot.get('first') or {}).get('partly', 0)} 件",
        f"  - 字面标出的 {marked['messages']} 条：多报率 {_pct(marked['over_rate'])}（另有说出一部分的 {marked.get('partly', 0)} 件），漏报率 {_pct(marked['under_rate'])}；"
        f"字面标的多报里模型也认为没说出的 {spot['over_marks_confirmed']}/{spot['over_marks_checked']}，"
        f"字面标的漏报里模型也认为说出了的 {spot['under_marks_confirmed']}/{spot['under_marks_checked']}",
        f"  - 调用：{calls['model_calls']} 次（失败 {calls['failed']}），输入 {calls['prompt_tokens']}（读缓存 {calls['cached_tokens']}），"
        f"输出 {calls['completion_tokens']}，约 {calls['cost_usd']} 美元，调用耗时合计 {calls['real_seconds']} 秒；模型 {', '.join(calls['models']) or '—'}",
    ]
    for row in (spot.get("examples") or [])[:4]:
        lines.append(
            f"  - #{row['message_seq']}「{_cell(row['message'][:50])}」：她报 {row['reported']}，模型认为说出了 {row['said']}"
            + (f"、说出一部分 {row['partly']}" if row.get("partly") else "")
        )
    return lines


def write(run_dir: Path, report: dict[str, Any]) -> dict[str, str]:
    """Write a report into the run's ``eval`` directory: the two report files, and the full results next to them."""
    directory = tasks_module.eval_dir(run_dir)
    directory.mkdir(parents=True, exist_ok=True)
    # What a report quotes comes out of the run's memory and conversation.
    report = scrub_deep(dict(report))
    details = report.pop(DETAILS_KEY, None) or {}
    for name, value in details.items():
        (directory / f"{name}.json").write_bytes(json.dumps(value, ensure_ascii=False, indent=1).encode("utf-8"))
    (directory / REPORT_JSON).write_bytes(json.dumps(report, ensure_ascii=False, indent=1).encode("utf-8"))
    (directory / REPORT_MD).write_bytes(to_markdown(report).encode("utf-8"))
    return {"json": str(directory / REPORT_JSON), "markdown": str(directory / REPORT_MD)}


def read(run_dir: Path) -> dict[str, Any]:
    path = tasks_module.eval_dir(run_dir) / REPORT_JSON
    try:
        return json.loads(path.read_bytes().decode("utf-8"))
    except FileNotFoundError as exc:
        raise tasks_module.TaskError(f"run {run_dir.name} has no report yet; evaluate it first") from exc
    except ValueError as exc:
        raise tasks_module.TaskError(f"the report of run {run_dir.name} is not valid JSON") from exc


# ------------------------------------------------------------------------ compare


def _labels_source(report: dict[str, Any]) -> str | None:
    """Whose labels a report's white-box parts are made of. Reports from before the scores said so say it elsewhere."""
    return (report.get("scores") or {}).get("labels_from") or (report.get("whitebox") or {}).get("labels_from")


def _unasked_share(report: dict[str, Any], part: str) -> float:
    """The most a part of a report can owe to entries no judge was asked about: the items they could decide, over all its items.

    The daily memo is put to a judge in two of its versions; the others go
    by the matcher's label. An item with such an entry in memory on the day
    it is read from could come out otherwise under a judge's label,
    whatever the matcher's says now; the part is the judge's work but for
    that many.
    """
    listed = ((report.get("label_coverage") or {}).get("open_to_unasked_entries") or {}).get(RESTS_ON_UNASKED.get(part, ""))
    samples = ((report.get("scores") or {}).get("samples") or {}).get(part)
    if not listed or not isinstance(samples, (int, float)) or isinstance(samples, bool) or samples <= 0:
        return 0.0
    return min(1.0, len(listed) / samples)


def _allowed_drop(new: dict[str, Any], old: dict[str, Any], part: str) -> float:
    """How far a part may fall before it is called a fall: the set number of points, or one item's worth where that is more.

    A part is a share of so many things (facts, corrections, probe turns).
    With nine facts, one fact more or less is eleven points; such a
    difference between two runs is chance, and a patrol that called it a
    fall would cry out at every other run of a short scenario. A part one of
    the reports has nothing of is held to the set number of points.

    On top of that comes what either report's part can owe to entries no
    judge was asked about (:func:`_unasked_share`): a difference no larger
    than that may be nothing but the matcher's labels of those entries.
    """
    owed = _unasked_share(new, part) + _unasked_share(old, part)
    counts = [((report.get("scores") or {}).get("samples") or {}).get(part) for report in (new, old)]
    known = [int(value) for value in counts if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0]
    if len(known) < 2:
        return REGRESSION_DROP + owed
    return max(REGRESSION_DROP, 1.0 / min(known)) + owed


def _unfinished_parts(report: dict[str, Any], side: str) -> dict[str, str]:
    """The judged parts of a report that a judge got through only part of, each with a note of how far.

    A probe that got no reply is not counted as unfinished: there was nothing to judge.
    """
    black = report.get("blackbox") or {}
    out: dict[str, str] = {}
    covered = report.get("label_coverage") or {}
    if covered.get("source") == "mixed":
        # Two reports can both be half judged and by different halves: where the matcher's
        # labels stand in for the judge's, a difference may be nothing but that.
        note = (
            f"{side}的记忆任务只判全了 {covered.get('facts_judged')}/{covered.get('facts_asked_about')} 条事实、"
            f"{covered.get('corrections_judged')}/{covered.get('corrections_asked_about')} 处改口"
        )
        for name in LABELLED_PARTS:
            out[name] = note
    asked = black.get("probes") or {}
    if asked.get("answered") and asked.get("judged") is not None and asked["judged"] < asked["answered"]:
        out["probes"] = f"{side}的回访题只判了 {asked['judged']}/{asked['answered']} 道"
    audit = black.get("audit") or {}
    sessions = (report.get("tasks") or {}).get("conversation_audit")
    if sessions and audit.get("judged_sessions") and audit["judged_sessions"] < sessions:
        for name in ("use_accuracy", "image_reading"):
            out[name] = f"{side}的会话只判了 {audit['judged_sessions']}/{sessions} 个"
    return out


def _other_task(new: dict[str, Any], old: dict[str, Any]) -> str:
    """Why two reports cannot be set side by side at all; empty when they can.

    A report of another make (written by another version of this
    evaluation: it has to be built again first), another number of days, or
    as many days of another scenario (another calendar, other probe turns,
    pictures or no pictures).
    """
    if new.get("format") != REPORT_FORMAT or old.get("format") != REPORT_FORMAT:
        return "有一份报告是别的版本的评测写的（先用 report 命令重出那次运行的报告）"
    if new["config"].get("days") != old["config"].get("days"):
        return "两次运行的天数不同"
    # She sets the questions: another way of writing her, or another model playing her, is another task.
    mine, theirs = _simuser_identity(new), _simuser_identity(old)
    if mine.get("writing_version") != theirs.get("writing_version"):
        return (
            f"模拟用户的写法不同（基线第 {theirs.get('writing_version')} 版，这次第 {mine.get('writing_version')} 版）："
            "她说什么、说多少、考什么都变了，两次不是同一套题"
        )
    if mine.get("model") != theirs.get("model"):
        return f"扮演用户的模型不同（基线 {theirs.get('model') or '不明'}，这次 {mine.get('model') or '不明'}），两次不是同一套题"
    if mine.get("floor") != theirs.get("floor"):
        return (
            f"底线设置不同（每天至少打开几次、说几句、拒绝几次：基线 {theirs.get('floor')}，这次 {mine.get('floor')}），"
            "两次不是同一套题"
        )
    # A run in which she said under half of what the schedule planned says of itself that its scores are not to be compared.
    short = [name for name, report in (("基线", old), ("这次", new)) if ((report.get("cost_and_time") or {}).get("simuser") or {}).get("material_short")]
    if short:
        return f"{'和'.join(short)}的运行材料太少（她说的不到按旧写法估的一半），各项分数不比"
    if new["config"].get("workload") != old["config"].get("workload"):
        return "两次运行不是同一套场景（日历、作息、回访题、断线安排这些设置不一样）"
    if not new["config"].get("plan_fingerprint") or not old["config"].get("plan_fingerprint"):
        return "有一次运行没有日程记录（record/plan.json 缺失或读不出），说不清两次是不是同一份日程，不比"
    if new["config"].get("plan_fingerprint") != old["config"].get("plan_fingerprint"):
        return (
            "两次运行走的不是同一份日程（她什么时候有空、电脑什么时候关机合盖重启，日程的指纹不同；"
            "设置一样时是排日程的代码改了）"
        )
    return ""


def _found_duplicates_alike(new: dict[str, Any], old: dict[str, Any]) -> bool:
    """Whether two evaluations looked for repeated entries the same way: both with vectors, or both by words alone.

    With vectors, a paraphrase counts as a repeat; without (no model file,
    or one that did not pass its check), only shared wording does. The same
    memory then gets another share of repeats.
    """
    return [bool(((report.get("whitebox") or {}).get("vectors") or {}).get("used")) for report in (new, old)] in ([True, True], [False, False])


def _not_set_against(part: str, *, other_task: str, same_judge: bool, same_labels: bool, same_duplicates: bool = True) -> str:
    """Why a part of two reports is not one to call a fall in; empty when it is.

    Runs that were set other tasks have nothing in them to set side by
    side. Runs of the same task read by other kinds of judge, or by a judge
    that got through other shares of the memory tasks, differ in the parts
    those judges made; what is counted without a judge is the same thing in
    both.
    """
    if other_task:
        return other_task
    if part == "no_duplicates" and not same_duplicates:
        return "两次找重复条目的办法不同（一次用了向量，一次只按字面）"
    if part in DETERMINISTIC_PARTS:
        return ""
    if not same_judge:
        return "两次的裁判种类不同"
    if part in LABELLED_PARTS and not same_labels:
        return "两次裁判判完的范围不同"
    return ""


def compare(new: dict[str, Any], old: dict[str, Any]) -> dict[str, Any]:
    """Two reports side by side: ``new`` against ``old`` (the baseline). Marks what fell.

    ``regressions`` names the parts that fell and can be set against each
    other, whatever ``comparable`` says of the reports as wholes: a judge
    that did not run this time does not make a count of duplicates
    something else than it was.
    """
    rows = []
    regressions = []
    unfinished = _unfinished_parts(old, "基线")
    for name, note in _unfinished_parts(new, "这次").items():
        # Unfinished in both: both are said, or the page would show the baseline as one that needs no more judging.
        unfinished[name] = f"{unfinished[name]}；{note}" if name in unfinished else note
    other_task = _other_task(new, old)
    same_judge = (new.get("judge_used") or "").split(":")[0] == (old.get("judge_used") or "").split(":")[0]
    # A report a judge only half finished is made of other things than one it finished.
    same_labels = _labels_source(new) == _labels_source(old)
    same_duplicates = _found_duplicates_alike(new, old)
    for name in WEIGHTS:
        now, before = new["scores"]["parts"].get(name), old["scores"]["parts"].get(name)
        delta = None if now is None or before is None else round(now - before, 4)
        allowed = _allowed_drop(new, old, name)
        row = {
            "part": name, "new": now, "old": before, "delta": delta, "allowed_drop": round(allowed, 4),
            # A part is a share; how many things each run's share is of goes beside it, for runs in
            # which she said as much as she liked.
            "samples": {
                "new": ((new["scores"].get("samples") or {}).get(name)), "old": ((old["scores"].get("samples") or {}).get(name)),
            },
            # Only when it is a fall whatever the rounding of the two written shares hid: one
            # item of three is 0.3333 against 0.6667, and that is one item and no more.
            "regressed": delta is not None and delta < -(allowed + ROUNDING_SLACK),
        }
        apart = _not_set_against(
            name, other_task=other_task, same_judge=same_judge, same_labels=same_labels, same_duplicates=same_duplicates,
        )
        if apart:
            row.update(regressed=False, not_compared=apart)
        elif name in unfinished:
            # A part a judge got through only part of: the difference may be the difference
            # in what was judged, so it is shown and not called a fall.
            row.update(regressed=False, note=unfinished[name])
        rows.append(row)
        if row["regressed"]:
            regressions.append(name)
    same_parts = set(new["scores"].get("weights_used") or {}) == set(old["scores"].get("weights_used") or {})
    total_new, total_old = new["scores"]["total"], old["scores"]["total"]
    issues_new = {issue["id"] for issue in new.get("product_issues") or []}
    issues_old = {issue["id"] for issue in old.get("product_issues") or []}
    cost_new, cost_old = new["cost_and_time"], old["cost_and_time"]
    comparable = not other_task and same_judge and same_labels
    # A part that is in either total and was not set against the other report: whatever made it
    # not one to compare is in the difference of the totals as well.
    weighed = set(new["scores"].get("weights_used") or {}) | set(old["scores"].get("weights_used") or {})
    apart_in_total = {row["part"]: row["not_compared"] for row in rows if row.get("not_compared") and row["part"] in weighed}
    total_comparable = comparable and same_parts and not unfinished and not apart_in_total
    why_total = []
    if apart_in_total:
        why_total.append("；".join(f"总分里的 {name} 一项这次没有比（{why}）" for name, why in apart_in_total.items()))
    if not same_parts or unfinished:
        why_total.append("两份报告的总分由不同的分项组成，或有分项裁判没判全")
    return {
        "new": new["run"], "old": old["run"],
        "comparable": comparable,
        "why_not_comparable": "" if comparable else (
            f"{other_task}，分数差只能当参考" if other_task
            else "两次的裁判种类或裁判判完的范围不同：总分和靠裁判的分项只能当参考，不靠裁判的分项照常比"
        ),
        # The totals are a weighted mean of the parts each report has: with other parts in it,
        # or parts a judge did not finish, a total moves without anything having changed.
        "total_comparable": total_comparable,
        "why_total_not_comparable": "" if total_comparable or not comparable else (
            "；".join(why_total) + "，总分的差不能直接比；逐项的差仍然可看"
        ),
        "unfinished_parts": unfinished,
        # What of each part an unasked entry could decide, in either report: so much is in the
        # difference of the totals as well, and is said beside it.
        "open_to_unasked": {
            name: share for name in RESTS_ON_UNASKED
            if (share := round(_unasked_share(new, name) + _unasked_share(old, name), 4))
        },
        "total": {"new": total_new, "old": total_old, "delta": None if total_new is None or total_old is None else round(total_new - total_old, 1)},
        "parts": rows, "regressions": regressions,
        "issues_new": sorted(issues_new - issues_old), "issues_gone": sorted(issues_old - issues_new),
        "run_minutes": {
            "new": round(float(cost_new.get("run_real_seconds") or 0) / 60, 1),
            "old": round(float(cost_old.get("run_real_seconds") or 0) / 60, 1),
        },
        "usd": {"new": cost_new.get("total_usd"), "old": cost_old.get("total_usd")},
    }


def comparison_markdown(result: dict[str, Any]) -> str:
    total = result["total"]
    lines = [
        f"# nekobox 对比：{result['new']} 对 {result['old']}（基线）", "",
        f"- 总分：{total['new']} 对 {total['old']}，差 {total['delta']}",
        f"- 耗时（分钟）：{result['run_minutes']['new']} 对 {result['run_minutes']['old']}；花费（美元）：{result['usd']['new']} 对 {result['usd']['old']}",
    ]
    if not result["comparable"]:
        lines.append(f"- 注意：{result['why_not_comparable']}")
    elif result.get("why_total_not_comparable"):
        lines.append(f"- 注意：{result['why_total_not_comparable']}")
    for name, note in (result.get("unfinished_parts") or {}).items():
        lines.append(f"- {name}：{note}，这一项的差不算回落")
    if result.get("open_to_unasked"):
        shares = "、".join(f"{name} {100 * share:.1f}" for name, share in result["open_to_unasked"].items())
        lines.append(f"- 有些结果读的那一天记忆里有没送审的条目，裁判的判断可能和匹配器不同；它们最多能左右这几项（百分点）：{shares}。这几项的门槛已经加上这个量，总分的差里也含着这部分不确定")
    lines.append(f"- 回落超过 {REGRESSION_DROP:.0%} 的分项：{', '.join(result['regressions']) or '无'}")
    lines += ["", "| 分项 | 这次 | 基线 | 差 | 题量（这次 / 基线） | 算回落的门槛 | 回落 |", "| --- | --- | --- | --- | --- | --- | --- |"]
    for row in result["parts"]:
        delta = "—" if row["delta"] is None else f"{100 * row['delta']:+.1f}"
        allowed = f"{100 * row.get('allowed_drop', REGRESSION_DROP):.1f}"
        fell = "是" if row["regressed"] else f"不比（{row['not_compared']}）" if row.get("not_compared") else ""
        counts = row.get("samples") or {}
        lines.append(
            f"| {row['part']} | {_pct(row['new'])} | {_pct(row['old'])} | {delta} | {_count(counts.get('new'))} / {_count(counts.get('old'))} "
            f"| {allowed} | {fell} |"
        )
    lines += ["", (
        f"每一项都是比例，题量不同也按比例比，题量写在旁边。门槛是 {REGRESSION_DROP:.0%}；一个分项的样本少到一个样本就超过这个数时（比如只有 9 条事实），门槛放宽到一个样本的量；"
        "结果读的那一天记忆里有没送审条目的事实或改口，在两份报告里各占的比例也加进这一项的门槛。"
    )]
    lines += ["", f"- 新出现的问题：{result['issues_new'] or '无'}", f"- 不再出现的问题：{result['issues_gone'] or '无'}", ""]
    return "\n".join(lines)


__all__ = [
    "CORRECTION_POINTS", "DETAILS_KEY", "KNOWN_LOOP_CAUSES", "PART_NOTES", "REGRESSION_DROP", "REPORT_FORMAT", "REPORT_JSON", "REPORT_MD", "SETTINGS_FILE", "WEIGHTS", "audit_summary", "plan_fingerprint_of", "simuser_of",
    "build", "compare", "comparison_markdown", "cost_and_time", "curves", "dead_hosts", "empty_room", "evaluation_settings",
    "failed_model_calls", "probe_summary", "product_issues", "read", "scores", "scores_without", "simuser_section", "to_markdown",
    "worst_cases", "write",
]
