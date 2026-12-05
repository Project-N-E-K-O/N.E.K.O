"""The local patrol: one command runs a scenario, evaluates it, reports, and compares with the baseline.

``python -m tests.nekobox patrol --scenario weekly`` does, in order:

1. starts the scenario's run as a process of its own and waits for it (a
   scenario with ``interrupt`` has its orchestrator killed after the given
   day and is then resumed);
2. evaluates the run: white box, black box, judge tasks, and the model judge
   when the scenario asks for one and a key is there;
3. writes the report into the run's ``eval`` directory;
4. compares it with the scenario's baseline and writes the comparison;
5. adds a line to the scenario's history.

What it keeps, below ``<data dir>/patrol/<scenario>/``:

``baseline.json``   which run is the baseline
``history.jsonl``   one line per patrol: run, scores, cost, time, what fell
``latest.json``     the last patrol's result in full
``<stamp>/``        that patrol's configuration, report and comparison (copies)

The first patrol of a scenario that ends well becomes its baseline. Later
ones are compared with it and leave it alone; ``--set-baseline`` makes the
patrol that is running the new one (after a release, or after a change that
is meant to move the numbers).

It is meant to be started by hand or by the operating system's scheduler.
It registers nothing with the scheduler itself.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import signal
import time
from pathlib import Path
from typing import Any, Callable

from tests.nekobox import paths, runctl, snapshots
from tests.nekobox.evals import judge_model, pipeline, report as report_module, scenarios, tasks as tasks_module

#: Exit codes of the patrol command, beside 0 for "ran, evaluated, nothing fell".
EXIT_RUN_FAILED = 1
EXIT_BAD_INPUT = 2
EXIT_REAL_DATA_TOUCHED = 3
#: There is a baseline and nothing of this run could be set against it: its report cannot be read
#: or built again, or it is of another task. The run itself went well; what a patrol is for did not happen.
EXIT_NOT_COMPARED = 5
EXIT_REGRESSION = 6
POLL_SECONDS = 5.0
#: How long to wait for the run directory of a run that was just started, and for a killed
#: run's stack to be gone before it is resumed.
START_WAIT_SECONDS = 120.0
STACK_GONE_WAIT_SECONDS = 120.0


class PatrolError(RuntimeError):
    """The patrol could not be carried out; the message says at which step."""


def patrol_dir(scenario: str) -> Path:
    return paths.data_dir() / "patrol" / scenario


def named_baseline(scenario: str) -> str:
    """The run the scenario's baseline file names, whether or not that run is still there; "" when there is no such file."""
    try:
        return str(json.loads((patrol_dir(scenario) / "baseline.json").read_bytes().decode("utf-8")).get("run") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def read_baseline(scenario: str) -> str:
    """The name of the scenario's baseline run, or "" when it has none (or the run is gone)."""
    name = named_baseline(scenario)
    return name if name and (paths.runs_dir() / name / tasks_module.EVAL_DIR_NAME / report_module.REPORT_JSON).is_file() else ""


def write_baseline(scenario: str, run_name: str, *, why: str) -> None:
    directory = patrol_dir(scenario)
    directory.mkdir(parents=True, exist_ok=True)
    body = {"run": run_name, "set_at_real": dt.datetime.now().isoformat(timespec="seconds"), "why": why}
    (directory / "baseline.json").write_bytes(json.dumps(body, ensure_ascii=False, indent=1).encode("utf-8"))


def _new_stamp_dir(scenario: str) -> Path:
    """A directory of its own for one patrol: named by the second it started in, and numbered when that second is taken."""
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    base = patrol_dir(scenario)
    base.mkdir(parents=True, exist_ok=True)
    for number in range(1, 1000):
        candidate = base / (stamp if number == 1 else f"{stamp}-{number}")
        try:
            candidate.mkdir()
        except FileExistsError:
            continue
        return candidate
    raise PatrolError(f"no free patrol directory below {base} for {stamp}")


def _wait(done: Callable[[], bool], *, seconds: float, sleep: Callable[[float], None]) -> bool:
    deadline = time.monotonic() + seconds
    while not done():
        if time.monotonic() >= deadline:
            return False
        sleep(min(POLL_SECONDS, 1.0))
    return True


def _run_dir_of(launched: dict[str, Any], before: set[str], *, sleep: Callable[[float], None]) -> Path | None:
    """The run directory a launch made: the new one that carries its token."""
    found: list[Path] = []

    def look() -> bool:
        for item in runctl.list_run_dirs():
            if item.name not in before and runctl.launch_of(item) == launched["launch"]:
                found.append(item)
                return True
        return runctl.gone(launched["pid"])

    _wait(look, seconds=START_WAIT_SECONDS, sleep=sleep)
    if not found:
        look()
    return found[0] if found else None


def _kill_orchestrator(run_dir: Path, *, sleep: Callable[[float], None], log: Callable[[str], None]) -> None:
    """End the run's orchestrator at once, as a crash would, and wait until its stack is gone too."""
    pid = runctl.read_progress(run_dir).get("pid")
    if not isinstance(pid, int) or pid <= 0:
        raise PatrolError("the run's progress file names no orchestrator process to kill")
    log(f"[nekobox patrol] killing the orchestrator (pid {pid}) of {run_dir.name}")
    try:
        os.kill(pid, signal.SIGTERM)  # on Windows this ends the process without a word to it
    except OSError as exc:
        raise PatrolError(f"could not kill the orchestrator: {exc}") from exc
    if not _wait(lambda: not runctl.orchestrator_at_work(run_dir) and _stack_gone(run_dir), seconds=STACK_GONE_WAIT_SECONDS, sleep=sleep):
        raise PatrolError("the killed run's stack is still there; not resuming on top of it")


def _stack_gone(run_dir: Path) -> bool:
    """Whether no stack under test lives in ``run_dir`` any more: its lock can be taken (and is let go at once).

    A killed orchestrator's stack notices seconds later and takes most of a
    minute to wind down. What the lock file says is no answer: the note of
    its last holder stays in it after that process is gone.
    """
    lock = runctl.hold_stack(run_dir)
    if lock is None:
        return False
    lock.release()
    return True


def run_scenario(
    scenario: scenarios.Scenario, *, stamp_dir: Path, log: Callable[[str], None] = print,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Run a scenario to its end. Returns the run directory and how the run went."""
    config = scenario.run_config()
    stamp_dir.mkdir(parents=True, exist_ok=True)
    config_path = stamp_dir / "run_config.json"
    config_path.write_bytes(json.dumps({**scenario.run, "name": scenario.name}, ensure_ascii=False, indent=1).encode("utf-8"))
    before = {item.name for item in runctl.list_run_dirs()}
    launched = runctl.spawn(["run", "--config", str(config_path)], log_name=f"patrol-{scenario.name}")
    log(f"[nekobox patrol] started {scenario.name}: {config.days} simulated day(s); output in {launched['log']}")
    run_dir = _run_dir_of(launched, before, sleep=sleep)
    if run_dir is None:
        raise PatrolError(f"the run made no run directory; see {launched['log']}")
    log(f"[nekobox patrol] run directory {run_dir}")
    interrupted = False
    kill_after = int(scenario.interrupt.get("kill_after_day") or 0)
    while not runctl.gone(launched["pid"]):
        if kill_after and not interrupted and kill_after in snapshots.list_days(run_dir) and snapshots.latest_resumable(run_dir):
            _kill_orchestrator(run_dir, sleep=sleep, log=log)
            interrupted = True
            launched = runctl.spawn(["resume", "--run", run_dir.name], log_name=f"patrol-{scenario.name}-resume")
            log(f"[nekobox patrol] resumed {run_dir.name}; output in {launched['log']}")
            continue
        sleep(POLL_SECONDS)
    if kill_after and not interrupted:
        raise PatrolError(f"the run ended before day {kill_after} had a snapshot to resume from; see {launched['log']}")
    return {
        **run_outcome(run_dir, exit_code=runctl.exit_code(launched["pid"])),
        "interrupted_and_resumed": interrupted, "log": launched["log"],
    }


def run_outcome(run_dir: Path, *, exit_code: int | None = None) -> dict[str, Any]:
    """How a run went, by its own summary: what a patrol decides on, for a run it started or one that was there.

    ``failure`` is empty only for a run that ran to its end: one that failed
    says why, one that was stopped on request says so (it can be evaluated
    for a look, but it is no finished scenario and no baseline), and so does
    one that left no summary or fewer days than it was to run.
    """
    try:
        summary = json.loads((run_dir / "record" / "summary.json").read_bytes().decode("utf-8"))
    except (OSError, ValueError):
        summary = None
    if not isinstance(summary, dict):
        failure = "the run left no summary"
        summary = {}
    elif summary.get("failure"):
        failure = str(summary["failure"])
    elif summary.get("stopped_on_request") or exit_code == 4:
        failure = "the run was stopped on request before its end"
    elif exit_code not in (None, 0, 3):
        failure = f"the run's process ended with exit code {exit_code}"
    elif int(summary.get("days_done") or summary.get("days_snapshotted") or 0) < int(summary.get("days") or 0):
        failure = f"the run ended after {summary.get('days_done') or summary.get('days_snapshotted') or 0} of {summary.get('days')} days"
    else:
        failure = ""
    return {
        "run_dir": run_dir, "exit_code": exit_code, "failure": failure,
        "real_data_clean": bool((summary.get("real_data") or {}).get("clean")),
        "days_snapshotted": summary.get("days_snapshotted"), "interrupted_and_resumed": False,
    }


def judge_settings(scenario: scenarios.Scenario, mode: str, *, model: str = "") -> judge_model.JudgeSettings | None:
    """The model judge's settings for a patrol, or None for a patrol without one.

    ``mode``: ``scenario`` does what the scenario file says, ``model`` judges
    whatever it says, ``none`` never calls a model.
    """
    if mode == "none" or (mode == "scenario" and not scenario.judge.get("enabled")):
        return None
    # ``get(..., 1.0)``, not ``or``: a scenario that writes 0 means no money, not the default.
    return judge_model.JudgeSettings(model=model, budget_usd=float(scenario.judge.get("budget_usd", 1.0)))


def patrol(
    scenario_name: str, *, judge: str = "scenario", judge_model_name: str = "", existing_run: str = "",
    baseline: str = "", set_baseline: bool = False, log: Callable[[str], None] = print,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Run, evaluate, report and compare. Returns the result with ``exit_code``.

    ``existing_run`` skips the run and patrols a run that is already there
    (evaluate, report, compare). ``baseline`` names the run to compare with
    instead of the scenario's own baseline.
    """
    scenario = scenarios.load(scenario_name)
    started = time.monotonic()
    stamp_dir = _new_stamp_dir(scenario.name)
    result: dict[str, Any] = {
        "scenario": scenario.name, "tier": scenario.tier, "started_at_real": dt.datetime.now().isoformat(timespec="seconds"),
        "patrol_dir": str(stamp_dir),
    }
    if existing_run:
        # Judged by its own summary, like a run started here: a run that failed or touched the
        # real data directories is not made a success by being looked at again.
        run_dir = runctl.resolve_run_dir(existing_run)
        ran = run_outcome(run_dir)
    else:
        try:
            ran = run_scenario(scenario, stamp_dir=stamp_dir, log=log, sleep=sleep)
        except PatrolError as exc:
            # A patrol that could not even run its scenario is a patrol that happened: it is in
            # the history like one whose run failed later.
            result.update(exit_code=EXIT_RUN_FAILED, evaluated=False, why=str(exc))
            _finish(scenario, stamp_dir, result)
            raise
        run_dir = ran["run_dir"]
    result["run"] = run_dir.name
    result["run_result"] = {key: value for key, value in ran.items() if key != "run_dir"}
    (tasks_module.eval_dir(run_dir)).mkdir(parents=True, exist_ok=True)
    (tasks_module.eval_dir(run_dir) / "scenario.json").write_bytes(
        json.dumps({key: value for key, value in scenario.describe().items()}, ensure_ascii=False, indent=1).encode("utf-8")
    )
    exit_code = 0
    if ran["failure"]:
        exit_code = EXIT_RUN_FAILED
        log(f"[nekobox patrol] the run failed: {ran['failure']}; evaluating what it left")
    elif not ran["real_data_clean"]:
        exit_code = EXIT_REAL_DATA_TOUCHED
        log("[nekobox patrol] the run reports changes to the real data directories; see its summary")
    if not snapshots.list_days(run_dir):
        result.update(exit_code=exit_code or EXIT_RUN_FAILED, evaluated=False, why="the run has no end-of-day snapshot")
        _finish(scenario, stamp_dir, result)
        return result
    settings = judge_settings(scenario, judge, model=judge_model_name)
    try:
        evaluated = pipeline.evaluate_run(run_dir, judge=settings, log=log)
    except Exception as exc:  # noqa: BLE001 - whatever stops the judge (no key, no network), the run is still evaluated
        if settings is None:
            raise
        log(f"[nekobox patrol] the model judge did not run ({type(exc).__name__}: {exc}); evaluating without it")
        result["judge_problem"] = f"{type(exc).__name__}: {exc}"[:300]
        evaluated = pipeline.evaluate_run(run_dir, judge=None, log=log)
    result.update(evaluated=True, scores=evaluated["scores"], judge=evaluated["judge"], judge_used=evaluated["judge_used"], report=evaluated["report"])
    judged = evaluated["judge"] or {}
    left = int(judged.get("tasks_failed") or 0) + int(judged.get("tasks_left") or 0)
    if left:
        # A judge that ran and got nowhere (a network that fails call by call raises nothing) or
        # stopped at its budget: the report is made of less than the scenario asked for.
        result["judge_problem"] = (
            f"the model judge left {left} of {judged.get('tasks_asked')} task(s) without a verdict"
            + (f" ({judged['stopped']})" if judged.get("stopped") else "")
        )
        log(f"[nekobox patrol] {result['judge_problem']}")
    report = report_module.read(run_dir)
    against = baseline or read_baseline(scenario.name)
    if against and against != run_dir.name:
        try:
            old = _baseline_report(runctl.resolve_run_dir(against), result, log)
        except (tasks_module.TaskError, runctl.RunControlError) as exc:
            result["comparison_problem"] = str(exc)
            log(f"[nekobox patrol] not compared with {against}: {exc}")
            if not exit_code:
                exit_code = EXIT_NOT_COMPARED
        else:
            comparison = report_module.compare(report, old)
            directory = tasks_module.eval_dir(run_dir)
            (directory / "compare.json").write_bytes(json.dumps(comparison, ensure_ascii=False, indent=1).encode("utf-8"))
            (directory / "compare.md").write_bytes(report_module.comparison_markdown(comparison).encode("utf-8"))
            result["comparison"] = comparison
            # Part by part: what fell among the parts that can be set against each other, whether
            # or not the two reports as wholes can (a judge that did not run this time leaves the
            # parts that need none as they were).
            if comparison["regressions"] and not exit_code:
                exit_code = EXIT_REGRESSION
            elif all(row.get("not_compared") for row in comparison["parts"]) and not exit_code:
                # Another task, or a report of another make: no part was set against the baseline,
                # and "nothing fell" would be said of nothing.
                result["comparison_problem"] = comparison["why_not_comparable"]
                exit_code = EXIT_NOT_COMPARED
            log(
                f"[nekobox patrol] against {against}: total {comparison['total']['new']} vs {comparison['total']['old']}; "
                f"fell: {', '.join(comparison['regressions']) or 'nothing'}"
            )
    else:
        result["comparison"] = None
    unfit = exit_code in (EXIT_RUN_FAILED, EXIT_REAL_DATA_TOUCHED)
    if set_baseline and unfit:
        # Asked for or not: a run that failed, was stopped or touched the real data directories is
        # nothing to measure later runs against.
        result["baseline_not_set"] = "the run did not end well; the baseline stays where it was"
        log(f"[nekobox patrol] not made the baseline: {result['baseline_not_set']}")
    elif set_baseline or (
        # Not by itself after a judge that could not run or did not get through: against a baseline
        # with verdicts missing, the parts a judge makes could not be called fallen in any later run.
        not read_baseline(scenario.name) and not exit_code and not baseline and not result.get("judge_problem")
    ):
        lost = named_baseline(scenario.name)
        if lost and lost != run_dir.name and not read_baseline(scenario.name):
            # The file names a run whose report is gone. It is replaced, and that is said.
            result["baseline_lost"] = lost
            log(f"[nekobox patrol] the baseline {lost} has no report any more; {run_dir.name} takes its place")
        write_baseline(scenario.name, run_dir.name, why="asked for" if set_baseline else "first patrol of this scenario that ended well")
        result["baseline_set"] = run_dir.name
    result["exit_code"] = exit_code
    result["real_seconds"] = round(time.monotonic() - started, 1)
    for name in (report_module.REPORT_JSON, report_module.REPORT_MD, "compare.json", "compare.md"):
        source = tasks_module.eval_dir(run_dir) / name
        if source.is_file():
            shutil.copy2(source, stamp_dir / name)
    _finish(scenario, stamp_dir, result)
    return result


def _baseline_report(run_dir: Path, result: dict[str, Any], log: Callable[[str], None]) -> dict[str, Any]:
    """The report of the run to compare with, as this version of the evaluation writes it.

    A report an earlier version wrote does not say what a comparison reads.
    It is built again from the run and the verdicts on file (no model is
    asked), which also puts both runs to the same yardstick.
    """
    old = report_module.read(run_dir)
    if old.get("format") == report_module.REPORT_FORMAT:
        return old
    log(f"[nekobox patrol] the report of {run_dir.name} is of another version of the evaluation; building it again")
    # With the judge it was made with: built by whoever judged most, it could change judge and leave the parts
    # that need one not to be compared. A judge whose verdicts no longer hold for the run gives way to that.
    wanted = old.get("judge_used") or "auto"
    try:
        try:
            pipeline.rebuild_report(run_dir, judge=wanted)
        except tasks_module.TaskError as exc:
            if wanted == "auto":
                raise
            log(f"[nekobox patrol] {wanted} has no verdicts that hold for {run_dir.name} now ({exc}); building it with whoever judged most")
            pipeline.rebuild_report(run_dir, judge="auto")
    except Exception as exc:  # noqa: BLE001 - whatever keeps an old run from being read again, the patrol goes on without the comparison
        raise tasks_module.TaskError(f"the report of {run_dir.name} is of another version and could not be built again ({type(exc).__name__}: {exc})") from exc
    result["baseline_report_rebuilt"] = run_dir.name
    return report_module.read(run_dir)


def _finish(scenario: scenarios.Scenario, stamp_dir: Path, result: dict[str, Any]) -> None:
    directory = patrol_dir(scenario.name)
    body = json.dumps(result, ensure_ascii=False, indent=1, default=str).encode("utf-8")
    (stamp_dir / "result.json").write_bytes(body)
    (directory / "latest.json").write_bytes(body)
    scores = result.get("scores") or {}
    line = {
        "at_real": result.get("started_at_real"), "run": result.get("run"), "exit_code": result.get("exit_code"),
        "total": scores.get("total"), "parts": scores.get("parts"), "judge_used": result.get("judge_used"),
        "regressions": (result.get("comparison") or {}).get("regressions"),
        "comparison_problem": result.get("comparison_problem"),
        "against": (result.get("comparison") or {}).get("old"), "real_seconds": result.get("real_seconds"),
    }
    with (directory / "history.jsonl").open("ab") as handle:
        handle.write(json.dumps(line, ensure_ascii=False).encode("utf-8") + b"\n")


__all__ = [
    "EXIT_BAD_INPUT", "EXIT_NOT_COMPARED", "EXIT_REAL_DATA_TOUCHED", "EXIT_REGRESSION", "EXIT_RUN_FAILED", "PatrolError", "judge_settings",
    "named_baseline", "patrol", "patrol_dir", "read_baseline", "run_outcome", "run_scenario", "write_baseline",
]
