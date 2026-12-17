"""The benchmark scenarios: named runs with a purpose, shipped with the code.

A scenario is one JSON file in ``tests/nekobox/scenarios/``:

``name``      what it is called on the command line (and the file's name)
``tier``      ``smoke``, ``weekly``, ``release`` or ``special``
``title``, ``purpose``  what it is and what it tests, for a reader
``expects``   how long it runs and what it costs, as measured
``run``       a complete run configuration (what ``configs/*.json`` hold)
``judge``     whether the model judge runs, and its budget in dollars
``interrupt`` optional: ``{"kill_after_day": n}`` -- the orchestrator is
              killed once day ``n`` has its snapshot, and the run resumed

Three tiers by how often they are meant to run: ``smoke`` (minutes: does the
sandbox still work end to end), ``weekly`` (the regular patrol) and
``release`` (the full 18 days before a release). ``special`` scenarios each
stress one thing.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tests.nekobox import paths
from tests.nekobox.config import RunConfig, RunConfigError, parse_run_config

SCENARIOS_DIR: Path = paths.CODE_DIR / "scenarios"
TIERS = ("smoke", "weekly", "release", "special")
_NAME = re.compile(r"^[a-z0-9_]+$")


class ScenarioError(ValueError):
    """A scenario file is missing or says something impossible."""


@dataclass
class Scenario:
    name: str
    tier: str
    title: str
    purpose: str
    expects: str
    run: dict[str, Any]
    judge: dict[str, Any] = field(default_factory=dict)
    interrupt: dict[str, Any] = field(default_factory=dict)
    path: str = ""

    def run_config(self) -> RunConfig:
        """The scenario's run configuration, checked like any other."""
        try:
            return parse_run_config({**self.run, "name": self.name}, source_path=self.path)
        except RunConfigError as exc:
            raise ScenarioError(f"scenario {self.name!r}: {exc}") from exc

    def describe(self) -> dict[str, Any]:
        config = self.run_config()
        return {
            "name": self.name, "tier": self.tier, "title": self.title, "purpose": self.purpose, "expects": self.expects,
            "days": config.days, "seed": config.seed, "calendar": config.calendar or config.persona,
            "probes": config.probes.enabled, "judge": bool(self.judge.get("enabled")),
            "judge_budget_usd": self.judge.get("budget_usd"), "interrupt": self.interrupt or None,
        }


def parse(raw: Any, *, path: str = "") -> Scenario:
    if not isinstance(raw, dict):
        raise ScenarioError(f"{path or 'scenario'}: not a JSON object")
    name = str(raw.get("name") or "")
    if not _NAME.match(name):
        raise ScenarioError(f"{path or 'scenario'}: 'name' must be lower-case letters, digits and '_'")
    tier = str(raw.get("tier") or "")
    if tier not in TIERS:
        raise ScenarioError(f"scenario {name!r}: 'tier' must be one of {TIERS}")
    for key in ("title", "purpose", "expects"):
        if not str(raw.get(key) or "").strip():
            raise ScenarioError(f"scenario {name!r}: {key!r} is missing: a scenario says what it is for")
    run = raw.get("run")
    if not isinstance(run, dict):
        raise ScenarioError(f"scenario {name!r}: 'run' must be a run configuration object")
    judge = raw.get("judge") or {}
    interrupt = raw.get("interrupt") or {}
    if not isinstance(judge, dict) or not isinstance(interrupt, dict):
        raise ScenarioError(f"scenario {name!r}: 'judge' and 'interrupt' must be objects")
    if not isinstance(judge.get("enabled", False), bool):
        # "false" in quotes is a string, and a string is true: the judge would run and cost money.
        raise ScenarioError(f"scenario {name!r}: 'judge.enabled' must be true or false")
    budget = judge.get("budget_usd", 0.0)
    if isinstance(budget, bool) or not isinstance(budget, (int, float)) or budget < 0:
        raise ScenarioError(f"scenario {name!r}: 'judge.budget_usd' must be a number of dollars, zero or more")
    scenario = Scenario(
        name=name, tier=tier, title=str(raw["title"]), purpose=str(raw["purpose"]), expects=str(raw["expects"]),
        run=run, judge=judge, interrupt=interrupt, path=path,
    )
    config = scenario.run_config()
    if interrupt:
        day = interrupt.get("kill_after_day")
        if isinstance(day, bool) or not isinstance(day, int) or not 1 <= day < config.days:
            raise ScenarioError(f"scenario {name!r}: 'interrupt.kill_after_day' must be a day before the last one")
        if not config.snapshots.enabled:
            raise ScenarioError(f"scenario {name!r}: a run that is killed and resumed needs snapshots")
    return scenario


def names() -> list[str]:
    return sorted(path.stem for path in SCENARIOS_DIR.glob("*.json"))


def load(name: str) -> Scenario:
    if not _NAME.match(name or ""):
        raise ScenarioError(f"no scenario named {name!r}; there are: {names()}")
    path = SCENARIOS_DIR / f"{name}.json"
    if not path.is_file():
        raise ScenarioError(f"no scenario named {name!r}; there are: {names()}")
    try:
        raw = json.loads(path.read_bytes().decode("utf-8"))
    except ValueError as exc:
        raise ScenarioError(f"{path} is not valid JSON: {exc}") from exc
    scenario = parse(raw, path=str(path))
    if scenario.name != name:
        raise ScenarioError(f"{path} names itself {scenario.name!r}; a scenario's name is its file's name")
    return scenario


def describe_all() -> list[dict[str, Any]]:
    order = {tier: index for index, tier in enumerate(TIERS)}
    rows = [load(name).describe() for name in names()]
    return sorted(rows, key=lambda row: (order[row["tier"]], row["name"]))


__all__ = ["SCENARIOS_DIR", "Scenario", "ScenarioError", "TIERS", "describe_all", "load", "names", "parse"]
