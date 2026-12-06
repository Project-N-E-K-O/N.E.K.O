"""Benchmark scenarios, probe turns and the local patrol.

Nothing here starts a stack or calls a model: the patrol's run and its
evaluation are stand-ins, so what is checked is what the patrol does with
their results (the baseline, the comparison, the history, the exit code).
"""
from __future__ import annotations

import datetime as dt
import json
import os
from types import SimpleNamespace

import pytest

from tests.nekobox import probes, runctl
from tests.nekobox.config import RunConfigError, load_run_config, parse_run_config
from tests.nekobox.evals import patrol, report as report_module, scenarios, tasks as tasks_module
from tests.nekobox.schedule import build_plan, summarize
from tests.nekobox.simuser.persona import PersonaError, load_persona
from tests.nekobox.engine import preflight

# ---------------------------------------------------------------------- scenarios


def test_the_shipped_scenarios_cover_the_three_tiers_and_say_what_they_test():
    rows = {row["name"]: row for row in scenarios.describe_all()}
    assert {"smoke", "weekly", "release"} <= set(rows)
    assert [rows[name]["tier"] for name in ("smoke", "weekly", "release")] == ["smoke", "weekly", "release"]
    specials = [row for row in rows.values() if row["tier"] == "special"]
    assert len(specials) >= 3
    assert rows["smoke"]["days"] == 1 and rows["release"]["days"] == 18 and 1 < rows["weekly"]["days"] < 18
    for row in rows.values():
        assert len(row["purpose"]) > 20 and row["expects"], row["name"]
    # Listed tier by tier, the way they are meant to be read.
    assert [row["tier"] for row in scenarios.describe_all()] == sorted(
        (row["tier"] for row in rows.values()), key=scenarios.TIERS.index
    )


@pytest.mark.parametrize("name", scenarios.names())
def test_every_shipped_scenario_plans_a_run_on_the_free_tier_with_speech_off(name):
    scenario = scenarios.load(name)
    config = scenario.run_config()
    assert config.name == name
    # What the owner fixed for every run of the sandbox: the product's free tier over the mainland entry.
    assert (config.neko.core_api, config.neko.assist_api, config.neko.free_route) == ("free", "free", "mainland")
    persona = load_persona(config.persona, calendar=config.calendar)
    assert config.start.weekday() == persona.starts_on_weekday and config.days <= persona.length_in_days
    plan = build_plan(config, persona)
    downtimes, kept = plan.downtimes, plan.sessions
    # She sleeps in at the weekend, whatever the scenario.
    assert summarize(kept, days=config.days)["weekend_sessions_before_9"] == 0
    assert kept, "a scenario without a single session tests nothing"
    asked_on = probes.probe_days(
        enabled=config.probes.enabled, days=config.probes.days, every_days=config.probes.every_days,
        first_day=config.probes.first_day, run_days=config.days,
    )
    days_with_sessions = {session.day for session in kept}
    assert set(asked_on) <= set(range(1, config.days + 1))
    if config.probes.enabled:
        assert set(asked_on) & days_with_sessions, "probe days on which nobody talks ask nothing"
    if scenario.interrupt:
        assert config.snapshots.enabled and scenario.interrupt["kill_after_day"] < config.days
    assert isinstance(downtimes, list)


def test_the_specials_each_stress_what_they_say():
    dense = scenarios.load("corrections_dense").run_config()
    persona = load_persona(dense.persona, calendar=dense.calendar)
    assert dense.calendar == "xiaoman_corrections" and dense.visuals.enabled is False
    assert len(persona.corrections()) >= 8 and persona.length_in_days == dense.days
    # One of them corrects a correction.
    by_id = persona.facts_by_id
    assert any(by_id[fact.supersedes].supersedes for fact in persona.corrections())
    gap = scenarios.load("long_gap").run_config()
    assert len(gap.app_closed.away_days) >= 5 and min(gap.probes.days) > max(gap.app_closed.away_days)
    assert gap.probes.min_age_days >= len(gap.app_closed.away_days)
    crash = scenarios.load("crash_resume")
    assert crash.run_config().app_closed.crashes >= 2 and crash.interrupt == {"kill_after_day": 1}
    pictures = scenarios.load("image_heavy").run_config()
    assert pictures.visuals.enabled and pictures.visuals.send_images
    assert all(dict((slot[0], slot[3]) for slot in pictures.routine.day_slots(weekday))["noon"] == 1.0 for weekday in range(6))


def _scenario(**changes):
    body = {
        "name": "tiny", "tier": "special", "title": "t", "purpose": "tests the parser", "expects": "nothing",
        "run": {"start": "2027-03-01T07:30:00", "days": 2},
    }
    body.update(changes)
    return body


def test_a_scenario_file_is_refused_for_what_it_gets_wrong():
    assert scenarios.parse(_scenario()).run_config().days == 2
    assert scenarios.parse(_scenario(judge={"enabled": False})).describe()["judge"] is False
    assert scenarios.parse(_scenario(judge={"enabled": True})).describe()["judge"] is True
    for bad, said in (
        (_scenario(name="Tiny One"), "lower-case"), (_scenario(tier="daily"), "tier"), (_scenario(purpose=" "), "purpose"),
        (_scenario(run=[]), "run configuration"), (_scenario(judge={"budget_usd": -1}), "budget_usd"),
        (_scenario(judge={"budget_usd": True}), "budget_usd"), (_scenario(interrupt={"kill_after_day": 2}), "before the last"),
        (_scenario(interrupt={"kill_after_day": 0}), "before the last"),
        (_scenario(interrupt={"kill_after_day": 1}, run={"start": "2027-03-01T07:30:00", "days": 2, "snapshots": {"enabled": False}}), "snapshots"),
        (_scenario(run={"start": "2027-03-01T07:30:00", "days": 0}), "days"), ("nope", "JSON object"),
        # In quotes it is a string, and a string is true: the judge would run, and cost money, against what was meant.
        (_scenario(judge={"enabled": "false"}), "true or false"), (_scenario(judge={"enabled": 0}), "true or false"),
    ):
        with pytest.raises(scenarios.ScenarioError, match=said):
            scenarios.parse(bad)
    with pytest.raises(scenarios.ScenarioError, match="no scenario named"):
        scenarios.load("no_such_scenario")
    with pytest.raises(scenarios.ScenarioError, match="no scenario named"):
        scenarios.load("../configs/one_day")


def test_another_calendar_for_the_same_persona_is_named_in_the_run_configuration():
    config = parse_run_config({"name": "x", "start": "2027-03-01T07:30:00", "calendar": "xiaoman_corrections"})
    assert config.calendar == "xiaoman_corrections" and config.to_record()["calendar"] == "xiaoman_corrections"
    assert load_persona("xiaoman", calendar="xiaoman_corrections").id == "xiaoman"
    assert load_persona("xiaoman").length_in_days == 18
    with pytest.raises(PersonaError, match="named with letters"):
        load_persona("xiaoman", calendar="../persona_xiaoman")
    with pytest.raises(PersonaError, match="missing data file"):
        load_persona("xiaoman", calendar="nobody")


# ------------------------------------------------------------------------- probes


def test_the_days_with_probe_turns():
    days = lambda **kwargs: probes.probe_days(**{"enabled": True, "days": (), "every_days": 0, "first_day": 3, "run_days": 10, **kwargs})  # noqa: E731
    assert days(enabled=False, days=(4,), every_days=1) == []
    assert days(days=(7, 4, 44)) == [4, 7]
    assert days(every_days=3, first_day=4) == [4, 7, 10]
    assert days(days=(1,), every_days=4) == [1, 3, 7]


def _truth(*rows):
    out = []
    for fact_id, day, source, extra in rows:
        out.append({"fact_id": fact_id, "text": f"text of {fact_id}", "kind": "fact", "source": source, "first_said_day": day, "supersedes": "", "superseded_by": "", **extra})
    return out


def test_what_is_asked_about_is_old_enough_still_stands_and_was_not_asked_before():
    truth = _truth(
        ("old-calendar", 1, "calendar", {}), ("fresh", 5, "calendar", {}), ("taken-back", 1, "calendar", {"superseded_by": "fix"}),
        ("fix", 2, "calendar", {"supersedes": "taken-back"}), ("fix-two", 3, "calendar", {"supersedes": "x"}),
        ("made-up", 1, "improvised", {}), ("feeling", 1, "calendar", {"kind": "feeling"}), ("persona", 1, "persona", {}),
    )
    chosen = probes.select(truth, day=6, per_day=3, min_age_days=2, asked=set(), seed=7)
    ids = [item["fact_id"] for item in chosen]
    # One correction, then facts of the calendar and the persona card; the made-up one only when nothing else is left.
    assert len(ids) == 3 and ids[0] in ("fix", "fix-two") and set(ids[1:]) == {"old-calendar", "persona"}
    assert chosen[0]["for_day"] == 6 and chosen[0]["expected"] == f"text of {ids[0]}" and chosen[0]["replaces"]
    assert probes.select(truth, day=6, per_day=3, min_age_days=2, asked=set(), seed=7) == chosen
    again = [item["fact_id"] for item in probes.select(truth, day=6, per_day=4, min_age_days=2, asked=set(ids), seed=7)]
    assert not set(again) & set(ids) and "made-up" in again and "taken-back" not in again and "feeling" not in again and "fresh" not in again
    assert probes.select(truth, day=2, per_day=2, min_age_days=2, asked=set(), seed=7) == []
    assert probes.select(truth, day=6, per_day=0, min_age_days=2, asked=set(), seed=7) == []


def test_the_probes_section_of_a_run_configuration_is_checked():
    config = parse_run_config({"name": "x", "start": "2027-03-01T07:30:00", "probes": {"enabled": True, "days": [4, 6], "per_day": 3}})
    assert config.probes.enabled and config.probes.days == (4, 6) and config.probes.per_day == 3 and config.probes.after_exchange == 1
    assert load_run_config("eighteen_days").probes.enabled is False, "the shipped configurations run as they did"
    for bad in ({"per_day": -1}, {"days": [0]}, {"first_day": 0}, {"min_age_days": -2}, {"enabled": "yes"}, {"when": 1}):
        with pytest.raises(RunConfigError):
            parse_run_config({"name": "x", "start": "2027-03-01T07:30:00", "probes": bad})


def test_memory_questions_are_hers_now_and_a_configuration_that_asks_for_them_is_told_so():
    # The engine no longer makes her ask: she tests NEKO's memory herself when she wants to. A configuration
    # with probes on still loads (the shipped weekly one has them), and the run says what became of them.
    pytest.importorskip("time_machine")  # the preflight refuses to go on without it
    config = load_run_config("one_day")
    config.probes.enabled = True
    warnings = preflight(config, load_persona(config.persona))
    assert any("say.checking" in warning and "min_age_days" in warning for warning in warnings)
    config.probes.enabled = False
    assert not any("say.checking" in warning for warning in preflight(config, load_persona(config.persona)))


# ------------------------------------------------------------------------- patrol


def _report(run, total, parts, *, days=1, judge="model:m", issues=()):
    return {
        "run": run, "format": report_module.REPORT_FORMAT, "judge_used": judge, "config": {"days": days, "plan_fingerprint": "plan"},
        "scores": {"total": total, "parts": {name: parts.get(name) for name in report_module.WEIGHTS}},
        "product_issues": [{"id": issue} for issue in issues], "cost_and_time": {"run_real_seconds": 600.0, "total_usd": 0.5},
    }


def _summary(run_dir, **fields):
    """A run's own account of how it went, as the engine leaves it."""
    body = {"failure": "", "stopped_on_request": False, "real_data": {"clean": True}, "days": 2, "days_done": 2, "days_snapshotted": 2}
    body.update(fields)
    path = run_dir / "record" / "summary.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json.dumps(body).encode("utf-8"))


@pytest.fixture()
def patrolled(tmp_path, monkeypatch):
    """The patrol with its two expensive steps replaced: runs are made up, evaluations write a prepared report."""
    data = tmp_path / "data"
    monkeypatch.setenv("NEKOBOX_DATA_DIR", str(data))
    state = {"runs": [], "reports": {}, "evaluated": [], "next": {"failure": "", "real_data_clean": True, "snapshot": True}}

    def run_scenario(scenario, *, stamp_dir, log, sleep):
        name = f"{scenario.name}-run{len(state['runs']) + 1}"
        run_dir = data / "runs" / name
        (run_dir / "record").mkdir(parents=True)
        if state["next"]["snapshot"]:
            (run_dir / "snapshots" / "day-01").mkdir(parents=True)
            (run_dir / "snapshots" / "day-01" / "meta.json").write_bytes(b"{}")
        state["runs"].append(name)
        _summary(run_dir, failure=state["next"]["failure"], real_data={"clean": state["next"]["real_data_clean"]}, days=1, days_done=1, days_snapshotted=1)
        return {"run_dir": run_dir, "exit_code": 0, "failure": state["next"]["failure"], "real_data_clean": state["next"]["real_data_clean"],
                "interrupted_and_resumed": False, "log": "x.log"}

    def evaluate_run(run_dir, *, judge, log):
        state["evaluated"].append((run_dir.name, judge))
        if judge is not None and state.get("judge_breaks"):
            raise RuntimeError("no key")
        report = state["reports"][run_dir.name]
        directory = tasks_module.eval_dir(run_dir)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / report_module.REPORT_JSON).write_bytes(json.dumps(report).encode("utf-8"))
        (directory / report_module.REPORT_MD).write_bytes(b"# report")
        return {
            "scores": report["scores"], "judge": state.get("judge_stats") if judge is not None else None,
            "judge_used": report["judge_used"], "report": {"markdown": "report.md", "json": "report.json"},
        }

    monkeypatch.setattr(patrol, "run_scenario", run_scenario)
    monkeypatch.setattr(patrol.pipeline, "evaluate_run", evaluate_run)
    state["data"] = data
    return state


def _go(state, total, parts, **kwargs):
    name = f"smoke-run{len(state['runs']) + 1}"
    described = {key: kwargs.pop(key) for key in ("days", "issues") if key in kwargs}
    if "judged_by" in kwargs:
        described["judge"] = kwargs.pop("judged_by")
    state["reports"][name] = _report(name, total, parts, **described)
    return patrol.patrol("smoke", log=lambda _line: None, sleep=lambda _seconds: None, **kwargs)


def test_the_first_patrol_that_ends_well_becomes_the_baseline_and_later_ones_are_compared_with_it(patrolled):
    first = _go(patrolled, 80.0, {"retention_active": 0.8, "use_accuracy": 0.9})
    assert first["exit_code"] == 0 and first["comparison"] is None and first["baseline_set"] == "smoke-run1"
    assert patrol.read_baseline("smoke") == "smoke-run1"
    second = _go(patrolled, 79.0, {"retention_active": 0.78, "use_accuracy": 0.9})
    assert second["exit_code"] == 0 and second["comparison"]["old"] == "smoke-run1" and second["comparison"]["regressions"] == []
    assert "baseline_set" not in second and patrol.read_baseline("smoke") == "smoke-run1", "the baseline stays where it was put"
    third = _go(patrolled, 70.0, {"retention_active": 0.6, "use_accuracy": 0.9})
    assert third["exit_code"] == patrol.EXIT_REGRESSION and third["comparison"]["regressions"] == ["retention_active"]
    run_three = patrolled["data"] / "runs" / "smoke-run3" / "eval"
    assert (run_three / "compare.md").is_file() and json.loads((run_three / "compare.json").read_bytes())["old"] == "smoke-run1"
    assert json.loads((run_three / "scenario.json").read_bytes())["name"] == "smoke"
    history = [json.loads(line) for line in (patrol.patrol_dir("smoke") / "history.jsonl").read_text("utf-8").splitlines()]
    assert [(row["run"], row["exit_code"], row["total"], row["against"]) for row in history] == [
        ("smoke-run1", 0, 80.0, None), ("smoke-run2", 0, 79.0, "smoke-run1"), ("smoke-run3", 6, 70.0, "smoke-run1"),
    ]
    assert json.loads((patrol.patrol_dir("smoke") / "latest.json").read_bytes())["run"] == "smoke-run3"
    copies = {path.name for path in (patrolled["data"] / "patrol" / "smoke").glob("*/*")}
    assert {"result.json", "report.json", "report.md", "compare.md"} <= copies


def test_a_new_baseline_is_set_only_when_asked_for(patrolled):
    _go(patrolled, 80.0, {"retention_active": 0.8})
    moved = _go(patrolled, 60.0, {"retention_active": 0.5}, set_baseline=True)
    assert moved["exit_code"] == patrol.EXIT_REGRESSION and moved["baseline_set"] == "smoke-run2"
    assert patrol.read_baseline("smoke") == "smoke-run2"
    after = _go(patrolled, 61.0, {"retention_active": 0.51})
    assert after["exit_code"] == 0 and after["comparison"]["old"] == "smoke-run2"
    named = _go(patrolled, 61.0, {"retention_active": 0.51}, baseline="smoke-run1")
    assert named["comparison"]["old"] == "smoke-run1" and named["exit_code"] == patrol.EXIT_REGRESSION
    assert patrol.read_baseline("smoke") == "smoke-run2"


def test_a_run_that_failed_is_evaluated_but_is_no_baseline_and_says_so_in_its_exit_code(patrolled):
    patrolled["next"]["failure"] = "stack died"
    failed = _go(patrolled, 10.0, {"retention_active": 0.1})
    assert failed["exit_code"] == patrol.EXIT_RUN_FAILED and failed["evaluated"] is True and "baseline_set" not in failed
    assert patrol.read_baseline("smoke") == ""
    patrolled["next"].update(failure="", real_data_clean=False)
    touched = _go(patrolled, 80.0, {"retention_active": 0.8})
    assert touched["exit_code"] == patrol.EXIT_REAL_DATA_TOUCHED and patrol.read_baseline("smoke") == ""
    patrolled["next"].update(real_data_clean=True, snapshot=False)
    empty = _go(patrolled, 80.0, {"retention_active": 0.8})
    assert empty["exit_code"] == patrol.EXIT_RUN_FAILED and empty["evaluated"] is False and len(patrolled["evaluated"]) == 2


def test_a_run_of_another_task_is_compared_with_nothing_and_the_patrol_says_so(patrolled):
    _go(patrolled, 80.0, {"retention_active": 0.8})
    other = _go(patrolled, 60.0, {"retention_active": 0.5, "no_duplicates": 0.5}, days=9)
    # A run of another length: nothing in it is set against the baseline, and the patrol does not
    # end as one that looked and found nothing fallen.
    assert other["comparison"]["comparable"] is False and other["comparison"]["regressions"] == []
    assert other["exit_code"] == patrol.EXIT_NOT_COMPARED and "天数不同" in other["comparison_problem"]
    history = [json.loads(line) for line in (patrol.patrol_dir("smoke") / "history.jsonl").read_text("utf-8").splitlines()]
    assert [row["comparison_problem"] for row in history] == [None, other["comparison_problem"]]
    # Whoever decides that this is the task from now on says so, and later runs are compared with it.
    moved = _go(patrolled, 60.0, {"retention_active": 0.5}, days=9, set_baseline=True)
    assert moved["exit_code"] == patrol.EXIT_NOT_COMPARED and moved["baseline_set"] == "smoke-run3"
    assert _go(patrolled, 61.0, {"retention_active": 0.51}, days=9)["exit_code"] == 0


def test_a_fall_in_what_needs_no_judge_fails_the_patrol_whoever_judged(patrolled):
    _go(patrolled, 80.0, {"retention_active": 0.8, "no_duplicates": 0.95})
    # No judge's verdicts in this report (its judge did not run): what a judge makes is not set against the baseline ...
    without = _go(patrolled, 60.0, {"retention_active": 0.5, "no_duplicates": 0.95}, judged_by=None)
    assert without["comparison"]["comparable"] is False and without["comparison"]["regressions"] == [] and without["exit_code"] == 0
    # ... and a count that needs no judge is what it was: fallen is fallen.
    fell = _go(patrolled, 60.0, {"retention_active": 0.8, "no_duplicates": 0.7}, judged_by=None)
    assert fell["comparison"]["comparable"] is False and fell["comparison"]["regressions"] == ["no_duplicates"]
    assert fell["exit_code"] == patrol.EXIT_REGRESSION


def test_a_first_patrol_whose_judge_came_back_with_nothing_is_no_baseline(patrolled):
    # A network that fails call by call raises nothing: the judge comes back having judged nothing.
    patrolled["judge_stats"] = {"tasks_asked": 5, "tasks_judged": 0, "tasks_failed": 5, "tasks_left": 0, "stopped": ""}
    first = _go(patrolled, 80.0, {"retention_active": 0.8})
    assert first["exit_code"] == 0 and first["judge_problem"] == "the model judge left 5 of 5 task(s) without a verdict"
    assert "baseline_set" not in first and patrol.read_baseline("smoke") == ""
    # Stopped at its budget with tasks still to do: the same.
    patrolled["judge_stats"] = {"tasks_asked": 5, "tasks_judged": 3, "tasks_failed": 0, "tasks_left": 2, "stopped": "budget: $0.30 spent of $0.30"}
    second = _go(patrolled, 80.0, {"retention_active": 0.8})
    assert second["judge_problem"] == "the model judge left 2 of 5 task(s) without a verdict (budget: $0.30 spent of $0.30)"
    assert "baseline_set" not in second and patrol.read_baseline("smoke") == ""
    # Whoever chooses to patrol without a judge gets a baseline without one.
    chosen = _go(patrolled, 80.0, {"retention_active": 0.8}, judge="none")
    assert "judge_problem" not in chosen and chosen["baseline_set"] == "smoke-run3"


def test_a_first_patrol_whose_judge_got_through_is_the_baseline(patrolled):
    patrolled["judge_stats"] = {"tasks_asked": 5, "tasks_judged": 5, "tasks_failed": 0, "tasks_left": 0, "stopped": ""}
    first = _go(patrolled, 80.0, {"retention_active": 0.8})
    assert "judge_problem" not in first and first["baseline_set"] == "smoke-run1"


def test_the_model_judge_runs_when_the_scenario_or_the_caller_says_so(patrolled):
    smoke = scenarios.load("smoke")
    assert patrol.judge_settings(smoke, "none") is None
    assert patrol.judge_settings(smoke, "scenario").budget_usd == smoke.judge["budget_usd"]
    assert patrol.judge_settings(smoke, "model", model="other").model == "other"
    quiet = scenarios.parse(_scenario())
    assert patrol.judge_settings(quiet, "scenario") is None and patrol.judge_settings(quiet, "model") is not None
    _go(patrolled, 80.0, {"retention_active": 0.8}, judge="none")
    assert patrolled["evaluated"][-1][1] is None
    _go(patrolled, 80.0, {"retention_active": 0.8})
    assert patrolled["evaluated"][-1][1] is not None
    # A judge that cannot run (no key, no network) does not cost the patrol its evaluation.
    patrolled["judge_breaks"] = True
    result = _go(patrolled, 80.0, {"retention_active": 0.8})
    assert result["exit_code"] == 0 and "no key" in result["judge_problem"]
    assert [judge is None for _run, judge in patrolled["evaluated"][-2:]] == [False, True]


def test_an_existing_run_is_patrolled_without_running_anything(patrolled):
    _go(patrolled, 80.0, {"retention_active": 0.8})
    patrolled["reports"]["smoke-run1"] = _report("smoke-run1", 81.0, {"retention_active": 0.81})
    result = patrol.patrol("smoke", existing_run="smoke-run1", log=lambda _line: None)
    assert result["run"] == "smoke-run1" and len(patrolled["runs"]) == 1 and result["comparison"] is None
    assert result["exit_code"] == 0 and result["run_result"]["failure"] == ""
    with pytest.raises(runctl.RunControlError):
        patrol.patrol("smoke", existing_run="no-such-run", log=lambda _line: None)
    with pytest.raises(scenarios.ScenarioError):
        patrol.patrol("no_such_scenario", log=lambda _line: None)


def test_how_a_run_went_is_read_from_its_own_summary(tmp_path):
    run = tmp_path / "run"
    nothing = patrol.run_outcome(run)
    assert nothing["failure"] == "the run left no summary" and nothing["real_data_clean"] is False
    _summary(run)
    assert patrol.run_outcome(run)["failure"] == "" and patrol.run_outcome(run)["real_data_clean"] is True
    assert patrol.run_outcome(run, exit_code=0)["failure"] == ""
    # A run that found the real data directories touched says so in its summary; its exit code is that, not a failure of the run.
    assert patrol.run_outcome(run, exit_code=3)["failure"] == ""
    assert "stopped on request" in patrol.run_outcome(run, exit_code=4)["failure"]
    assert "exit code 130" in patrol.run_outcome(run, exit_code=130)["failure"]
    _summary(run, failure="stack died")
    assert patrol.run_outcome(run, exit_code=1)["failure"] == "stack died"
    _summary(run, stopped_on_request=True, days_done=1, days_snapshotted=1)
    assert "stopped on request" in patrol.run_outcome(run)["failure"]
    _summary(run, days_done=1, days_snapshotted=1)
    assert "after 1 of 2 days" in patrol.run_outcome(run)["failure"]
    _summary(run, days_done=None, days_snapshotted=2)
    assert patrol.run_outcome(run)["failure"] == "", "a summary from before days were counted goes by its snapshots"
    _summary(run, real_data={"clean": False})
    assert patrol.run_outcome(run)["real_data_clean"] is False
    (run / "record" / "summary.json").write_bytes(b"[]")
    assert patrol.run_outcome(run)["failure"] == "the run left no summary"


def _existing(state, name, **summary):
    run_dir = state["data"] / "runs" / name
    (run_dir / "snapshots" / "day-01").mkdir(parents=True)
    (run_dir / "snapshots" / "day-01" / "meta.json").write_bytes(b"{}")
    if summary.pop("with_summary", True):
        _summary(run_dir, **summary)
    else:
        (run_dir / "record").mkdir(parents=True)
    state["reports"][name] = _report(name, 80.0, {"retention_active": 0.8})
    return patrol.patrol("smoke", existing_run=name, log=lambda _line: None)


def test_an_existing_run_is_judged_by_its_own_summary_like_one_just_run(patrolled):
    failed = _existing(patrolled, "crashed", failure="stack died on day 9", days=18, days_done=8, days_snapshotted=8)
    assert failed["exit_code"] == patrol.EXIT_RUN_FAILED and failed["evaluated"] is True and "baseline_set" not in failed
    stopped = _existing(patrolled, "stopped", stopped_on_request=True, days_done=1, days_snapshotted=1)
    assert stopped["exit_code"] == patrol.EXIT_RUN_FAILED and "stopped on request" in stopped["run_result"]["failure"]
    short = _existing(patrolled, "short", days_done=1, days_snapshotted=1)
    assert short["exit_code"] == patrol.EXIT_RUN_FAILED
    touched = _existing(patrolled, "touched", real_data={"clean": False})
    assert touched["exit_code"] == patrol.EXIT_REAL_DATA_TOUCHED
    silent = _existing(patrolled, "silent", with_summary=False)
    assert silent["exit_code"] == patrol.EXIT_RUN_FAILED and silent["run_result"]["failure"] == "the run left no summary"
    assert patrol.read_baseline("smoke") == "", "none of these is something to compare later runs with"
    good = _existing(patrolled, "good")
    assert good["exit_code"] == 0 and good["baseline_set"] == "good" and patrol.read_baseline("smoke") == "good"


def test_a_run_that_did_not_end_well_is_no_baseline_even_when_one_is_asked_for(patrolled):
    _go(patrolled, 80.0, {"retention_active": 0.8})
    patrolled["next"]["failure"] = "stopped on request"
    asked = _go(patrolled, 90.0, {"retention_active": 0.9}, set_baseline=True)
    assert asked["exit_code"] == patrol.EXIT_RUN_FAILED and "baseline_set" not in asked and "did not end well" in asked["baseline_not_set"]
    assert patrol.read_baseline("smoke") == "smoke-run1"
    patrolled["next"].update(failure="", real_data_clean=False)
    touched = _go(patrolled, 90.0, {"retention_active": 0.9}, set_baseline=True)
    assert touched["exit_code"] == patrol.EXIT_REAL_DATA_TOUCHED and "baseline_set" not in touched
    assert patrol.read_baseline("smoke") == "smoke-run1"
    # A whole, clean run that scored lower can still be made the baseline by whoever decides so.
    patrolled["next"].update(real_data_clean=True)
    lower = _go(patrolled, 60.0, {"retention_active": 0.5}, set_baseline=True)
    assert lower["exit_code"] == patrol.EXIT_REGRESSION and lower["baseline_set"] == "smoke-run4"


def test_the_stand_in_for_ending_a_process_leaves_the_system_s_own_alone():
    # What the two tests further down replace is the patrol's reference, not ``os.kill``:
    # elsewhere that very call (with signal 0) is how a process is asked whether it is alive.
    assert patrol.os is os


def test_a_first_patrol_whose_judge_could_not_run_is_no_baseline(patrolled):
    patrolled["judge_breaks"] = True
    first = _go(patrolled, 80.0, {"retention_active": 0.8})
    assert first["exit_code"] == 0 and "no key" in first["judge_problem"] and "baseline_set" not in first
    assert patrol.read_baseline("smoke") == "", "a baseline without verdicts would make every later run one that cannot be compared"
    asked = _go(patrolled, 80.0, {"retention_active": 0.8}, set_baseline=True)
    assert asked["baseline_set"] == "smoke-run2", "whoever asks for it decides"
    patrolled["judge_breaks"] = False
    patrol.write_baseline("smoke", "no-such-run", why="made up")
    assert patrol.named_baseline("smoke") == "no-such-run" and patrol.read_baseline("smoke") == ""
    later = _go(patrolled, 81.0, {"retention_active": 0.81})
    # The run the file named has no report any more: it is replaced, and the result says which one was lost.
    assert later["baseline_set"] == "smoke-run3" and later["baseline_lost"] == "no-such-run"
    assert "baseline_lost" not in _go(patrolled, 81.0, {"retention_active": 0.81})
    assert patrol.named_baseline("nothing-here") == ""


def test_a_patrol_that_could_not_run_its_scenario_is_in_the_history_all_the_same(patrolled, monkeypatch):
    def run_scenario(scenario, *, stamp_dir, log, sleep):
        raise patrol.PatrolError("the run made no run directory; see x.log")

    monkeypatch.setattr(patrol, "run_scenario", run_scenario)
    with pytest.raises(patrol.PatrolError, match="made no run directory"):
        patrol.patrol("smoke", log=lambda _line: None, sleep=lambda _seconds: None)
    history = [json.loads(line) for line in (patrol.patrol_dir("smoke") / "history.jsonl").read_text("utf-8").splitlines()]
    assert [(row["run"], row["exit_code"]) for row in history] == [(None, patrol.EXIT_RUN_FAILED)]
    latest = json.loads((patrol.patrol_dir("smoke") / "latest.json").read_bytes())
    assert latest["evaluated"] is False and "made no run directory" in latest["why"]


def test_two_patrols_started_in_one_second_keep_a_directory_each(patrolled, monkeypatch):
    class Frozen(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 5, 1, 2, 3)

    monkeypatch.setattr(patrol.dt, "datetime", Frozen)
    _go(patrolled, 80.0, {"retention_active": 0.8})
    _go(patrolled, 79.0, {"retention_active": 0.79})
    kept = sorted(path.name for path in patrol.patrol_dir("smoke").iterdir() if path.is_dir())
    assert kept == ["20261205-010203", "20261205-010203-2"]
    runs = [json.loads((patrol.patrol_dir("smoke") / name / "result.json").read_bytes())["run"] for name in kept]
    assert runs == ["smoke-run1", "smoke-run2"], "the second did not write over the first"


def test_a_judge_budget_of_nothing_is_nothing_and_not_the_default():
    free = scenarios.parse(_scenario(judge={"enabled": True, "budget_usd": 0}))
    assert patrol.judge_settings(free, "scenario").budget_usd == 0.0
    assert patrol.judge_settings(scenarios.parse(_scenario(judge={"enabled": True})), "scenario").budget_usd == 1.0


# ------------------------------------------------------- the run a patrol starts


class FakeRuns:
    """Stands in for the processes a patrol starts: each launch makes or continues a run directory."""

    def __init__(self, data, *, days_before_kill=1):
        self.data = data
        self.spawned = []
        self.killed = []
        self.alive = {}
        self.polls = 0
        self.days_before_kill = days_before_kill

    def spawn(self, arguments, *, log_name):
        pid = 100 + len(self.spawned)
        self.spawned.append(arguments)
        run_dir = self.data / "runs" / "tiny-20261205-000000"
        (run_dir / "record").mkdir(parents=True, exist_ok=True)
        (run_dir / "control").mkdir(parents=True, exist_ok=True)
        (run_dir / "control" / runctl.LAUNCH_FILE).write_bytes(json.dumps({"launch": f"token-{pid}"}).encode("utf-8"))
        (run_dir / "record" / "progress.json").write_bytes(json.dumps({"pid": 4000 + pid, "state": "running"}).encode("utf-8"))
        self.alive[pid] = True
        self.run_dir = run_dir
        return {"pid": pid, "log": f"{log_name}.log", "launch": f"token-{pid}"}

    def gone(self, pid):
        self.polls += 1
        if arguments := self.spawned[pid - 100]:
            if arguments[0] == "resume" and self.polls > 6:
                self._finish(pid)
        return not self.alive.get(pid, False)

    def _finish(self, pid):
        self.alive[pid] = False
        (self.run_dir / "record" / "summary.json").write_bytes(json.dumps({"failure": "", "real_data": {"clean": True}, "days_snapshotted": 2}).encode("utf-8"))

    def snapshot(self, day):
        directory = self.run_dir / "snapshots" / f"day-{day:02d}"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "meta.json").write_bytes(b"{}")


def test_a_scenario_with_an_interrupt_is_killed_after_its_day_and_resumed(tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setenv("NEKOBOX_DATA_DIR", str(data))
    runs = FakeRuns(data)
    monkeypatch.setattr(runctl, "spawn", runs.spawn)
    monkeypatch.setattr(runctl, "gone", runs.gone)
    monkeypatch.setattr(runctl, "launch_of", lambda run_dir: json.loads((run_dir / "control" / runctl.LAUNCH_FILE).read_bytes())["launch"])
    monkeypatch.setattr(runctl, "exit_code", lambda pid: 0)
    monkeypatch.setattr(runctl, "orchestrator_at_work", lambda run_dir: False)
    # The killed run's stack is still winding down the first two times the patrol asks.
    asked = []
    released = []

    def hold_stack(run_dir):
        asked.append(run_dir.name)
        return None if len(asked) < 3 else type("Lock", (), {"release": lambda self: released.append(1)})()

    monkeypatch.setattr(runctl, "hold_stack", hold_stack)
    # A note left in the lock file by a stack that is gone says nothing either way.
    monkeypatch.setattr(runctl, "stack_holder", lambda run_dir: {"pid": 1})
    monkeypatch.setattr(patrol.snapshots, "latest_resumable", lambda run_dir: (1, {}) if (run_dir / "snapshots" / "day-01").is_dir() else None)
    # The patrol's own way to the system only: ``os.kill`` itself is what other code asks whether a process is alive.
    monkeypatch.setattr(patrol, "os", SimpleNamespace(kill=lambda pid, _signal: (runs.killed.append(pid), runs.alive.update({pid - 4000: False}))[0]))
    ticks = []

    def sleep(_seconds):
        ticks.append(1)
        if len(ticks) == 2:
            runs.snapshot(1)  # day 1 is done while the patrol waits

    scenario = scenarios.parse(_scenario(interrupt={"kill_after_day": 1}))
    result = patrol.run_scenario(scenario, stamp_dir=tmp_path / "stamp", log=lambda _line: None, sleep=sleep)
    assert [arguments[0] for arguments in runs.spawned] == ["run", "resume"]
    assert runs.spawned[1] == ["resume", "--run", "tiny-20261205-000000"] and runs.killed == [4100]
    assert result["interrupted_and_resumed"] is True and result["failure"] == "" and result["real_data_clean"] is True
    # The same run, had its last leg been stopped on request: exit code 4 and no word of failure in the summary.
    monkeypatch.setattr(runctl, "exit_code", lambda pid: 4)
    assert "stopped on request" in patrol.run_outcome(result["run_dir"], exit_code=runctl.exit_code(0))["failure"]
    assert len(asked) == 3 and released == [1], "the run is resumed once its stack's lock could be taken, and the lock is let go"
    written = json.loads((tmp_path / "stamp" / "run_config.json").read_bytes())
    assert written["name"] == "tiny" and written["days"] == 2 and runs.spawned[0][:2] == ["run", "--config"]


def test_a_run_that_ends_before_its_interrupt_or_leaves_no_directory_is_an_error(tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setenv("NEKOBOX_DATA_DIR", str(data))
    runs = FakeRuns(data)
    monkeypatch.setattr(runctl, "spawn", runs.spawn)
    monkeypatch.setattr(runctl, "launch_of", lambda run_dir: json.loads((run_dir / "control" / runctl.LAUNCH_FILE).read_bytes())["launch"])
    monkeypatch.setattr(runctl, "exit_code", lambda pid: 1)
    monkeypatch.setattr(runctl, "gone", lambda pid: True)
    scenario = scenarios.parse(_scenario(interrupt={"kill_after_day": 1}))
    with pytest.raises(patrol.PatrolError, match="before day 1 had a snapshot"):
        patrol.run_scenario(scenario, stamp_dir=tmp_path / "stamp", log=lambda _line: None, sleep=lambda _seconds: None)
    monkeypatch.setattr(runctl, "launch_of", lambda run_dir: "somebody else's")
    monkeypatch.setattr(patrol, "START_WAIT_SECONDS", 0.0)
    with pytest.raises(patrol.PatrolError, match="made no run directory"):
        patrol.run_scenario(scenarios.parse(_scenario(name="other")), stamp_dir=tmp_path / "stamp2", log=lambda _line: None, sleep=lambda _seconds: None)


def test_a_killed_run_whose_stack_never_goes_is_not_resumed(tmp_path, monkeypatch):
    run_dir = tmp_path / "run"
    (run_dir / "record").mkdir(parents=True)
    (run_dir / "record" / "progress.json").write_bytes(json.dumps({"pid": 4242, "state": "running"}).encode("utf-8"))
    killed = []
    monkeypatch.setattr(patrol, "os", SimpleNamespace(kill=lambda pid, _signal: killed.append(pid)))
    monkeypatch.setattr(runctl, "orchestrator_at_work", lambda run_dir: False)
    monkeypatch.setattr(runctl, "hold_stack", lambda run_dir: None)
    monkeypatch.setattr(patrol, "STACK_GONE_WAIT_SECONDS", 0.0)
    with pytest.raises(patrol.PatrolError, match="stack is still there"):
        patrol._kill_orchestrator(run_dir, sleep=lambda _seconds: None, log=lambda _line: None)
    assert killed == [4242]
    (run_dir / "record" / "progress.json").write_bytes(b"{}")
    with pytest.raises(patrol.PatrolError, match="names no orchestrator"):
        patrol._kill_orchestrator(run_dir, sleep=lambda _seconds: None, log=lambda _line: None)


def test_a_baseline_whose_report_an_earlier_version_wrote_is_read_again_before_it_is_compared(patrolled, monkeypatch):
    _go(patrolled, 80.0, {"retention_active": 0.8})
    path = patrolled["data"] / "runs" / "smoke-run1" / "eval" / "report.json"
    earlier = {key: value for key, value in json.loads(path.read_bytes()).items() if key != "format"}
    path.write_bytes(json.dumps(earlier).encode("utf-8"))
    rebuilt = []
    judges = []

    def rebuild_report(run_dir, **kwargs):
        rebuilt.append(run_dir.name)
        judges.append(kwargs.get("prefer"))
        path.write_bytes(json.dumps({**earlier, "format": report_module.REPORT_FORMAT}).encode("utf-8"))
        return {"run": run_dir.name, "judge_used": earlier.get("judge_used")}

    monkeypatch.setattr(patrol.pipeline, "rebuild_report", rebuild_report, raising=False)
    second = _go(patrolled, 60.0, {"retention_active": 0.5})
    # Built again with what is on file, then compared like any other.
    assert rebuilt == ["smoke-run1"] and second["baseline_report_rebuilt"] == "smoke-run1"
    # With the judge the report was made with, not whoever judged most.
    assert judges == [earlier.get("judge_used")]
    assert second["comparison"]["regressions"] == ["retention_active"] and second["exit_code"] == patrol.EXIT_REGRESSION
    third = _go(patrolled, 80.0, {"retention_active": 0.8})
    assert rebuilt == ["smoke-run1"] and "baseline_report_rebuilt" not in third, "a report of this make is read as it is"
    # A run that cannot be read again: the patrol says so and goes on without the comparison.
    path.write_bytes(json.dumps(earlier).encode("utf-8"))

    def broken(run_dir, **_kwargs):
        raise OSError("snapshots are gone")

    monkeypatch.setattr(patrol.pipeline, "rebuild_report", broken, raising=False)
    fourth = _go(patrolled, 60.0, {"retention_active": 0.5})
    assert "could not be built again (OSError: snapshots are gone)" in fourth["comparison_problem"] and "comparison" not in fourth
    # The run went well, and it was compared with nothing: not the same ending as "nothing fell".
    assert fourth["exit_code"] == patrol.EXIT_NOT_COMPARED
    history = [json.loads(line) for line in (patrol.patrol_dir("smoke") / "history.jsonl").read_text("utf-8").splitlines()]
    assert "could not be built again" in history[-1]["comparison_problem"] and history[-1]["exit_code"] == patrol.EXIT_NOT_COMPARED
    # A run that failed keeps the code that says so.
    patrolled["next"]["failure"] = "stack died"
    assert _go(patrolled, 10.0, {"retention_active": 0.1})["exit_code"] == patrol.EXIT_RUN_FAILED


def test_a_baseline_built_again_keeps_its_judge_and_falls_back_when_that_judge_has_nothing_left(tmp_path, monkeypatch):
    run_dir = tmp_path / "smoke-old"
    report_path = tasks_module.eval_dir(run_dir) / report_module.REPORT_JSON
    report_path.parent.mkdir(parents=True)
    asked = []
    left = {"mcp:claude": True}

    def rebuild_report(run_dir, *, judge="auto", prefer=None):
        asked.append(prefer)
        used = prefer if prefer and left.get(prefer) else "model:m"
        report_path.write_bytes(json.dumps({"run": run_dir.name, "format": report_module.REPORT_FORMAT, "judge_used": used}).encode("utf-8"))
        return {"run": run_dir.name, "judge_used": used}

    monkeypatch.setattr(patrol.pipeline, "rebuild_report", rebuild_report)

    def old_report(judge):
        report_path.write_bytes(json.dumps({"run": run_dir.name, "format": 1, "judge_used": judge}).encode("utf-8"))

    # Its verdicts still stand: built again with the judge it was made with, and nothing to say about it.
    old_report("mcp:claude")
    said, result = [], {}
    assert patrol._baseline_report(run_dir, result, said.append)["judge_used"] == "mcp:claude"
    assert asked == ["mcp:claude"] and result["baseline_report_rebuilt"] == run_dir.name
    assert not any("none of the verdicts" in line for line in said)
    # None of them do any more: built with whoever judged most, and the patrol says so.
    left["mcp:claude"] = False
    old_report("mcp:claude")
    said = []
    assert patrol._baseline_report(run_dir, {}, said.append)["judge_used"] == "model:m"
    assert asked[-1] == "mcp:claude" and any("none of the verdicts of mcp:claude" in line for line in said)
    # A report made without a judge prefers none.
    old_report(None)
    patrol._baseline_report(run_dir, {}, said.append)
    assert asked[-1] is None


@pytest.mark.parametrize("name", ["weekly", "release"])
def test_with_their_own_seed_the_days_kept_from_skipping_each_have_a_moment(name):
    # Not drawing "a day without the app" does not by itself put a moment on a day: every slot of it could miss.
    # With the scenario's own seed, every day it keeps has one, so the corrections of those days can be told.
    config = scenarios.load(name).run_config()
    plan = build_plan(config, load_persona(config.persona, calendar=config.calendar))
    kept = set(config.routine.never_skip_days)
    if all(value == 0 for value in config.routine.skip_day_probability):
        kept |= set(range(1, config.days + 1))
    days = {session.day for session in plan.sessions}
    assert kept - set(config.app_closed.away_days) <= days
