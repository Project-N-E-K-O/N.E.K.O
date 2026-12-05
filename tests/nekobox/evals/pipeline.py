"""One call that evaluates a run: white box, black box, judge tasks, optionally the model judge, the report.

Everything it writes goes into ``<run>/eval/``:

==================  ==========================================================
``tracks.json``     per fact, the memory entries that may hold it
``settings.json``   how this evaluation was made (with vectors or without)
``tasks.json``      the judge tasks
``verdicts.jsonl``  every judge's verdicts (appended to, never rewritten)
``judge_calls.jsonl``  the model judge's calls with tokens and cost
``ledger_spot_check.jsonl``, ``ledger_check_calls.jsonl``  the ledger's model spot check and its calls
``simuser_verdicts.json``  her notes as verdicts, worked out anew with every report (in no score)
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

from tests.nekobox.evals import judge_model, ledger_check, report as report_module, tasks as tasks_module, whitebox
from tests.nekobox.evals.cleaning import scrub_deep


def evaluate_run(
    run_dir: Path, *, judge: judge_model.JudgeSettings | None = None, use_vectors: bool = True,
    report_judge: str | None = "auto", log: Callable[[str], None] = print, ledger_spot_check: bool | None = None,
) -> dict[str, Any]:
    """Evaluate a run and write everything. ``judge`` None: no model is called.

    ``ledger_spot_check``: also put a sample of her messages to the model to check
    the ledger (:mod:`.ledger_check`); None does it whenever the model judge
    runs, with the judge's model.
    """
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
    spot = None
    if ledger_spot_check if ledger_spot_check is not None else judge is not None:
        spot = check_ledger(run_dir, judge=judge, log=log)
    report = report_module.build(run_dir, box=box, judge=report_judge)
    files = report_module.write(run_dir, report)
    return {
        "run": run_dir.name, "eval_dir": str(directory), "tasks": dict(counts), "judge": judged, "ledger_spot_check": spot,
        "judge_used": report["judge_used"], "scores": report["scores"], "report": files,
        "real_seconds": round(time.monotonic() - started, 1),
    }


def check_ledger(
    run_dir: Path, *, judge: judge_model.JudgeSettings | None = None, model: str = "", budget_usd: float = 1.0,
    log: Callable[[str], None] = print,
) -> dict[str, Any] | None:
    """The ledger's model spot check (new model calls; see :mod:`.ledger_check`). None when it could not start.

    ``judge``: the model judge's settings, whose model, provider, key
    source, timeout and output limit the spot check then uses as well (it
    asks the same endpoint), and whose budget is its own cap for this pass
    too; ``model`` names a model when there are none. The spot check is
    optional: whatever stops it (no key, no address, a fault of its own)
    leaves the evaluation as it is, the literal check still goes into the
    report, and the log says why the spot check did not run.
    """
    from tests.nekobox import keys

    settings = ledger_check.SpotSettings(model=model, budget_usd=budget_usd)
    if judge is not None:
        settings.model = judge.model or model
        settings.provider = judge.provider
        settings.key_source = dict(judge.key_source)
        settings.timeout = judge.timeout
        settings.max_tokens = judge.max_tokens
        settings.budget_usd = judge.budget_usd
    try:
        return asyncio.run(ledger_check.spot_check(run_dir, settings, log=log))
    except keys.KeyError_ as exc:
        log(f"[nekobox ledger] spot check not run: {exc}")
        return None
    except Exception as exc:  # noqa: BLE001 - an optional check must not undo an evaluation the judge has paid for
        log(f"[nekobox ledger] spot check stopped by {type(exc).__name__}: {exc}")
        return None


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


__all__ = ["check_ledger", "evaluate_run", "rebuild_report"]
