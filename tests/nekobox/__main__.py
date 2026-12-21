"""Command line of nekobox: ``python -m tests.nekobox <command>``.

Commands:

- ``run``     -- run a configuration end to end against the real stack
- ``resume``  -- go on with a run that stopped, from its latest end-of-day snapshot
- ``status``  -- where a run is: simulated time, sessions done, whether it is alive
- ``stop`` / ``pause`` / ``continue`` -- steer a run that is going
- ``plan``    -- print the session plan a configuration produces (no network, no stack)
- ``check``   -- look at this machine before a run: key file, embedding model, ports
- ``visuals`` -- the picture library: ``plan``, ``render`` (templates), ``generate`` (image model)
- ``mcp``     -- serve the run records to an outside agent over MCP (stdio)
- ``evaluate`` -- evaluate a run: scores, judge tasks, report (``--judge model`` also asks the model judge)
- ``judge`` / ``report`` / ``agreement`` -- the model judge alone; the report built again; two judges compared
- ``ledger-check`` -- the ledger's model spot check alone (new model calls), then the report built again
- ``compare`` -- two runs' reports side by side
- ``scenarios`` -- the named benchmark scenarios
- ``patrol``  -- run a scenario, evaluate it, report, and compare with its baseline, in one go

Run from the repository root, with the project environment::

    uv run python -m tests.nekobox run --config one_day
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import sys

from tests.nekobox import keys, paths, realroot, runctl
from tests.nekobox.config import RunConfig, RunConfigError, load_run_config
from tests.nekobox.schedule import ScheduleError, build_plan, summarize
from tests.nekobox.simuser.persona import PersonaError, load_persona


def _load(args: argparse.Namespace) -> RunConfig:
    if getattr(args, "scenario", None):
        from tests.nekobox.evals import scenarios

        config = scenarios.load(args.scenario).run_config()
    else:
        config = load_run_config(args.config)
    # "is not None", not truthiness: ``--days 0`` is a mistake to report, not an
    # override to drop while the run quietly uses the file's number of days.
    if args.days is not None:
        config.days = args.days
    if args.start is not None:
        try:
            config.start = dt.datetime.fromisoformat(args.start)
        except ValueError as exc:
            raise RunConfigError("--start must be an ISO local datetime such as 2027-03-01T07:30:00") from exc
    if args.name is not None:
        config.name = args.name.strip()
    if args.seed is not None:
        config.seed = args.seed
    if args.route is not None:
        config.neko.free_route = args.route
    if args.proactive_cap is not None:
        config.proactive.max_requests_per_linger = args.proactive_cap
    # The overrides go through the same checks as the file they replace.
    return config.validate()


def _print_summary(summary: dict) -> None:
    def line(label: str, value) -> None:
        print(f"  {label:<32}{value}")

    print("")
    print(f"nekobox run {summary['name']!r}: " + ("FAILED: " + summary["failure"] if summary["failure"] else "finished"))
    line("run directory", summary["run_dir"])
    line("simulated time", f"{summary['sim_start']} -> {summary['sim_end']} ({summary['days']} day(s))")
    line("free tier entry / content", f"{summary.get('free_route')} / {summary.get('content_region')}")
    line("real time", f"{summary['real_seconds'] / 60:.1f} min  {summary.get('real_seconds_by_part')}")
    counts = summary["counts"]
    line("sessions", f"{counts.get('sessions_ok', 0)} ok, {counts.get('sessions_failed', 0)} failed")
    line("user messages / pictures", f"{counts.get('user:message', 0)} / {counts.get('images_sent', 0)}")
    line("replies / greetings / proactive", "{} / {} / {}".format(
        counts.get("assistant:reply", 0), counts.get("assistant:greeting", 0), counts.get("assistant:proactive", 0),
    ))
    line("turns without a reply", f"{counts.get('turns_without_reply', 0)} (rate limited: {counts.get('turns_rate_limited', 0)})")
    line("proactive requests", f"{counts.get('proactive_requests', 0)}, with a screenshot {counts.get('proactive_with_screenshot', 0)}")
    closed = {key.split(":", 1)[1]: value for key, value in counts.items() if key.startswith("app_closed:")}
    line("application started / closed", f"{counts.get('boots', 0)} / {closed or 0}")
    line("days snapshotted", summary.get("days_snapshotted"))
    simuser = summary["simuser"]
    line("simulated user", f"{simuser['calls']} calls, {simuser['prompt_tokens']} in / {simuser['completion_tokens']} out tokens ({simuser['model']})")
    if simuser.get("messages") is not None:
        share = simuser.get("cache_read_share")
        line("  her messages / moments", f"{simuser['messages']} in {simuser.get('moments')} moment(s); left by {simuser.get('moments_by_how')}")
        line("  cache read / misses / cost", f"{'-' if share is None else f'{share:.1%}'} / {simuser.get('cache_misses')} / ${simuser.get('cost_usd')}")
    neko = summary["neko_tokens"]
    line("NEKO side (token tracker)", f"{neko['calls']} calls, {neko['prompt_tokens']} in / {neko['completion_tokens']} out tokens")
    calls = summary["neko_calls"]
    line("NEKO side (HTTP)", f"{calls['total']} external calls, statuses {calls['by_status']}")
    forward = summary["fast_forward"]
    line("fast-forward", f"{forward['jumped_sim_seconds'] / 3600:.1f} simulated hours in {forward['steps']} steps, {forward['real_seconds']:.0f} real s")
    line("truth ledger", summary["ledger"])
    line("memory", summary["memory_evidence"].get("counts"))
    foreign = summary["prompt_evidence"].get("window_titles_not_from_library")
    line("window titles not from library", foreign if foreign else "none")
    real_data = summary["real_data"]
    unreadable = real_data.get("unreadable_count", 0)
    line("real data untouched", f"{real_data['clean']}" + (f" (check incomplete: {unreadable} unreadable)" if unreadable else ""))
    line("real application's ports", summary.get("connections_to_real_application_ports") or "never connected to")
    worked = [row["loop"] for row in summary["loops"] if row["work_log_lines"]]
    line("loops that logged work", ", ".join(worked) or "none")
    print("  summary file: " + summary["run_dir"] + "/record/summary.json")


def _run_engine(engine_factory) -> int:
    from tests.nekobox.engine import EngineError
    from tests.nekobox.snapshots import SnapshotError
    from tests.nekobox.stack.process import StackError
    from tests.nekobox.stack.provision import ProvisionError
    from tests.nekobox.visuals.library import VisualsError

    engine = None
    try:
        engine = engine_factory()
        summary = asyncio.run(engine.run())
    except KeyboardInterrupt:
        # The run winds itself down and writes its summary before this arrives.
        # One Ctrl-C always gets that far; more of them while it is winding
        # down can cut it short, and then the stack stops on its own.
        where = f" What was recorded until then is in {engine.run_dir}." if engine is not None else ""
        print(f"nekobox: interrupted.{where}", file=sys.stderr)
        return 130
    except (
        EngineError, keys.KeyError_, PersonaError, RunConfigError, ProvisionError, StackError, SnapshotError, VisualsError,
    ) as exc:
        # All of these stop a run before the stack starts: a key that is
        # missing, a character or language there is no template for, no free
        # block of ports. Once the stack is up, a failure is caught inside
        # run() and ends in a summary and exit code 1 instead.
        print(f"nekobox: {exc}", file=sys.stderr)
        return 2
    _print_summary(summary)
    # A stop that was asked for and carried out. One after which the stack could not be stopped is a
    # failure like any other, and falls through to the next line.
    if summary.get("stopped_on_request") and not summary.get("stack_left_running"):
        return 4
    if summary["failure"]:
        return 1
    return 0 if summary["real_data"]["clean"] else 3


def cmd_run(args: argparse.Namespace) -> int:
    from tests.nekobox.engine import Engine

    config = _load(args)
    return _run_engine(lambda: Engine(config))


def cmd_resume(args: argparse.Namespace) -> int:
    from tests.nekobox.engine import Engine

    run_dir = runctl.resolve_run_dir(args.run)
    if runctl.orchestrator_at_work(run_dir):
        progress = runctl.read_progress(run_dir)
        print(f"nekobox: run {run_dir.name} is still going (pid {progress.get('pid')}); stop it first", file=sys.stderr)
        return 2
    return _run_engine(lambda: Engine.for_resume(run_dir))


def cmd_status(args: argparse.Namespace) -> int:
    if args.run:
        print(json.dumps(runctl.read_progress(runctl.resolve_run_dir(args.run)), ensure_ascii=False, indent=2))
        return 0
    for run_dir in runctl.list_run_dirs():
        progress = runctl.read_progress(run_dir)
        print(
            f"{run_dir.name:<44} {progress.get('state', '?'):<12} day {progress.get('sim_day', '?')}/{progress.get('days', '?')}"
            f"  {progress.get('sim_time', '')}"
        )
    return 0


def cmd_flag(args: argparse.Namespace) -> int:
    run_dir = runctl.resolve_run_dir(args.run)
    if args.command == "continue":
        cleared = runctl.clear_flag(run_dir, "pause")
        print(f"{run_dir.name}: " + ("pause flag removed" if cleared else "was not paused"))
    else:
        print(f"{run_dir.name}: {args.command} flag set at {runctl.set_flag(run_dir, args.command, note='command line')}")
    return 0


def cmd_plan(args: argparse.Namespace) -> int:
    config = _load(args)
    plan = build_plan(config, load_persona(config.persona, calendar=config.calendar))
    kept_ids = {session.session_id for session in plan.sessions}
    for session in plan.drawn:
        notes = ""
        for item in plan.downtimes:
            if item.session_id != session.session_id:
                continue
            if item.kind == "restart":
                notes += f"  [restart {item.at_seconds / 60:.0f} min in, back by itself in {item.downtime_seconds / 60:.0f} min]"
            elif item.timed:
                notes += (
                    f"  [crash {item.at_seconds / 60:.0f} min in; she opens it again {item.downtime_seconds / 60:.0f} min "
                    "later if she is at the screen, else when she next opens it]"
                )
            else:
                notes += f"  [then {item.kind}" + (f" ({item.how})" if item.how else "") + (
                    f" until {item.until:%m-%d %H:%M}]" if item.until else "]"
                )
        dropped = "" if session.session_id in kept_ids else "  [does not happen: she is away]"
        home = " at home" if session.day in plan.home else ""
        print(
            f"day {session.day:>2}  {session.start.strftime('%Y-%m-%d %a %H:%M')}  {session.kind:<12}{home:<8}"
            f"{notes}{dropped}"
        )
    print(json.dumps(summarize(plan.sessions, days=config.days, downtimes=plan.downtimes), ensure_ascii=False))
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    from tests.nekobox.engine import EngineError, preflight
    from tests.nekobox.visuals.library import Library, VisualsError

    config = _load(args)
    problems = 0
    try:
        persona = load_persona(config.persona, calendar=config.calendar)
        for warning in preflight(config, persona):
            print(f"warning: {warning}")
        print(f"persona {persona.id!r}: {persona.length_in_days} days, {len(persona.facts_by_id)} facts, "
              f"{len(persona.corrections())} corrections")
        if config.calendar and config.calendar != config.persona:
            print(f"picture library: not used with calendar {config.calendar!r}")
        else:
            library = Library(persona)
            print(f"picture library: {json.dumps(library.summary(), ensure_ascii=False)}")
    except (EngineError, PersonaError, VisualsError) as exc:
        print(f"problem: {exc}")
        problems += 1
    try:
        model = keys.resolve_model_config(
            provider=config.simuser.provider, model=config.simuser.model,
            key_source=config.simuser.key_source, max_tokens=config.simuser.max_tokens, timeout=config.simuser.timeout,
        )
        print(f"simulated user model: {model.summary()}")
    except keys.KeyError_ as exc:
        print(f"problem: {exc}")
        problems += 1
    print(f"free tier entry: {config.neko.free_route}; content region: {config.neko.content_region}")
    print(f"key file: {paths.keys_file()}")
    print(f"run data: {paths.runs_dir()}")
    print(f"real application ports listening: {realroot.real_app_ports_in_use() or 'none'}")
    return 1 if problems else 0


def cmd_visuals(args: argparse.Namespace) -> int:
    from pathlib import Path

    from tests.nekobox.visuals import generate
    from tests.nekobox.visuals.library import Library, VisualsError

    try:
        persona = load_persona(args.persona)
        library = Library(persona, directory=Path(args.library).expanduser() if args.library else None)
        if args.action == "render":
            drawn = library.render_templates()
            print(json.dumps({"drawn": drawn, **library.summary()}, ensure_ascii=False, indent=2))
            return 0
        plan = generate.plan(
            library, model=args.model, quality=args.quality, only=args.only, force=args.force,
            describe_pictures=not args.no_describe,
        )
        if args.action == "plan":
            print(json.dumps(
                {**library.summary(), "generation": plan.to_dict(), "spent_so_far": generate.library_cost(library.directory)},
                ensure_ascii=False, indent=2,
            ))
            return 0
        if not args.yes:
            print(
                f"nekobox: this would ask {args.model} for {len(plan.todo)} pictures, about ${plan.estimate_usd:.2f}. "
                "Nothing was sent. Say --yes to do it.", file=sys.stderr,
            )
            return 2
        result = asyncio.run(generate.generate(
            library, model=args.model, quality=args.quality, budget_usd=args.budget, only=args.only, force=args.force,
            describe_pictures=not args.no_describe,
        ))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1 if result["stopped"] else 0
    except (PersonaError, VisualsError, generate.GenerateError, keys.KeyError_) as exc:
        print(f"nekobox: {exc}", file=sys.stderr)
        return 2


def cmd_mcp(args: argparse.Namespace) -> int:
    from tests.nekobox import mcp_server

    mcp_server.main()
    return 0


def _judge_settings(args: argparse.Namespace):
    from tests.nekobox.evals import judge_model

    settings = judge_model.JudgeSettings(model=args.judge_model or "", budget_usd=args.budget)
    if getattr(args, "kinds", None):
        settings.kinds = tuple(args.kinds)
    return settings


def _print_scores(result: dict) -> None:
    scores = result["scores"]
    print(f"nekobox evaluation of {result['run']}: total {scores['total']} (judge used: {result.get('judge_used') or 'none'})")
    for name, value in scores["parts"].items():
        shown = "-" if value is None else f"{100 * value:.1f}%"
        print(f"  {name:<22}{shown:>8}  ({scores['basis'].get(name, '')})")
    print(f"  report: {result['report']['markdown']}")


def cmd_evaluate(args: argparse.Namespace) -> int:
    from tests.nekobox.evals import pipeline

    run_dir = runctl.resolve_run_dir(args.run)
    result = pipeline.evaluate_run(
        run_dir, judge=_judge_settings(args) if args.judge == "model" else None, use_vectors=not args.no_vectors,
        ledger_spot_check=False if args.no_ledger_check else None,
    )
    _print_scores(result)
    return 0


def cmd_judge(args: argparse.Namespace) -> int:
    from tests.nekobox.evals import judge_model, pipeline

    run_dir = runctl.resolve_run_dir(args.run)
    done = asyncio.run(judge_model.run(run_dir, _judge_settings(args), limit=args.limit))
    print(json.dumps(done, ensure_ascii=False, indent=2))
    _print_scores(pipeline.rebuild_report(run_dir))
    return 1 if done["tasks_failed"] or done["stopped"] else 0


def cmd_ledger_check(args: argparse.Namespace) -> int:
    from tests.nekobox.evals import pipeline

    run_dir = runctl.resolve_run_dir(args.run)
    done = pipeline.check_ledger(run_dir, model=args.judge_model or "", budget_usd=args.budget)
    if done is None:
        return 2
    print(json.dumps(done, ensure_ascii=False, indent=2))
    _print_scores(pipeline.rebuild_report(run_dir))
    return 1 if done["failed"] or done["stopped"] else 0


def cmd_report(args: argparse.Namespace) -> int:
    from tests.nekobox.evals import pipeline

    _print_scores(pipeline.rebuild_report(runctl.resolve_run_dir(args.run), judge=args.judge or "auto"))
    return 0


def cmd_agreement(args: argparse.Namespace) -> int:
    from tests.nekobox.evals import tasks as judge_tasks

    run_dir = runctl.resolve_run_dir(args.run)
    known = sorted(judge_tasks.judges(run_dir))
    if args.judges:
        first, second = args.judges
    elif len(known) == 2:
        first, second = known
    else:
        print(f"nekobox: name two judges with --judges; this run has: {known}", file=sys.stderr)
        return 2
    print(json.dumps(judge_tasks.agreement(run_dir, first, second), ensure_ascii=False, indent=2))
    return 0


def cmd_compare(args: argparse.Namespace) -> int:
    from tests.nekobox.evals import report as report_module
    from tests.nekobox.evals import tasks as judge_tasks

    new, old = runctl.resolve_run_dir(args.run), runctl.resolve_run_dir(args.against)
    result = report_module.compare(report_module.read(new), report_module.read(old))
    directory = judge_tasks.eval_dir(new)
    (directory / "compare.json").write_bytes(json.dumps(result, ensure_ascii=False, indent=1).encode("utf-8"))
    (directory / "compare.md").write_bytes(report_module.comparison_markdown(result).encode("utf-8"))
    print(report_module.comparison_markdown(result))
    print(f"written to {directory / 'compare.md'}")
    return 0


def cmd_scenarios(args: argparse.Namespace) -> int:
    from tests.nekobox.evals import patrol, scenarios

    for row in scenarios.describe_all():
        print(f"{row['name']:<20}{row['tier']:<9}{row['days']:>3} day(s)  baseline: {patrol.read_baseline(row['name']) or '-'}")
        print(f"    {row['title']}: {row['purpose']}")
        print(f"    {row['expects']}")
    return 0


def cmd_patrol(args: argparse.Namespace) -> int:
    from tests.nekobox.evals import patrol

    try:
        result = patrol.patrol(
            args.scenario, judge=args.judge, judge_model_name=args.judge_model or "", existing_run=args.run or "",
            baseline=args.baseline or "", set_baseline=args.set_baseline,
        )
    except patrol.PatrolError as exc:
        print(f"nekobox: {exc}", file=sys.stderr)
        return patrol.EXIT_RUN_FAILED
    if result.get("scores"):
        _print_scores(result)
    comparison = result.get("comparison")
    if comparison:
        print(f"  against {comparison['old']}: total {comparison['total']['new']} vs {comparison['total']['old']}; fell: {comparison['regressions'] or 'nothing'}")
    elif result.get("baseline_set"):
        print(f"  no baseline before this patrol; {result['baseline_set']} is the baseline now")
    print(f"  patrol record: {result['patrol_dir']}  (exit code {result['exit_code']})")
    return int(result["exit_code"])


def main(argv: list[str] | None = None) -> int:
    from tests.nekobox.visuals import generate as visuals_generate

    parser = argparse.ArgumentParser(prog="python -m tests.nekobox", description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name, handler, text in (
        ("run", cmd_run, "run a configuration against the real stack"),
        ("plan", cmd_plan, "print the session plan of a configuration"),
        ("check", cmd_check, "check this machine before a run"),
    ):
        command = commands.add_parser(name, help=text)
        command.add_argument("--config", default="one_day", help="a shipped configuration name or a path to a JSON file")
        command.add_argument("--scenario", help="a benchmark scenario's run configuration, instead of --config")
        command.add_argument("--days", type=int, help="override the number of simulated days")
        command.add_argument("--start", help="override the simulated start, e.g. 2027-03-01T07:30:00")
        command.add_argument("--name", help="override the run name")
        command.add_argument("--seed", type=int, help="override the random seed")
        command.add_argument("--route", help="override the free tier's entry: auto, mainland or overseas")
        command.add_argument(
            "--proactive-cap", type=int, dest="proactive_cap",
            help="override the cap on proactive requests per idle window (0: none, as on the page)",
        )
        command.set_defaults(handler=handler)
    resume = commands.add_parser("resume", help="go on with a stopped run from its latest end-of-day snapshot")
    resume.add_argument("--run", required=True, help="the run's directory name under the runs directory")
    resume.set_defaults(handler=cmd_resume)
    status = commands.add_parser("status", help="where a run is; without --run, one line per run")
    status.add_argument("--run", help="the run's directory name")
    status.set_defaults(handler=cmd_status)
    for name, text in (
        ("stop", "make a run wind down at its next safe point (it can be resumed)"),
        ("pause", "make a run wait at its next safe point"),
        ("continue", "let a paused run go on"),
    ):
        flag = commands.add_parser(name, help=text)
        flag.add_argument("--run", required=True, help="the run's directory name")
        flag.set_defaults(handler=cmd_flag)
    visuals = commands.add_parser("visuals", help="the picture library")
    visuals.add_argument("action", choices=("plan", "render", "generate"))
    visuals.add_argument("--persona", default="xiaoman")
    visuals.add_argument("--library", help="library directory (default: <data dir>/visuals/<persona>)")
    visuals.add_argument("--model", default=visuals_generate.DEFAULT_MODEL)
    visuals.add_argument("--quality", default=visuals_generate.DEFAULT_QUALITY)
    visuals.add_argument("--budget", type=float, default=visuals_generate.DEFAULT_BUDGET_USD, help="most US dollars to spend")
    visuals.add_argument("--only", action="append", help="generate only this scene (repeatable)")
    visuals.add_argument("--force", action="store_true", help="make a picture again even if it is in the library")
    visuals.add_argument("--no-describe", action="store_true", help="do not ask a vision model what each picture shows")
    visuals.add_argument("--yes", action="store_true", help="really call the image model (generate does nothing without it)")
    visuals.set_defaults(handler=cmd_visuals)
    mcp = commands.add_parser("mcp", help="serve run records over MCP on stdio")
    mcp.set_defaults(handler=cmd_mcp)

    def judge_options(command: argparse.ArgumentParser) -> None:
        command.add_argument("--judge-model", dest="judge_model", help="the judge's model; default: the key file's judge_model, else gpt-6.2-sol")
        command.add_argument("--budget", type=float, default=3.0, help="most US dollars the model judge may spend in this pass")

    evaluate = commands.add_parser("evaluate", help="evaluate a run: scores, judge tasks, report")
    evaluate.add_argument("--run", required=True, help="the run's directory name")
    evaluate.add_argument("--judge", choices=("none", "model"), default="none", help="also ask the model judge (needs a key)")
    evaluate.add_argument("--no-vectors", action="store_true", help="do not load the embedding model (duplicates are then found by words only)")
    evaluate.add_argument(
        "--no-ledger-check", action="store_true", dest="no_ledger_check",
        help="with --judge model: do not put a sample of her messages to the model to check the ledger",
    )
    judge_options(evaluate)
    evaluate.set_defaults(handler=cmd_evaluate)
    judge = commands.add_parser("judge", help="let the model judge the tasks of an evaluated run that it has not judged yet")
    judge.add_argument("--run", required=True)
    judge.add_argument("--kinds", nargs="+", help="only these kinds of task")
    judge.add_argument("--limit", type=int, help="at most this many tasks")
    judge_options(judge)
    judge.set_defaults(handler=cmd_judge)
    ledger = commands.add_parser("ledger-check", help="the ledger's model spot check alone (new model calls), then the report again")
    ledger.add_argument("--run", required=True)
    ledger.add_argument("--judge-model", dest="judge_model", help="the model; default: the key file's judge_model, else gpt-6.2-sol")
    ledger.add_argument("--budget", type=float, default=1.0, help="most US dollars the spot check may spend in this pass")
    ledger.set_defaults(handler=cmd_ledger_check)
    report = commands.add_parser("report", help="build a run's report again, e.g. after an outside judge handed in verdicts")
    report.add_argument("--run", required=True)
    report.add_argument("--judge", help="whose verdicts the scores use, e.g. mcp:claude; default the model judge")
    report.set_defaults(handler=cmd_report)
    agreement = commands.add_parser("agreement", help="how far two judges agree on a run")
    agreement.add_argument("--run", required=True)
    agreement.add_argument("--judges", nargs=2, metavar=("A", "B"), help="e.g. model:gpt-6.2-sol mcp:claude")
    agreement.set_defaults(handler=cmd_agreement)
    compare = commands.add_parser("compare", help="two runs' reports side by side")
    compare.add_argument("--run", required=True)
    compare.add_argument("--against", required=True, help="the baseline run")
    compare.set_defaults(handler=cmd_compare)
    listing = commands.add_parser("scenarios", help="list the benchmark scenarios")
    listing.set_defaults(handler=cmd_scenarios)
    patrol = commands.add_parser("patrol", help="run a scenario, evaluate, report and compare with its baseline")
    patrol.add_argument("--scenario", required=True, help="a scenario name, see `scenarios`")
    patrol.add_argument("--judge", choices=("scenario", "none", "model"), default="scenario", help="the model judge: as the scenario says, never, or always")
    patrol.add_argument("--judge-model", dest="judge_model")
    patrol.add_argument("--run", help="patrol a run that is already there instead of starting one")
    patrol.add_argument("--baseline", help="compare with this run instead of the scenario's baseline")
    patrol.add_argument("--set-baseline", action="store_true", dest="set_baseline", help="make this patrol's run the scenario's baseline")
    patrol.set_defaults(handler=cmd_patrol)
    args = parser.parse_args(argv)
    from tests.nekobox.evals.scenarios import ScenarioError
    from tests.nekobox.evals.tasks import TaskError

    try:
        return args.handler(args)
    except (RunConfigError, ScheduleError, PersonaError, runctl.RunControlError, ScenarioError, TaskError, keys.KeyError_) as exc:
        print(f"nekobox: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
