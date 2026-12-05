"""One call that evaluates a run: white box, black box, judge tasks, optionally the model judge, the report.

Everything it writes goes into ``<run>/eval/``:

==================  ==========================================================
``tracks.json``     per fact, the memory entries that may hold it
``settings.json``   how this evaluation was made (with vectors or without)
``tasks.json``      the judge tasks
``verdicts.jsonl``  every judge's verdicts (appended to, never rewritten)
``judge_calls.jsonl``  the model judge's calls with tokens and cost
``whitebox.json``, ``blackbox.json``  the full results
``report.json``, ``report.md``        the report
``cache/``          vectors computed for the matcher
==================  ==========================================================

Evaluating again keeps the verdicts: the tasks of a run are built the same
way every time (same facts, same candidate keys), so a judge's earlier work
still fits. A report can be built again at any time, for instance after an
outside judge has handed in its verdicts over MCP.
"""
from __future__ import annotations

import asyncio
import json
import time
from collections import Counter
from pathlib import Path
from typing import Any, Callable

from tests.nekobox.evals import judge_model, report as report_module, tasks as tasks_module, whitebox
from tests.nekobox.evals.cleaning import scrub_deep


def evaluate_run(
    run_dir: Path, *, judge: judge_model.JudgeSettings | None = None, use_vectors: bool = True,
    report_judge: str | None = "auto", log: Callable[[str], None] = print,
) -> dict[str, Any]:
    """Evaluate a run and write everything. ``judge`` None: no model is called."""
    started = time.monotonic()
    directory = tasks_module.eval_dir(run_dir)
    directory.mkdir(parents=True, exist_ok=True)
    box = whitebox.evaluate(run_dir, use_vectors=use_vectors, cache_dir=directory / "cache")
    (directory / "tracks.json").write_bytes(json.dumps(scrub_deep(box.tracks_dict()), ensure_ascii=False, indent=1).encode("utf-8"))
    # Noted for whoever builds the report again later: it has to be made the same way.
    (directory / report_module.SETTINGS_FILE).write_bytes(json.dumps({"use_vectors": use_vectors}).encode("utf-8"))
    tasks = tasks_module.build(run_dir, box)
    tasks_module.write_tasks(run_dir, tasks)
    counts = Counter(task["kind"] for task in tasks)
    log(f"[nekobox eval] {run_dir.name}: {len(box.truth.facts)} facts against {len(box.days)} days; tasks {dict(counts)}")
    judged = None
    if judge is not None:
        judged = asyncio.run(judge_model.run(run_dir, judge, log=log))
        log(
            f"[nekobox eval] model judge {judged['judge']}: {judged['tasks_judged']} judged, {judged['tasks_failed']} failed, "
            f"${judged['cost_usd']:.2f}, {judged['real_seconds']:.0f} s" + (f"; stopped ({judged['stopped']})" if judged["stopped"] else "")
        )
    report = report_module.build(run_dir, box=box, judge=report_judge)
    files = report_module.write(run_dir, report)
    return {
        "run": run_dir.name, "eval_dir": str(directory), "tasks": dict(counts), "judge": judged,
        "judge_used": report["judge_used"], "scores": report["scores"], "report": files,
        "real_seconds": round(time.monotonic() - started, 1),
    }


def rebuild_report(run_dir: Path, *, judge: str | None = "auto", prefer: str | None = None) -> dict[str, Any]:
    """Build and write the report again from what is in the run's ``eval`` directory now.

    ``prefer`` names a judge to build it with if any of its verdicts still
    stand for the tasks as they are now; if none do, it is built with
    ``judge`` as if nobody had been preferred. A judge named in ``judge``
    itself is used whatever is left of its verdicts.
    """
    # The tasks first: a verdict counts for what its task shows, and a run that went on since
    # the last evaluation shows other things under the same task ids.
    box = whitebox.evaluate(
        run_dir, use_vectors=report_module.evaluation_settings(run_dir).get("use_vectors", True),
        cache_dir=tasks_module.eval_dir(run_dir) / "cache",
    )
    tasks = tasks_module.build(run_dir, box)
    tasks_module.write_tasks(run_dir, tasks)
    if prefer and tasks_module.standing(run_dir, tasks).get(prefer):
        judge = prefer
    report = report_module.build(run_dir, box=box, judge=judge)
    files = report_module.write(run_dir, report)
    return {"run": run_dir.name, "judge_used": report["judge_used"], "scores": report["scores"], "report": files}


__all__ = ["evaluate_run", "rebuild_report"]
