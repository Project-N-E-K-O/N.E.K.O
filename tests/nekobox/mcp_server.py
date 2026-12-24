"""nekobox over MCP: the runs of this machine, for an outside agent.

``python -m tests.nekobox mcp`` serves the tools below on stdio. They sit on
what a run already leaves behind (``record/``, ``snapshots/``, the stack's
logs) and on the two small ways of steering a run from outside
(:mod:`tests.nekobox.runctl`); the server keeps no state of its own and never
talks to a model.

What an agent can do:

- runs: ``list_runs``, ``start_run``, ``resume_run``, ``run_status``,
  ``pause_run``, ``continue_run``, ``stop_run``, ``run_summary``
- the conversation: ``list_sessions``, ``read_conversation``
- the standard answer: ``read_ledger``
- memory: ``list_snapshots``, ``list_snapshot_files``, ``read_snapshot_file``,
  ``diff_snapshots``
- the stack's model calls: ``list_model_calls``, ``read_model_call``
- background loops: ``loop_activity``
- ``search`` in conversation and memory
- ``add_finding`` / ``list_findings``: a place to write down what it found
- evaluation: ``evaluate_run`` (no model is called), ``read_report``,
  ``compare_runs``, ``list_scenarios``
- judging: ``list_judge_tasks``, ``read_judge_task``, ``submit_verdict``,
  ``judge_progress``, ``judge_agreement``. An agent that judges takes the same
  tasks the model judge takes and its verdicts go into the same file, under
  the name ``mcp:<its name>``; see :mod:`tests.nekobox.evals.tasks`.
- the simulated user's own judgements: ``read_simuser_notes`` (her notes as
  she wrote them and, for an evaluated run, as verdicts on the judge tasks;
  they are in no score, see :mod:`tests.nekobox.evals.simuser_side`)

Every answer passes through :func:`redact` before it leaves: the keys in the
local key file, and anything shaped like a provider key, are replaced. A
``run`` is always the name of a directory below the runs directory, and a
file is always a path inside one snapshot; neither can point anywhere else.

Written against the ``mcp`` package's 2.x API (``MCPServer``).
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Annotated, Any

import httpx2 as httpx
from pydantic import Field

from tests.nekobox import keys, loops, paths, records, runctl, snapshots
from tests.nekobox.evals import (
    blackbox, judge_model, memstore, pipeline, report as report_module, scenarios, simuser_side, tasks as judge_tasks,
)

SERVER_NAME = "nekobox"
INSTRUCTIONS = (
    "Read-only access to the records of nekobox runs (a simulated user talking to the real N.E.K.O stack for "
    "simulated days), plus starting, pausing and stopping runs and writing findings. Start with list_runs, then "
    "run_status or run_summary. Times are simulated time unless a field says real. Days are simulated days, "
    "counted from 1, rolling over at 04:00. To judge a run: evaluate_run once, then list_judge_tasks, "
    "read_judge_task for each task (it carries the instructions and the evidence), submit_verdict with the "
    "judged_as value the task came with; "
    "read_report with rebuild=true shows the scores with your verdicts in. "
    "The simulated user's own judgements are read with read_simuser_notes; they are compared with the judges, not scored."
)
#: Longest text one answer carries for a single field before it is cut, with a note saying so.
DEFAULT_MAX_CHARS = 20000
_KEY_SHAPED = keys.KEY_SHAPED
#: How long start_run waits for the run directory of what it launched. It answers as soon as the
#: directory is there, or the launched process has ended.
START_WAIT_SECONDS = 60.0
#: The marks left where a text was cut: by the stack when it recorded a call
#: (it does not know this machine's keys, so it cuts without looking), and by
#: this server. What stands right before one may be most of a key.
_CUT_MARKS = re.compile(r"(?:\.\.\.|…)<\d+ more chars>")
_SEVERITIES = ("note", "minor", "major", "critical")


#: Parameter types the tools share. At module level: the SDK resolves a tool's
#: annotations against the module, not against the function that defines it.
Run = Annotated[str, Field(description="Run directory name as list_runs gives it (an unambiguous start of it also works)")]
Day = Annotated[int, Field(description="Simulated day, counted from 1", ge=1)]


class NekoboxToolError(Exception):
    """Something the caller asked for cannot be done; the message is for the caller."""


def redact(value: Any) -> Any:
    """``value`` with every known or key-shaped secret replaced, at any depth.

    Every answer goes through this on its way out. A tool that cuts a text
    (a page of a file, a long field, a snippet) applies it to the whole text
    before cutting: a secret cut in two is two pieces neither of which is
    recognised any more, and the caller could put them together again.
    """
    if isinstance(value, str):
        return _KEY_SHAPED.sub("<redacted>", keys.scrub_cut_off(keys.scrub(value), _CUT_MARKS))
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, tuple):
        return [redact(item) for item in value]
    if isinstance(value, dict):
        return {str(key): redact(item) for key, item in value.items()}
    return value


def _cut(text: str, max_chars: int, *, offset: int = 0) -> dict[str, Any]:
    """A window of ``text`` and where the rest is."""
    max_chars = max(200, min(int(max_chars), 200_000))
    offset = max(0, int(offset))
    window = text[offset: offset + max_chars]
    return {
        "text": window,
        "offset": offset,
        "returned_chars": len(window),
        "total_chars": len(text),
        "more": offset + len(window) < len(text),
    }


def _shorten(value: Any, max_chars: int) -> Any:
    """Long strings inside a JSON-like value, cut with a note of how much is missing."""
    if isinstance(value, str):
        return value if len(value) <= max_chars else value[:max_chars] + f"…<{len(value) - max_chars} more chars>"
    if isinstance(value, list):
        return [_shorten(item, max_chars) for item in value]
    if isinstance(value, dict):
        return {key: _shorten(item, max_chars) for key, item in value.items()}
    return value


def _run(name: str) -> Path:
    try:
        return runctl.resolve_run_dir(name)
    except runctl.RunControlError as exc:
        raise NekoboxToolError(str(exc)) from exc


def _character(run_dir: Path) -> str:
    return str((records.run_config(run_dir).get("neko") or {}).get("character_name") or "")


def _snapshot_memory(run_dir: Path, day: int) -> Path:
    try:
        return records.memory_dir(run_dir, day=day, character_name=_character(run_dir))
    except records.RecordError as exc:
        raise NekoboxToolError(str(exc)) from exc


def _inside(base: Path, relative: str) -> Path:
    """``relative`` below ``base``, refused when it would leave it."""
    candidate = (base / relative).resolve()
    resolved_base = base.resolve()
    if candidate != resolved_base and resolved_base not in candidate.parents:
        raise NekoboxToolError(f"{relative!r} is outside the snapshot")
    return candidate


# ---------------------------------------------------------------- what the tools do


def list_runs_impl() -> dict[str, Any]:
    rows = []
    for run_dir in runctl.list_run_dirs():
        progress = runctl.read_progress(run_dir)
        rows.append({
            "run": run_dir.name,
            "state": progress.get("state"),
            "sim_time": progress.get("sim_time"),
            "sim_day": progress.get("sim_day"),
            "days": progress.get("days"),
            "sessions_done": progress.get("sessions_done"),
            "sessions_total": progress.get("sessions_total"),
            "days_snapshotted": snapshots.list_days(run_dir),
            "has_summary": progress.get("state") not in runctl.LIVE_STATES and _summary_path(run_dir).is_file(),
            "updated_at_real": progress.get("updated_at"),
        })
    return {"runs_directory": str(paths.runs_dir()), "count": len(rows), "runs": rows}


def start_run_impl(
    config: str, name: str | None, days: int | None, seed: int | None, route: str | None, proactive_cap: int | None,
) -> dict[str, Any]:
    if any(part in config for part in ("/", "\\", "..")):
        raise NekoboxToolError("config must be the name of a shipped configuration (one_day, eighteen_days)")
    if not (paths.RUN_CONFIGS_DIR / f"{config}.json").is_file():
        shipped = sorted(item.stem for item in paths.RUN_CONFIGS_DIR.glob("*.json"))
        raise NekoboxToolError(f"no shipped configuration named {config!r}; there are: {shipped}")
    arguments = ["run", "--config", config]
    run_name = name or config
    if name is not None:
        arguments += ["--name", name]
    for flag, value in (("--days", days), ("--seed", seed), ("--route", route), ("--proactive-cap", proactive_cap)):
        if value is not None:
            arguments += [flag, str(value)]
    before = {item.name for item in runctl.list_run_dirs()}
    launched = runctl.spawn(arguments, log_name=f"run-{run_name}")
    token = str(launched.pop("launch", "") or "")
    run_dir = ""
    ended = False
    deadline = time.monotonic() + START_WAIT_SECONDS
    while not run_dir:
        time.sleep(0.5)
        # Asked before the directories are looked at: a process that made its directory and ended in
        # the same half second is still found.
        ended = runctl.gone(launched["pid"])
        last_look = ended or time.monotonic() >= deadline
        # The directory of this launch is the one that carries its token. Told by its name, it could
        # be that of another run started in the same moment under a like name; told by the process
        # id, it is not found at all where python.exe is a redirector (a virtual environment on Windows).
        for item in runctl.list_run_dirs():
            if token and item.name not in before and runctl.launch_of(item) == token:
                run_dir = item.name
                break
        if last_look:
            break
    why = "the process has ended" if ended else f"within {START_WAIT_SECONDS:.0f} s"
    return {
        **launched,
        "run": run_dir or None,
        "note": "the run is its own process; follow it with run_status" if run_dir
        else f"no run directory appeared ({why}); read the log file for the reason",
    }


def resume_run_impl(run: str) -> dict[str, Any]:
    run_dir = _run(run)
    if runctl.orchestrator_at_work(run_dir):
        state = runctl.read_progress(run_dir).get("state")
        raise NekoboxToolError(f"run {run_dir.name} is still going (state {state}); stop it first")
    if snapshots.latest_resumable(run_dir) is None:
        raise NekoboxToolError(f"run {run_dir.name} has no end-of-day snapshot to resume from")
    return {**runctl.spawn(["resume", "--run", run_dir.name], log_name=f"resume-{run_dir.name}"), "run": run_dir.name}


def run_status_impl(run: str) -> dict[str, Any]:
    run_dir = _run(run)
    progress = runctl.read_progress(run_dir)
    live: dict[str, Any] | None = None
    port = progress.get("control_port")
    if progress.get("state") in runctl.LIVE_STATES and progress.get("application_running") and port:
        try:
            with httpx.Client(timeout=2.0, trust_env=False) as client:
                state = client.get(f"http://127.0.0.1:{int(port)}/nekobox/state").json()
            live = {
                "sim_now": state["clock"]["sim_now"],
                "busy": state.get("busy") or "",
                "requests_in_flight": len(state.get("inflight") or []),
                "boot": state.get("boot"),
            }
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            live = None
    return {**progress, "run": run_dir.name, "live": live, "days_with_snapshot": snapshots.list_days(run_dir)}


def flag_impl(run: str, flag: str, on: bool, note: str) -> dict[str, Any]:
    run_dir = _run(run)
    if on:
        runctl.set_flag(run_dir, flag, note=note)
    else:
        runctl.clear_flag(run_dir, flag)
    progress = runctl.read_progress(run_dir)
    return {"run": run_dir.name, "flags": progress.get("flags"), "state": progress.get("state")}


def _summary_path(run_dir: Path) -> Path:
    return run_dir / "record" / "summary.json"


def _final_summary(run_dir: Path) -> dict[str, Any] | None:
    """The summary of a run that has ended; None while the run is under way.

    A run that was stopped wrote a summary. Taken up again it is under way
    once more, and a summary found then says how the earlier leg ended, not
    what this run came to.
    """
    if runctl.read_progress(run_dir).get("state") in runctl.LIVE_STATES:
        return None
    try:
        return records.read_json(_summary_path(run_dir))
    except records.RecordError:
        return None


def run_summary_impl(run: str) -> dict[str, Any]:
    run_dir = _run(run)
    summary = _final_summary(run_dir)
    if summary is None:
        # A run that is still going has no summary yet; its days can be read all the same.
        config = records.run_config(run_dir)
        return {
            "run": run_dir.name,
            "finished": False,
            "by_day": records.daily_table(run_dir, start=records.run_start(run_dir), days=int(config.get("days") or 1)),
        }
    keep = (
        "name", "failure", "stopped_on_request", "sim_start", "sim_end", "days", "days_snapshotted", "free_route",
        "content_region", "real_seconds", "real_seconds_by_part", "plan", "counts", "simuser", "ledger", "by_day",
        "loops_by_day", "memory_evidence", "pictures", "speech", "warnings",
    )
    out = {key: summary.get(key) for key in keep}
    out["run"] = run_dir.name
    out["finished"] = True
    out["neko_tokens_by_call_type"] = (summary.get("neko_tokens") or {}).get("by_call_type")
    out["neko_calls_by_status"] = (summary.get("neko_calls") or {}).get("by_status")
    real_data = summary.get("real_data") or {}
    out["real_data"] = {key: real_data.get(key) for key in ("clean", "complete", "total_changes", "files_before", "files_after")}
    evidence = summary.get("prompt_evidence") or {}
    out["window_titles_not_from_library"] = evidence.get("window_titles_not_from_library")
    return out


def list_snapshots_impl(run: str) -> dict[str, Any]:
    run_dir = _run(run)
    rows = []
    for day in snapshots.list_days(run_dir):
        meta = snapshots.read_meta(run_dir, day)
        rows.append({key: meta.get(key) for key in ("day", "sim_time", "stack_running", "counts", "changes", "against_day", "resumable")})
    return {"run": run_dir.name, "count": len(rows), "snapshots": rows}


def list_snapshot_files_impl(run: str, day: int) -> dict[str, Any]:
    run_dir = _run(run)
    directory = _snapshot_memory(run_dir, day)
    files = [
        {"path": path.relative_to(directory).as_posix(), "bytes": path.stat().st_size}
        for path in sorted(directory.rglob("*")) if path.is_file()
    ]
    return {"run": run_dir.name, "day": day, "character": directory.name, "count": len(files), "files": files}


def _read_sqlite(path: Path, table: str | None, limit: int) -> dict[str, Any]:
    # as_uri, for the same reason as in the snapshots: a "#" or "%" in the path is part of the path.
    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        tables = [row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        if table is None:
            return {
                "kind": "sqlite",
                "tables": [
                    {"table": name, "rows": connection.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]}
                    for name in tables
                ],
                "note": "pass table= to read rows of one table",
            }
        if table not in tables:
            raise NekoboxToolError(f"no table {table!r}; tables: {tables}")
        cursor = connection.execute(f'SELECT * FROM "{table}" LIMIT ?', (max(1, min(limit, 500)),))
        columns = [item[0] for item in cursor.description]
        rows = [
            {column: (value if not isinstance(value, bytes) else f"<{len(value)} bytes>") for column, value in zip(columns, row)}
            for row in cursor.fetchall()
        ]
        return {"kind": "sqlite", "table": table, "columns": columns, "returned": len(rows), "rows": rows}
    finally:
        connection.close()


def read_snapshot_file_impl(
    run: str, day: int, path: str, offset: int, max_chars: int, table: str | None, limit: int, include_vectors: bool = False,
) -> dict[str, Any]:
    run_dir = _run(run)
    directory = _snapshot_memory(run_dir, day)
    target = _inside(directory, path)
    if not target.is_file():
        raise NekoboxToolError(f"no file {path!r} in the snapshot of day {day}; see list_snapshot_files")
    head = {"run": run_dir.name, "day": day, "path": path, "bytes": target.stat().st_size}
    if target.suffix in (".db", ".sqlite3", ".sqlite"):
        return {**head, **_read_sqlite(target, table, limit)}
    raw = target.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return {**head, "kind": "binary", "note": "not text; only its size is given"}
    vectors_left_out = False
    if not include_vectors and target.suffix == ".json":
        # A stored vector is some seven hundred characters of base64 per entry and says nothing to a
        # reader; a memory file is mostly vectors. Left out, with a note of its size where each was.
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = None
        if parsed is not None:
            stripped = memstore.strip_vectors(parsed)
            if stripped != parsed:
                text = json.dumps(stripped, ensure_ascii=False, indent=1)
                vectors_left_out = True
    # Redacted whole, then paged: the offsets are positions in the text as it is shown.
    return {**head, "kind": "text", "vectors_left_out": vectors_left_out, **_cut(redact(text), max_chars, offset=offset)}


def diff_snapshots_impl(run: str, day_a: int, day_b: int, collection: str | None) -> dict[str, Any]:
    run_dir = _run(run)
    days = snapshots.list_days(run_dir)
    if day_b not in days or (day_a != 0 and day_a not in days):
        raise NekoboxToolError(f"days with a snapshot: {days} (day_a may be 0 for 'nothing yet')")
    before = snapshots.read_index(run_dir, day_a) if day_a else None
    diff = snapshots.diff_indexes(before, snapshots.read_index(run_dir, day_b))
    if collection is not None:
        diff["collections"] = {name: row for name, row in diff["collections"].items() if name == collection or name.startswith(collection + "/")}
    for row in diff["collections"].values():
        row["changed_ids"] = row["changed_ids"][:200]
    return {"run": run_dir.name, "from_day": day_a, "to_day": day_b, **diff}


def read_model_call_impl(run: str, seq: int, max_chars: int) -> dict[str, Any]:
    run_dir = _run(run)
    try:
        call = records.read_llm_call(run_dir, seq)
    except (records.RecordError, OSError, ValueError) as exc:
        raise NekoboxToolError(str(exc)) from exc
    return {"run": run_dir.name, **_shorten(redact(call), max(500, min(max_chars, 200_000)))}


def loop_activity_impl(run: str, loop: str | None) -> dict[str, Any]:
    run_dir = _run(run)
    start = records.run_start(run_dir)
    by_day = records.loop_activity_by_day(run_dir, start=start)
    known = {spec.name: spec for spec in loops.BACKGROUND_LOOPS}
    if loop is not None and loop not in known:
        raise NekoboxToolError(f"no loop named {loop!r}; known: {sorted(known)}")
    summary = _final_summary(run_dir) or {}
    wakes: dict[str, Any] = {row["loop"]: row for row in summary.get("loops") or []}
    rows = []
    for name, spec in known.items():
        if loop is not None and name != loop:
            continue
        row = wakes.get(name) or {}
        item = {
            "loop": name,
            "note": spec.note,
            "work_lines_by_day": by_day.get(name, {}),
            "days_with_work": sorted(int(day) for day in by_day.get(name, {})),
            "wake_ups": row.get("wake_ups"),
            "first_wake": row.get("first_wake"),
            "last_wake": row.get("last_wake"),
        }
        if loop is not None:
            hits = loops.scan_logs(run_dir / "root" / "logs", {name: spec.work_patterns})
            item["work_times"] = hits.get(name, [])[:400]
        rows.append(item)
    return {
        "run": run_dir.name,
        "note": "work is counted from the line each loop logs when it does something; wake-ups come from the "
                "run's summary and are absent while the run is still going",
        "loops": rows,
    }


def add_finding_impl(run: str, title: str, detail: str, severity: str, day: int | None, evidence: list[str] | None) -> dict[str, Any]:
    run_dir = _run(run)
    if severity not in _SEVERITIES:
        raise NekoboxToolError(f"severity must be one of {_SEVERITIES}")
    if not title.strip() or not detail.strip():
        raise NekoboxToolError("a finding needs a title and a detail")
    return records.add_finding(
        run_dir,
        redact({"title": title.strip(), "detail": detail.strip(), "severity": severity, "day": day, "evidence": list(evidence or [])}),
    )


# ---------------------------------------------------------- evaluation and judging


def evaluate_run_impl(run: str) -> dict[str, Any]:
    run_dir = _run(run)
    if not snapshots.list_days(run_dir):
        raise NekoboxToolError(f"run {run_dir.name} has no end-of-day snapshot to evaluate against")
    return pipeline.evaluate_run(run_dir, judge=None, log=lambda _line: None)


def list_judge_tasks_impl(run: str, kind: str | None, judge: str | None, only_open: bool, offset: int, limit: int) -> dict[str, Any]:
    run_dir = _run(run)
    if kind is not None and kind not in judge_tasks.KINDS:
        raise NekoboxToolError(f"kind must be one of {list(judge_tasks.KINDS)}")
    name = judge_tasks.judge_name("mcp", judge) if judge else None
    stored = judge_tasks.verdicts(run_dir)
    rows = []
    for task in judge_tasks.read_tasks(run_dir):
        if kind is not None and task["kind"] != kind:
            continue
        # A verdict for candidates the task no longer has in full does not close it.
        judged_by = sorted(
            who for (task_id, who), row in stored.items() if task_id == task["task_id"] and judge_tasks.covers(task, row)
        )
        if only_open and name is not None and name in judged_by:
            continue
        rows.append({"task_id": task["task_id"], "kind": task["kind"], "day": task.get("day"), "title": task.get("title"), "judged_by": judged_by})
    page = rows[max(0, offset): max(0, offset) + max(1, limit)]
    return {"run": run_dir.name, "total": len(rows), "offset": offset, "returned": len(page), "tasks": page}


def read_judge_task_impl(run: str, task_id: str, max_chars: int) -> dict[str, Any]:
    run_dir = _run(run)
    task = judge_tasks.task_by_id(run_dir, task_id)
    how = {
        "memory_presence": 'submit_verdict(labels={"<candidate key>": "<label>", ...}, rationale=...): one label for every candidate',
        "correction_state": 'submit_verdict(labels={"<candidate key>": "<label>", ...}, rationale=...): one label for every candidate',
        "conversation_audit": 'submit_verdict(items=[{"seq": n, "verdict": "...", "fact_id": "...", "note": "..."}], rationale=...): only NEKO\'s messages that show memory at work; an empty list when none does',
        "probe_answer": 'submit_verdict(verdict="...", rationale=...)',
    }[task["kind"]] + "; always with judged_as as given here"
    return {
        # Cleaned before it is cut: of a key cut short, a few characters would be left that nothing recognises.
        "run": run_dir.name, **_shorten(redact(task), max(500, min(max_chars, 200_000))),
        # The same instructions the model judge is given, so that two judges answer the same question.
        "instructions": judge_model.PROMPTS[task["kind"]], "how_to_submit": how,
        # Handed back with the verdict: a task that was built again in between shows other things.
        "judged_as": judge_tasks.fingerprint(task),
    }


def submit_verdict_impl(
    run: str, task_id: str, judge: str, judged_as: str, labels: dict[str, str] | None, items: list[dict[str, Any]] | None,
    verdict: str | None, rationale: str,
) -> dict[str, Any]:
    run_dir = _run(run)
    payload: dict[str, Any] = {"rationale": rationale}
    if labels is not None:
        payload["labels"] = labels
    if items is not None:
        payload["items"] = items
    if verdict is not None:
        payload["verdict"] = verdict
    row = judge_tasks.submit_verdict(run_dir, task_id, judge_tasks.judge_name("mcp", judge), redact(payload), judged_as=judged_as)
    return {"run": run_dir.name, "stored": row}


def read_simuser_notes_impl(run: str, day: int | None, session_id: str | None, as_verdicts: bool) -> dict[str, Any]:
    run_dir = _run(run)
    notes = simuser_side.load_notes(run_dir)
    shown = [
        note for note in notes
        if (day is None or note.get("sim_day") == day) and (session_id is None or note.get("session_id") == session_id)
    ]
    curve = simuser_side.come_back_curve(run_dir)
    out: dict[str, Any] = {
        "run": run_dir.name, "in_scores": False, "count": len(shown), "notes": shown,
        "by_item": simuser_side.notes_by_item(shown),
        "come_back": {key: value for key, value in curve.items() if key not in ("moments_list", "grid")},
    }
    if not as_verdicts:
        return out
    try:
        tasks = judge_tasks.read_tasks(run_dir)
    except judge_tasks.TaskError:
        out["verdicts_note"] = "the run has no judge tasks yet; call evaluate_run first"
        return out
    messages = blackbox.load_messages(run_dir)
    seen = simuser_side.seen_messages(run_dir)
    her = simuser_side.her_verdicts(run_dir, tasks, messages, notes, seen=seen)
    wanted = {note["note"] for note in shown}
    out.update({
        "judge": her["judge"],
        # The day and session narrow the notes listed; a verdict is worked out from all her notes on its task.
        "verdicts_from": "all her notes of the run (each row lists the notes it rests on)",
        "verdicts": [
            row for row in her["verdicts"]
            if any(her["placed"].get(number) == row["task_id"] for number in wanted)
        ],
        "unplaced": [row for row in her["unplaced"] if row["note"] in wanted],
        # Against every judge that has handed verdicts in, over the whole run: where they differ, and why.
        "agreement": [
            simuser_side.agreement_with(her, run_dir, tasks, messages, judge, notes, seen=seen)
            for judge in sorted(judge_tasks.judges(run_dir)) if not judge.startswith(f"{simuser_side.JUDGE_PREFIX}:")
        ],
        "agreement_scope": "the whole run, whatever day or session the notes are narrowed to",
    })
    return out


def read_report_impl(run: str, rebuild: bool, judge: str | None, form: str, max_chars: int, offset: int) -> dict[str, Any]:
    run_dir = _run(run)
    if form not in ("json", "markdown"):
        raise NekoboxToolError("form must be 'json' or 'markdown'")
    if rebuild:
        # An agent gives the name it judged under; verdicts are filed as mcp:<name>.
        wanted = judge or "auto"
        if wanted != "auto" and ":" not in wanted:
            wanted = judge_tasks.judge_name("mcp", wanted)
        pipeline.rebuild_report(run_dir, judge=wanted)
    if form == "markdown":
        path = judge_tasks.eval_dir(run_dir) / report_module.REPORT_MD
        if not path.is_file():
            raise NekoboxToolError(f"run {run_dir.name} has no report yet; call evaluate_run first")
        return {"run": run_dir.name, **_cut(redact(path.read_bytes().decode("utf-8")), max_chars, offset=offset)}
    return {"run": run_dir.name, "report": _shorten(redact(report_module.read(run_dir)), 4000)}


def compare_runs_impl(run: str, baseline: str) -> dict[str, Any]:
    new, old = _run(run), _run(baseline)
    return report_module.compare(report_module.read(new), report_module.read(old))


# ------------------------------------------------------------------------ server


def build_server() -> Any:
    """The MCP server with every tool registered. Imports the ``mcp`` package here, not at module import."""
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
    from mcp.types import ToolAnnotations

    keys.remember_file_secrets()
    # WARNING: at INFO the SDK logs a line per request, and HTTP libraries one per call.
    server = MCPServer(SERVER_NAME, instructions=INSTRUCTIONS, version="2", log_level="WARNING")
    read_only = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
    changes_runs = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=True)
    writes_notes = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)

    def answer(function, *args: Any) -> dict[str, Any]:
        try:
            return redact(function(*args))
        except (
            NekoboxToolError, records.RecordError, snapshots.SnapshotError, runctl.RunControlError,
            judge_tasks.TaskError, scenarios.ScenarioError,
        ) as exc:
            raise ToolError(redact(str(exc))) from exc

    @server.tool(annotations=read_only)
    def list_runs() -> dict[str, Any]:
        """List every run on this machine with its state and how far it got."""
        return answer(list_runs_impl)

    @server.tool(annotations=changes_runs)
    def start_run(
        config: Annotated[str, Field(description="A shipped configuration: one_day or eighteen_days")] = "one_day",
        name: Annotated[str | None, Field(description="Run name; default is the configuration's name")] = None,
        days: Annotated[int | None, Field(description="Override the number of simulated days", ge=1)] = None,
        seed: Annotated[int | None, Field(description="Override the random seed")] = None,
        route: Annotated[str | None, Field(description="Free tier entry: auto, mainland or overseas")] = None,
        proactive_cap: Annotated[int | None, Field(description="Cap on proactive requests per idle window; 0 for none", ge=0)] = None,
    ) -> dict[str, Any]:
        """Start a new run as a process of its own. It calls real models and takes minutes to hours."""
        return answer(start_run_impl, config, name, days, seed, route, proactive_cap)

    @server.tool(annotations=changes_runs)
    def resume_run(run: Run) -> dict[str, Any]:
        """Go on with a stopped or dead run from its latest end-of-day snapshot."""
        return answer(resume_run_impl, run)

    @server.tool(annotations=read_only)
    def run_status(run: Run) -> dict[str, Any]:
        """Where a run is: state, simulated time and day, sessions done, whether the application is running."""
        return answer(run_status_impl, run)

    @server.tool(annotations=changes_runs)
    def pause_run(run: Run) -> dict[str, Any]:
        """Make a run wait at its next safe point. The stack stays up, so simulated time goes on at real speed."""
        return answer(flag_impl, run, "pause", True, "mcp")

    @server.tool(annotations=changes_runs)
    def continue_run(run: Run) -> dict[str, Any]:
        """Let a paused run go on."""
        return answer(flag_impl, run, "pause", False, "mcp")

    @server.tool(annotations=changes_runs)
    def stop_run(run: Run) -> dict[str, Any]:
        """Make a run wind down at its next safe point and write its summary. It can be resumed later."""
        return answer(flag_impl, run, "stop", True, "mcp")

    @server.tool(annotations=read_only)
    def run_summary(run: Run) -> dict[str, Any]:
        """The run's summary: counts, the per-day table, memory growth, which loops worked on which days."""
        return answer(run_summary_impl, run)

    @server.tool(annotations=read_only)
    def list_sessions(run: Run, day: Annotated[int | None, Field(description="Only sessions of this simulated day", ge=1)] = None) -> dict[str, Any]:
        """Every session that started: when, how many messages, how its window closed."""
        def impl() -> dict[str, Any]:
            run_dir = _run(run)
            rows = [row for row in records.sessions(run_dir) if day is None or row.get("day") == day]
            return {"run": run_dir.name, "count": len(rows), "sessions": rows}
        return answer(impl)

    @server.tool(annotations=read_only)
    def read_conversation(
        run: Run,
        day: Annotated[int | None, Field(description="Only this simulated day", ge=1)] = None,
        session_id: Annotated[str | None, Field(description="Only this session, e.g. d03-evening")] = None,
        offset: Annotated[int, Field(ge=0)] = 0,
        limit: Annotated[int, Field(ge=1, le=500)] = 100,
    ) -> dict[str, Any]:
        """Messages of both sides in order, with simulated time, kind (reply, greeting, proactive ...) and any picture sent."""
        def impl() -> dict[str, Any]:
            run_dir = _run(run)
            return {"run": run_dir.name, **records.conversation(run_dir, day=day, session_id=session_id, offset=offset, limit=limit)}
        return answer(impl)

    @server.tool(annotations=read_only)
    def read_ledger(
        run: Run,
        view: Annotated[str, Field(description="entries: every disclosure; truth: one row per fact with what superseded it; images: pictures she sent and what they show")] = "truth",
        day: Annotated[int | None, Field(description="Only disclosures of this simulated day (entries and images)", ge=1)] = None,
    ) -> dict[str, Any]:
        """The truth ledger: what the simulated user really told NEKO. The standard answer for memory checks."""
        def impl() -> dict[str, Any]:
            run_dir = _run(run)
            if view == "truth":
                rows = records.ledger_truth(run_dir)
            elif view == "entries":
                rows = records.ledger(run_dir, day=day)
            elif view == "images":
                rows = records.ledger(run_dir, day=day, source="image")
            else:
                raise NekoboxToolError("view must be 'truth', 'entries' or 'images'")
            return {"run": run_dir.name, "view": view, "count": len(rows), "rows": rows}
        return answer(impl)

    @server.tool(annotations=read_only)
    def list_snapshots(run: Run) -> dict[str, Any]:
        """The end-of-day memory snapshots: entry counts and what changed against the day before."""
        return answer(list_snapshots_impl, run)

    @server.tool(annotations=read_only)
    def list_snapshot_files(run: Run, day: Day) -> dict[str, Any]:
        """The files of the character's memory directory as it was at the end of a simulated day."""
        return answer(list_snapshot_files_impl, run, day)

    @server.tool(annotations=read_only)
    def read_snapshot_file(
        run: Run,
        day: Day,
        path: Annotated[str, Field(description="Path as list_snapshot_files gives it, e.g. facts.json")],
        offset: Annotated[int, Field(description="Character offset for text files", ge=0)] = 0,
        max_chars: Annotated[int, Field(ge=200, le=200000)] = DEFAULT_MAX_CHARS,
        table: Annotated[str | None, Field(description="For a database file: the table to read rows of")] = None,
        limit: Annotated[int, Field(description="For a database table: most rows to return", ge=1, le=500)] = 50,
        include_vectors: Annotated[bool, Field(description="Keep the stored embedding of every entry (about 700 characters each); left out by default")] = False,
    ) -> dict[str, Any]:
        """One memory file of a day's snapshot. Text comes in windows; a database lists its tables or the rows of one."""
        return answer(read_snapshot_file_impl, run, day, path, offset, max_chars, table, limit, include_vectors)

    @server.tool(annotations=read_only)
    def diff_snapshots(
        run: Run,
        day_a: Annotated[int, Field(description="The earlier day; 0 compares against an empty memory", ge=0)],
        day_b: Day,
        collection: Annotated[str | None, Field(description="Only this collection, e.g. facts, reflections, persona")] = None,
    ) -> dict[str, Any]:
        """What changed in memory between two days: entries added, removed and reworded per collection, files changed."""
        return answer(diff_snapshots_impl, run, day_a, day_b, collection)

    @server.tool(annotations=read_only)
    def list_model_calls(
        run: Run,
        call_type: Annotated[str | None, Field(description="The product's call type, e.g. conversation, proactive, memory_fact_extraction")] = None,
        day: Annotated[int | None, Field(description="Only calls of this simulated day", ge=1)] = None,
        since: Annotated[str | None, Field(description="Simulated time, ISO, e.g. 2027-03-03T20:00:00")] = None,
        until: Annotated[str | None, Field(description="Simulated time, ISO")] = None,
        model: Annotated[str | None, Field(description="Model name as the stack sent it, e.g. free-model")] = None,
        only_failed: Annotated[bool, Field(description="Only calls that failed: not 200, no answer, or an error from the provider inside a 200 reply")] = False,
        offset: Annotated[int, Field(ge=0)] = 0,
        limit: Annotated[int, Field(ge=1, le=500)] = 50,
    ) -> dict[str, Any]:
        """The stack's model calls: number, simulated time, call type, model, status, sizes. Use read_model_call for one."""
        def impl() -> dict[str, Any]:
            run_dir = _run(run)
            return {"run": run_dir.name, **records.llm_calls(
                run_dir, call_type=call_type, day=day, since=since, until=until, model=model,
                only_failed=only_failed, offset=offset, limit=limit,
            )}
        return answer(impl)

    @server.tool(annotations=read_only)
    def read_model_call(
        run: Run,
        seq: Annotated[int, Field(description="The call's number from list_model_calls", ge=1)],
        max_chars: Annotated[int, Field(description="Longest single text field before it is cut", ge=500, le=200000)] = DEFAULT_MAX_CHARS,
    ) -> dict[str, Any]:
        """One model call in full: the prompt messages the stack sent and the reply it got."""
        return answer(read_model_call_impl, run, seq, max_chars)

    @server.tool(annotations=read_only)
    def loop_activity(
        run: Run,
        loop: Annotated[str | None, Field(description="One loop, e.g. reflection_synthesis; then its work times are listed")] = None,
    ) -> dict[str, Any]:
        """The memory server's background loops: on which simulated days each one did work, and how often it woke."""
        return answer(loop_activity_impl, run, loop)

    @server.tool(annotations=read_only)
    def search(
        run: Run,
        query: Annotated[str, Field(description="Text to find; case-insensitive substring")],
        scope: Annotated[str, Field(description="conversation, memory or all")] = "all",
        day: Annotated[int | None, Field(description="Conversation of this day, memory as of this day's snapshot", ge=1)] = None,
        limit: Annotated[int, Field(ge=1, le=200)] = 40,
    ) -> dict[str, Any]:
        """Find text in what was said and in what memory holds."""
        def impl() -> dict[str, Any]:
            run_dir = _run(run)
            return {"run": run_dir.name, **records.search(run_dir, query, scope=scope, day=day, limit=limit, clean=redact)}
        return answer(impl)

    @server.tool(annotations=writes_notes)
    def add_finding(
        run: Run,
        title: Annotated[str, Field(description="One line saying what is wrong or notable")],
        detail: Annotated[str, Field(description="What was seen, where, and why it matters")],
        severity: Annotated[str, Field(description="note, minor, major or critical")] = "note",
        day: Annotated[int | None, Field(description="The simulated day it belongs to", ge=1)] = None,
        evidence: Annotated[list[str] | None, Field(description="Pointers: conversation seq numbers, model call numbers, memory entry ids, file paths")] = None,
    ) -> dict[str, Any]:
        """Write one finding into the run's findings file, for whoever sorts the problems later."""
        return answer(add_finding_impl, run, title, detail, severity, day, evidence)

    @server.tool(annotations=read_only)
    def list_findings(run: Run) -> dict[str, Any]:
        """The findings written into a run so far."""
        def impl() -> dict[str, Any]:
            run_dir = _run(run)
            rows = records.findings(run_dir)
            return {"run": run_dir.name, "count": len(rows), "findings": rows}
        return answer(impl)

    @server.tool(annotations=writes_notes)
    def evaluate_run(run: Run) -> dict[str, Any]:
        """Evaluate a run without calling a model: scores, judge tasks and the report, written into the run's eval directory.

        Takes up to a few minutes the first time. Verdicts handed in earlier are kept.
        """
        return answer(evaluate_run_impl, run)

    @server.tool(annotations=read_only)
    def list_judge_tasks(
        run: Run,
        kind: Annotated[str | None, Field(description="memory_presence, correction_state, conversation_audit or probe_answer")] = None,
        judge: Annotated[str | None, Field(description="Your judge name; with only_open, tasks you have judged are left out")] = None,
        only_open: Annotated[bool, Field(description="Leave out the tasks the named judge has a verdict for")] = True,
        offset: Annotated[int, Field(ge=0)] = 0,
        limit: Annotated[int, Field(ge=1, le=500)] = 100,
    ) -> dict[str, Any]:
        """The judge tasks of an evaluated run, with who has judged each."""
        return answer(list_judge_tasks_impl, run, kind, judge, only_open, offset, limit)

    @server.tool(annotations=read_only)
    def read_judge_task(
        run: Run,
        task_id: Annotated[str, Field(description="As list_judge_tasks gives it, e.g. mem-d03-sister-2 or conv-d05-evening")],
        max_chars: Annotated[int, Field(description="Longest single text field before it is cut", ge=500, le=200000)] = DEFAULT_MAX_CHARS,
    ) -> dict[str, Any]:
        """One judge task: the instructions, the materials to judge on, the labels allowed, and how to hand the verdict in."""
        return answer(read_judge_task_impl, run, task_id, max_chars)

    @server.tool(annotations=writes_notes)
    def submit_verdict(
        run: Run,
        task_id: Annotated[str, Field(description="The task this verdict is for")],
        judge: Annotated[str, Field(description="Your name as a judge (letters, digits, '-', '_', '.'); stored as mcp:<name>")],
        judged_as: Annotated[str, Field(description="The judged_as value read_judge_task gave with this task; a verdict on a task that has changed since is refused")],
        labels: Annotated[dict[str, str] | None, Field(description="memory_presence and correction_state: candidate key -> label, one for every candidate")] = None,
        items: Annotated[list[dict[str, Any]] | None, Field(description="conversation_audit: [{seq, verdict, fact_id?, note?}] for NEKO's messages that show memory at work")] = None,
        verdict: Annotated[str | None, Field(description="probe_answer: correct, partial, wrong or dodged")] = None,
        rationale: Annotated[str, Field(description="A sentence or two on what the verdict rests on")] = "",
    ) -> dict[str, Any]:
        """Hand in a verdict. It is checked against its task and stored where the model judge's verdicts are; a second one for the same task replaces your first."""
        return answer(submit_verdict_impl, run, task_id, judge, judged_as, labels, items, verdict, rationale)

    @server.tool(annotations=read_only)
    def judge_progress(run: Run) -> dict[str, Any]:
        """How many judge tasks a run has of each kind, and how many each judge has done."""
        return answer(lambda: judge_tasks.progress(_run(run)))

    @server.tool(annotations=read_only)
    def judge_agreement(
        run: Run,
        judge_a: Annotated[str, Field(description="A judge as judge_progress names it, e.g. model:gpt-6.2-sol")],
        judge_b: Annotated[str, Field(description="The other judge, e.g. mcp:claude")],
    ) -> dict[str, Any]:
        """How far two judges agree on the tasks both have judged: share of equal labels and Cohen's kappa per kind of task."""
        return answer(lambda: judge_tasks.agreement(_run(run), judge_a, judge_b))

    @server.tool(annotations=writes_notes)
    def read_report(
        run: Run,
        rebuild: Annotated[bool, Field(description="Build the report again first, e.g. after handing in verdicts")] = False,
        judge: Annotated[str | None, Field(description="With rebuild: whose verdicts the scores use; default the model judge, else whoever judged most")] = None,
        form: Annotated[str, Field(description="json or markdown")] = "json",
        max_chars: Annotated[int, Field(ge=200, le=200000)] = DEFAULT_MAX_CHARS,
        offset: Annotated[int, Field(description="Character offset, for the markdown form", ge=0)] = 0,
    ) -> dict[str, Any]:
        """The evaluation report of a run: scores, day-by-day numbers, worst cases with evidence pointers, cost, product problems."""
        return answer(read_report_impl, run, rebuild, judge, form, max_chars, offset)

    @server.tool(annotations=read_only)
    def read_simuser_notes(
        run: Run,
        day: Annotated[int | None, Field(description="Only notes of this simulated day", ge=1)] = None,
        session_id: Annotated[str | None, Field(description="Only notes of this session, e.g. d03-evening")] = None,
        as_verdicts: Annotated[bool, Field(description="Also give them as verdicts on the run's judge tasks (needs evaluate_run first)")] = True,
    ) -> dict[str, Any]:
        """The simulated user's own judgements (items R1 to R8), as she wrote them and as verdicts on the judge tasks.

        They are kept out of every score (judge name simuser:<model>). With as_verdicts, also how far they
        agree with every judge that has handed verdicts in, and why they differ where they do.
        Also: how much she wanted to open the app again each time she left (1 to 5), by day and time of day.
        """
        return answer(read_simuser_notes_impl, run, day, session_id, as_verdicts)

    @server.tool(annotations=read_only)
    def compare_runs(
        run: Run,
        baseline: Annotated[str, Field(description="The run to compare against; both must have a report")],
    ) -> dict[str, Any]:
        """Two reports side by side: what changed against the baseline and which parts of the score fell."""
        return answer(compare_runs_impl, run, baseline)

    @server.tool(annotations=read_only)
    def list_scenarios() -> dict[str, Any]:
        """The named benchmark scenarios shipped with nekobox: what each one tests, how long it runs."""
        return answer(lambda: {"scenarios": scenarios.describe_all()})

    return server


TOOL_NAMES = (
    "list_runs", "start_run", "resume_run", "run_status", "pause_run", "continue_run", "stop_run", "run_summary",
    "list_sessions", "read_conversation", "read_ledger", "list_snapshots", "list_snapshot_files",
    "read_snapshot_file", "diff_snapshots", "list_model_calls", "read_model_call", "loop_activity", "search",
    "add_finding", "list_findings",
    "evaluate_run", "list_judge_tasks", "read_judge_task", "submit_verdict", "judge_progress", "judge_agreement",
    "read_report", "read_simuser_notes", "compare_runs", "list_scenarios",
)


def main() -> None:
    """Serve on stdio until the client closes it. Standard output belongs to the protocol."""
    build_server().run()


if __name__ == "__main__":
    main()


__all__ = ["INSTRUCTIONS", "NekoboxToolError", "SERVER_NAME", "TOOL_NAMES", "build_server", "main", "redact"]
