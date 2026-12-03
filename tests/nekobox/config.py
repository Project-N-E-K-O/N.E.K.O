"""The run configuration: one JSON file describes one nekobox run.

Everything a run needs to be repeated is in the file: the simulated start
date and length, the random seed, which persona plays the user, which models
each side uses and where their keys come from, the daily routine, and how
fast-forward behaves. Keys themselves are never in the file; ``key_source``
only names where to read them (see ``tests/nekobox/keys.py``).

Shipped configurations live in ``tests/nekobox/configs/``.
"""
from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, get_args, get_origin, get_type_hints

from tests.nekobox import paths
from tests.nekobox.llm import FORBIDDEN_EXTRA_BODY_KEYS


class RunConfigError(ValueError):
    """The run configuration file is missing something or says something impossible."""


@dataclass
class SimUserModel:
    provider: str = "openai"
    #: Empty means "the model the key source names" (``sim_user_model``).
    model: str = ""
    #: Where the key AND its base URL come from; see ``tests/nekobox/keys.py``.
    #: There is deliberately no base-URL field here: a run configuration
    #: cannot send somebody's key to a host of its own choosing.
    key_source: dict[str, Any] = field(default_factory=lambda: {"file_section": "openai"})
    #: Upper bound on one reply. A message is a few dozen tokens; the bound is
    #: there so that a model gone wrong cannot write (and bill) without end.
    max_tokens: int = 2048
    timeout: float = 90.0
    extra_body: dict[str, Any] = field(default_factory=dict)


@dataclass
class NekoSide:
    """The stack under test. The defaults are the product's free tier."""

    core_api: str = "free"
    assist_api: str = "free"
    character_name: str = "奈奈"
    language: str = "zh-CN"
    #: Extra keys merged into the provisioned core_config.json (rarely needed).
    core_config_overrides: dict[str, Any] = field(default_factory=dict)


@dataclass
class Routine:
    """How the simulated user's day is laid out, in the machine's local time."""

    wake_time: str = "07:40"
    morning_chat_window: tuple[str, str] = ("07:50", "08:40")
    morning_turns: tuple[int, int] = (3, 6)
    morning_probability: float = 0.85
    noon_chat_window: tuple[str, str] = ("12:10", "13:20")
    noon_turns: tuple[int, int] = (2, 5)
    noon_probability: float = 0.35
    evening_chat_window: tuple[str, str] = ("20:00", "22:10")
    evening_turns: tuple[int, int] = (10, 18)
    evening_probability: float = 0.95
    late_night_window: tuple[str, str] = ("23:40", "01:30")
    late_night_turns: tuple[int, int] = (3, 8)
    late_night_probability: float = 0.2
    #: Chance that the user does not open the app at all on a given day.
    skip_day_probability: float = 0.07
    #: Days (1-based) that are never skipped: the first day, so a run starts with a conversation.
    never_skip_days: tuple[int, ...] = (1,)
    #: Share of sessions that end by walking away (silence) instead of closing the window.
    walk_away_probability: float = 0.35
    #: How long the window then stays open with nobody typing (simulated
    #: seconds). Longer than the server's 30-minute idle threshold on purpose.
    walk_away_linger_seconds: tuple[float, float] = (2100.0, 5400.0)


@dataclass
class Speed:
    """How simulated time passes inside and between sessions."""

    #: A product timer counts as a wake point when it was asked for with at least this delay.
    wake_min_delay: float = 30.0
    #: Wake points this close together are taken in one step.
    coalesce_seconds: float = 1.0
    #: Seconds the user takes to read NEKO's reply, per character, and bounds.
    read_seconds_per_char: float = 0.06
    read_seconds_bounds: tuple[float, float] = (2.0, 25.0)
    #: Seconds the user takes to type, per character, and bounds.
    type_seconds_per_char: float = 0.45
    type_seconds_bounds: tuple[float, float] = (3.0, 60.0)
    #: Real seconds to wait for one NEKO reply before the turn counts as failed.
    turn_timeout_real_seconds: float = 240.0
    #: Real seconds one fast-forward call may take before it is reported as stuck.
    advance_max_real_seconds: float = 1800.0


@dataclass
class Proactive:
    """The headless stand-in for the frontend's proactive-chat timer."""

    enabled: bool = True
    base_interval_seconds: float = 15.0
    enabled_modes: tuple[str, ...] = ("video", "music", "meme")
    #: Chance the simulated user answers a proactive message while she is still
    #: at the screen. After walking away she answers none.
    reply_probability: float = 0.35
    #: After a session's last turn, how long the window stays open with the
    #: user idle (simulated seconds), giving proactive chat room to fire.
    linger_seconds: tuple[float, float] = (120.0, 900.0)
    #: Cap on proactive requests per lingering period. The page has no such
    #: cap; an unanswered request is delivered every time, so this bounds how
    #: many unanswered messages (and model calls) one idle window produces.
    max_requests_per_linger: int = 3


@dataclass
class Record:
    #: Save the body of every model request the stack sends (prompts included).
    prompts: bool = True


#: The highest offset :meth:`Ports.plan` adds to its base.
PORT_SPAN = 63


@dataclass
class Ports:
    """Loopback ports of the stack under test, away from the application's 48911-48963."""

    base: int = 47900

    def plan(self, base: int | None = None) -> dict[str, int]:
        start = self.base if base is None else base
        return {
            "main": start + 11,
            "memory": start + 12,
            "monitor": start + 13,
            "commenter": start + 14,
            "tool": start + 15,
            "user_plugin": start + 16,
            "control": start + 19,
            "zmq_session_pub": start + 61,
            "zmq_agent_push": start + 62,
            "zmq_analyze_push": start + PORT_SPAN,
        }


@dataclass
class RunConfig:
    name: str
    start: dt.datetime
    days: int = 1
    seed: int = 20261203
    persona: str = "xiaoman"
    greeting: bool = True
    simuser: SimUserModel = field(default_factory=SimUserModel)
    neko: NekoSide = field(default_factory=NekoSide)
    routine: Routine = field(default_factory=Routine)
    speed: Speed = field(default_factory=Speed)
    proactive: Proactive = field(default_factory=Proactive)
    record: Record = field(default_factory=Record)
    ports: Ports = field(default_factory=Ports)
    source_path: str = ""

    def to_record(self) -> dict[str, Any]:
        """The configuration as it goes into the run record. Holds no secret."""
        from dataclasses import asdict

        data = asdict(self)
        data["start"] = self.start.isoformat(timespec="seconds")
        return data

    def validate(self) -> "RunConfig":
        """Check what a file and a command-line override can both set. Returns self.

        Every way of building a configuration ends here, so an override cannot
        slip in a value the file would have been refused for.
        """
        name = self.name
        if not name or name in (".", "..") or any(ch in name for ch in _NAME_FORBIDDEN):
            # The name becomes a directory below the runs directory, nothing else.
            raise RunConfigError("'name' must be a short name usable as a directory name (no path separators, no spaces)")
        if self.days < 1:
            raise RunConfigError("'days' must be at least 1")
        if self.start.tzinfo is not None:
            raise RunConfigError("'start' is local time and takes no UTC offset")
        max_tokens = self.simuser.max_tokens
        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens < 1:
            raise RunConfigError("'simuser.max_tokens' must be a positive whole number: every model call has an output limit")
        for section_name, section in (("routine", self.routine), ("speed", self.speed), ("proactive", self.proactive)):
            for key, hint in get_type_hints(type(section)).items():
                # A pair of numbers is a range (turns, seconds); a pair of strings is a
                # time window, which may run past midnight and has no such order.
                if get_origin(hint) is tuple and get_args(hint) in ((int, int), (float, float)):
                    low, high = getattr(section, key)
                    if low > high:
                        raise RunConfigError(
                            f"'{section_name}.{key}' is a range from low to high; {[low, high]} has them the wrong way round"
                        )
        timeout = self.simuser.timeout
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not timeout >= 1.0:
            raise RunConfigError("'simuser.timeout' must be a number of seconds, at least 1")
        if not isinstance(self.simuser.key_source, dict):
            raise RunConfigError("'simuser.key_source' must be an object")
        base = self.ports.base
        if isinstance(base, bool) or not isinstance(base, int) or not 1 <= base <= 65535 - PORT_SPAN:
            raise RunConfigError(f"'ports.base' must be a whole number from 1 to {65535 - PORT_SPAN}, so that every planned port fits")
        extra_body = self.simuser.extra_body
        if not isinstance(extra_body, dict):
            raise RunConfigError("'simuser.extra_body' must be an object")
        refused = sorted(key for key in extra_body if key in FORBIDDEN_EXTRA_BODY_KEYS)
        if refused:
            raise RunConfigError(f"'simuser.extra_body' must not set {refused}: nekobox never sends a temperature")
        return self


#: Characters a run name may not contain: path separators, what Windows refuses in a file name, spaces.
_NAME_FORBIDDEN = '\\/:*?"<>| '


def _whole_number(value: Any, key: str) -> int:
    """An integer out of a configuration value; anything else is a configuration error."""
    if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
        raise RunConfigError(f"{key!r} must be a whole number, not {value!r}")
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise RunConfigError(f"{key!r} must be a whole number, not {value!r}") from exc


def _checked(hint: Any, value: Any, where: str) -> Any:
    """``value`` as the field declared ``hint`` wants it, or a configuration error naming ``where``.

    Goes by the declaration, down to the items of a list: ``tuple[int, int]``
    takes exactly two whole numbers, ``tuple[str, ...]`` any number of strings.
    A value of the wrong kind is refused here instead of surfacing later as a
    TypeError, ValueError or IndexError somewhere in the run.
    """
    origin = get_origin(hint)
    if origin is tuple:
        if not isinstance(value, (list, tuple)):
            raise RunConfigError(f"'{where}' must be a list, not {value!r}")
        item_hints = get_args(hint)
        if len(item_hints) == 2 and item_hints[1] is Ellipsis:
            item_hints = (item_hints[0],) * len(value)
        elif len(value) != len(item_hints):
            raise RunConfigError(f"'{where}' must have exactly {len(item_hints)} items, not {len(value)}: {list(value)!r}")
        return tuple(_checked(item_hint, item, f"{where}[{index}]") for index, (item_hint, item) in enumerate(zip(item_hints, value)))
    if origin is dict:
        kind, fits = "an object", isinstance(value, dict)
    elif hint is bool:
        kind, fits = "true or false", isinstance(value, bool)
    elif hint is int:
        kind, fits = "a whole number", isinstance(value, int) and not isinstance(value, bool)
    elif hint is float:
        kind, fits = "a number", isinstance(value, (int, float)) and not isinstance(value, bool)
    elif hint is str:
        kind, fits = "a string", isinstance(value, str)
    else:
        return value
    if not fits:
        raise RunConfigError(f"'{where}' must be {kind}, not {value!r}")
    return value


def _tupled(section_cls: type, values: dict[str, Any], name: str) -> dict[str, Any]:
    """Check each value of a section against its field's declaration; lists become tuples where one is wanted."""
    hints = get_type_hints(section_cls)
    out: dict[str, Any] = {}
    for key, value in values.items():
        if key not in hints:
            raise RunConfigError(f"unknown key {key!r} in section {section_cls.__name__}")
        out[key] = _checked(hints[key], value, f"{name}.{key}")
    return out


def _section(section_cls: type, raw: Any, name: str):
    if raw is None:
        return section_cls()
    if not isinstance(raw, dict):
        raise RunConfigError(f"section {name!r} must be an object")
    return section_cls(**_tupled(section_cls, raw, name))


def parse_run_config(raw: dict[str, Any], *, source_path: str = "") -> RunConfig:
    if not isinstance(raw, dict):
        raise RunConfigError("run configuration must be a JSON object")
    known = {
        "name", "start", "days", "seed", "persona", "greeting",
        "simuser", "neko", "routine", "speed", "proactive", "record", "ports",
    }
    unknown = sorted(key for key in raw if key not in known and not key.startswith("_"))
    if unknown:
        raise RunConfigError(f"unknown top-level keys: {unknown}")
    try:
        start = dt.datetime.fromisoformat(str(raw["start"]))
    except (KeyError, ValueError) as exc:
        raise RunConfigError("'start' must be an ISO local datetime such as 2027-03-01T07:30:00") from exc
    config = RunConfig(
        # get(..., ""), not "or": false, 0 and [] are wrong types to report, not missing names.
        name=_checked(str, raw.get("name", ""), "name").strip(),
        start=start,
        days=_whole_number(raw.get("days", 1), "days"),
        seed=_whole_number(raw.get("seed", 20261203), "seed"),
        persona=_checked(str, raw.get("persona", "xiaoman"), "persona"),
        # Not bool(...): the string "false" is true.
        greeting=_checked(bool, raw.get("greeting", True), "greeting"),
        simuser=_section(SimUserModel, raw.get("simuser"), "simuser"),
        neko=_section(NekoSide, raw.get("neko"), "neko"),
        routine=_section(Routine, raw.get("routine"), "routine"),
        speed=_section(Speed, raw.get("speed"), "speed"),
        proactive=_section(Proactive, raw.get("proactive"), "proactive"),
        record=_section(Record, raw.get("record"), "record"),
        ports=_section(Ports, raw.get("ports"), "ports"),
        source_path=source_path,
    )
    return config.validate()


def load_run_config(path_or_name: str) -> RunConfig:
    """Load a run configuration by path, or by the name of a shipped one."""
    candidate = Path(path_or_name)
    if not candidate.exists():
        shipped = paths.RUN_CONFIGS_DIR / f"{path_or_name}.json"
        if not shipped.exists():
            raise RunConfigError(f"no run configuration at {path_or_name!r} or {shipped}")
        candidate = shipped
    try:
        raw = json.loads(candidate.read_bytes().decode("utf-8"))
    except ValueError as exc:
        raise RunConfigError(f"{candidate} is not valid JSON: {exc}") from exc
    return parse_run_config(raw, source_path=str(candidate))


__all__ = [
    "NekoSide",
    "Ports",
    "Proactive",
    "Record",
    "Routine",
    "RunConfig",
    "RunConfigError",
    "SimUserModel",
    "Speed",
    "load_run_config",
    "parse_run_config",
]
