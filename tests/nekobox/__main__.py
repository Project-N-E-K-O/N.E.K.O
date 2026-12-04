"""Command line of nekobox: ``python -m tests.nekobox <command>``.

Commands:

- ``run``   -- run a configuration end to end against the real stack
- ``plan``  -- print the session plan a configuration produces (no network, no stack)
- ``check`` -- look at this machine before a run: key file, embedding model, ports

Run from the repository root, with the project environment::

    uv run python -m tests.nekobox run --config one_day
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import sys

from tests.nekobox import keys, paths, realroot
from tests.nekobox.config import RunConfig, RunConfigError, load_run_config
from tests.nekobox.schedule import ScheduleError, build_schedule, summarize
from tests.nekobox.simuser.persona import PersonaError, load_persona


def _load(args: argparse.Namespace) -> RunConfig:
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
    # The overrides go through the same checks as the file they replace.
    return config.validate()


def _print_summary(summary: dict) -> None:
    def line(label: str, value) -> None:
        print(f"  {label:<28}{value}")

    print("")
    print(f"nekobox run {summary['name']!r}: " + ("FAILED: " + summary["failure"] if summary["failure"] else "finished"))
    line("run directory", summary["run_dir"])
    line("simulated time", f"{summary['sim_start']} -> {summary['sim_end']} ({summary['days']} day(s))")
    line("real time", f"{summary['real_seconds'] / 60:.1f} min")
    line("sessions", f"{summary['counts'].get('sessions_ok', 0)} ok, {summary['counts'].get('sessions_failed', 0)} failed")
    line("user messages", summary["counts"].get("user:message", 0))
    line("replies / greetings / proactive", "{} / {} / {}".format(
        summary["counts"].get("assistant:reply", 0),
        summary["counts"].get("assistant:greeting", 0),
        summary["counts"].get("assistant:proactive", 0),
    ))
    simuser = summary["simuser"]
    line("simulated user", f"{simuser['calls']} calls, {simuser['prompt_tokens']} in / {simuser['completion_tokens']} out tokens ({simuser['model']})")
    neko = summary["neko_tokens"]
    line("NEKO side (token tracker)", f"{neko['calls']} calls, {neko['prompt_tokens']} in / {neko['completion_tokens']} out tokens")
    calls = summary["neko_calls"]
    line("NEKO side (HTTP)", f"{calls['total']} external calls, statuses {calls['by_status']}")
    forward = summary["fast_forward"]
    line("fast-forward", f"{forward['jumped_sim_seconds'] / 3600:.1f} simulated hours in {forward['steps']} steps, {forward['real_seconds']:.0f} real s")
    line("truth ledger", summary["ledger"])
    real_data = summary["real_data"]
    unreadable = real_data.get("unreadable_count", 0)
    line("real data untouched", f"{real_data['clean']}" + (f" (check incomplete: {unreadable} unreadable)" if unreadable else ""))
    worked = [row["loop"] for row in summary["loops"] if row["work_log_lines"]]
    line("loops that logged work", ", ".join(worked) or "none")
    print("  summary file: " + summary["run_dir"] + "/record/summary.json")


def cmd_run(args: argparse.Namespace) -> int:
    from tests.nekobox.engine import Engine, EngineError
    from tests.nekobox.stack.process import StackError
    from tests.nekobox.stack.provision import ProvisionError

    config = _load(args)
    engine = None
    try:
        engine = Engine(config)
        summary = asyncio.run(engine.run())
    except KeyboardInterrupt:
        # The run winds itself down and writes its summary before this arrives.
        # One Ctrl-C always gets that far; more of them while it is winding
        # down can cut it short, and then the stack stops on its own.
        where = f" What was recorded until then is in {engine.run_dir}." if engine is not None else ""
        print(f"nekobox: interrupted.{where}", file=sys.stderr)
        return 130
    except (EngineError, keys.KeyError_, PersonaError, RunConfigError, ProvisionError, StackError) as exc:
        # All of these stop a run before the stack starts: a key that is
        # missing, a character or language there is no template for, no free
        # block of ports. Once the stack is up, a failure is caught inside
        # run() and ends in a summary and exit code 1 instead.
        print(f"nekobox: {exc}", file=sys.stderr)
        return 2
    _print_summary(summary)
    if summary["failure"]:
        return 1
    return 0 if summary["real_data"]["clean"] else 3


def cmd_plan(args: argparse.Namespace) -> int:
    config = _load(args)
    sessions = build_schedule(
        config.routine,
        run_start=config.start,
        days=config.days,
        seed=config.seed,
        close_linger_seconds=config.proactive.linger_seconds,
        walk_away_linger_seconds=config.routine.walk_away_linger_seconds,
    )
    for session in sessions:
        print(
            f"day {session.day:>2}  {session.start.strftime('%Y-%m-%d %a %H:%M')}  {session.kind:<10} "
            f"~{session.planned_turns:>2} turns  ends by {session.ending:<9} linger {session.linger_seconds / 60:.0f} min"
        )
    print(json.dumps(summarize(sessions, days=config.days), ensure_ascii=False))
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    from tests.nekobox.engine import EngineError, preflight

    config = _load(args)
    problems = 0
    try:
        persona = load_persona(config.persona)
        for warning in preflight(config, persona):
            print(f"warning: {warning}")
        print(f"persona {persona.id!r}: {persona.length_in_days} days, {len(persona.facts_by_id)} facts, "
              f"{len(persona.corrections())} corrections")
    except (EngineError, PersonaError) as exc:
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
    print(f"key file: {paths.keys_file()}")
    print(f"run data: {paths.runs_dir()}")
    print(f"real application ports listening: {realroot.real_app_ports_in_use() or 'none'}")
    return 1 if problems else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.nekobox", description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name, handler, text in (
        ("run", cmd_run, "run a configuration against the real stack"),
        ("plan", cmd_plan, "print the session plan of a configuration"),
        ("check", cmd_check, "check this machine before a run"),
    ):
        command = commands.add_parser(name, help=text)
        command.add_argument("--config", default="one_day", help="a shipped configuration name or a path to a JSON file")
        command.add_argument("--days", type=int, help="override the number of simulated days")
        command.add_argument("--start", help="override the simulated start, e.g. 2027-03-01T07:30:00")
        command.add_argument("--name", help="override the run name")
        command.add_argument("--seed", type=int, help="override the random seed")
        command.set_defaults(handler=handler)
    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except (RunConfigError, ScheduleError) as exc:
        print(f"nekobox: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
