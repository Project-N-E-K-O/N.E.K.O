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
    #: What she may cost in one run (US dollars) before the run stops, resumably. An insurance against a
    #: run gone wrong (a cache that keeps missing, a loop of calls), not a target. 0: by the number of days,
    #: 20 dollars for 18 days and at least 1 (see ``engine.simuser_budget_usd``).
    budget_usd: float = 0.0
    #: The floor: so that a run has something to evaluate when she does not feel like talking. On every day
    #: the plan gives her time at the computer (days away excluded), her last moment of that day holds her
    #: until she has opened the window and said this many messages that day: anything but opening it is
    #: refused while it is closed, and a ``leave`` is refused while she is short. 0 turns a part off (the
    #: smoke scenario turns both off). Whether she wants to come back, she still says as it is.
    floor_opens_per_day: int = 1
    floor_messages_per_day: int = 10
    #: How many times the floor refuses her each of those before it lets her go, and records that it fell short.
    floor_refusals: int = 3


#: What ``neko.free_route`` may say, and what each makes of the product's
#: region override (None: detect, False: mainland, True: not mainland).
FREE_ROUTES: dict[str, bool | None] = {"auto": None, "mainland": False, "overseas": True}
#: What ``neko.content_region`` may say, and whether each is the Chinese content region.
CONTENT_REGIONS: dict[str, bool | None] = {"auto": None, "china": True, "other": False}


@dataclass
class NekoSide:
    """The stack under test. The defaults are the product's free tier."""

    core_api: str = "free"
    assist_api: str = "free"
    character_name: str = "奈奈"
    language: str = "zh-CN"
    #: Which entry of the free tier the stack talks to: ``"auto"`` lets the
    #: product decide from this machine's exit address, as the application
    #: does; ``"mainland"`` and ``"overseas"`` force one. Set in the child
    #: process through the product's own debug override, at run time.
    free_route: str = "auto"
    #: Which content region the product takes the user to be in: the sites
    #: proactive chat reads and the search engine it uses. ``"auto"`` goes by
    #: the machine's locale, as the application does; ``"china"`` and
    #: ``"other"`` set the product's own environment switch for the child.
    content_region: str = "auto"
    #: Extra keys merged into the provisioned core_config.json (rarely needed).
    core_config_overrides: dict[str, Any] = field(default_factory=dict)


#: The kinds of moment a day can have, in the order of the day.
SLOT_KINDS = ("morning", "late_morning", "noon", "afternoon", "evening", "late_night")
#: One moment she may be free: kind, from, to (HH:MM, the window may run past midnight), and the chance it happens.
Slot = tuple[str, str, str, float]
_WORKDAY: tuple[Slot, ...] = (
    ("morning", "07:50", "08:40", 0.88),
    ("noon", "12:10", "13:20", 0.40),
    ("evening", "20:00", "22:10", 0.95),
    ("late_night", "23:40", "01:30", 0.18),
)


@dataclass
class Routine:
    """When she is at her computer, day of the week by day of the week, in the machine's local time.

    Each day is a list of slots: moments she may be free, with the chance that
    she is. Not how much she says in one: that is hers. The persona's calendar
    can move a slot of one day (``schedule`` of a calendar day: she worked
    late, she is out, she is at home): see ``tests/nekobox/schedule.py``.
    """

    monday: tuple[Slot, ...] = _WORKDAY
    tuesday: tuple[Slot, ...] = _WORKDAY
    wednesday: tuple[Slot, ...] = _WORKDAY
    #: Badminton with colleagues after work: home late.
    thursday: tuple[Slot, ...] = (
        ("morning", "07:50", "08:40", 0.88), ("noon", "12:10", "13:20", 0.40),
        ("evening", "21:40", "23:10", 0.85), ("late_night", "23:40", "01:30", 0.18),
    )
    friday: tuple[Slot, ...] = (
        ("morning", "07:50", "08:40", 0.88), ("noon", "12:10", "13:20", 0.40),
        ("evening", "20:30", "23:30", 0.90), ("late_night", "23:50", "02:00", 0.40),
    )
    #: She sleeps in at the weekend: nothing before ten.
    saturday: tuple[Slot, ...] = (
        ("late_morning", "10:00", "11:40", 0.70), ("afternoon", "14:00", "17:30", 0.60),
        ("evening", "20:00", "23:00", 0.92), ("late_night", "23:50", "02:00", 0.40),
    )
    sunday: tuple[Slot, ...] = (
        ("late_morning", "10:00", "11:40", 0.65), ("afternoon", "14:00", "17:30", 0.60),
        ("evening", "20:00", "22:00", 0.92), ("late_night", "23:30", "00:40", 0.10),
    )
    #: Chance that she does not open the app at all on a day, Monday to Sunday.
    skip_day_probability: tuple[float, float, float, float, float, float, float] = (
        0.07, 0.07, 0.07, 0.07, 0.07, 0.12, 0.12,
    )
    #: Days (1-based) that are never skipped: the first day, so a run starts with a conversation.
    never_skip_days: tuple[int, ...] = (1,)
    #: How long the chat window she walked away from (``leave`` with ``walk_away``) stays open with nobody
    #: at it before it is closed for her, in simulated seconds from her leaving: drawn per moment from the
    #: seed and the session. She comes back to the same window only when she is back sooner; the lid
    #: closed, the computer shut down or restarted, the application quit or crashed first: that counts.
    walk_away_linger_seconds: tuple[float, float] = (2100.0, 5400.0)
    #: On a day she goes to work, the chance that she closes the chat window when the lunch break is over
    #: and she goes back to work; otherwise she leaves it open. Drawn once per such day from the seed and
    #: written into the plan (``back_to_work`` of the lunch moment); her block tells her.
    back_to_work_close_probability: float = 0.5

    def day_slots(self, weekday: int) -> tuple[Slot, ...]:
        """The slots of a day of the week (0 is Monday)."""
        return getattr(self, WEEKDAY_FIELDS[weekday])


#: The routine's fields for Monday to Sunday.
WEEKDAY_FIELDS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


@dataclass
class Speed:
    """How simulated time passes inside and between sessions."""

    #: A product timer counts as a wake point when it was asked for with at least this delay.
    wake_min_delay: float = 30.0
    #: Wake points this close together are taken in one step.
    coalesce_seconds: float = 1.0
    #: No longer used: reading is part of the time before her next message (``turn_seconds``). Kept so that older files load.
    read_seconds_per_char: float = 0.06
    read_seconds_bounds: tuple[float, float] = (2.0, 25.0)
    #: What one message of hers takes on the simulated clock, from what she did before it to its sending:
    #: reading what came, thinking, typing. Drawn per message from these bands, (share, from, to) in
    #: simulated seconds; the shares add up to 1. It costs no real time. Meanwhile she is typing or
    #: thinking: the page sends no proactive request then, the stack's background loops go on.
    turn_seconds: tuple[tuple[float, float, float], ...] = ((0.65, 20.0, 90.0), (0.27, 90.0, 240.0), (0.08, 240.0, 480.0))
    #: The least a message takes to type, per character, within bounds: a long one is not written in twenty seconds.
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
    #: No longer used: whether she answers a proactive message is hers to decide
    #: (see ``tests/nekobox/simuser/tools.py``). Kept so that older files still load.
    reply_probability: float = 0.35
    #: No longer used: how long the window she walks away from stays open is
    #: ``routine.walk_away_linger_seconds``. Kept so that older files load.
    linger_seconds: tuple[float, float] = (120.0, 900.0)
    #: An insurance, not a pace: the most proactive requests one stay may send (a stay: from her last
    #: message, or from the window's opening, to her next message). ``stop_when_unanswered`` stops the
    #: asking long before (eight unanswered messages or thirty minutes); reaching this cap means it did
    #: not, and is recorded as an event (``proactive_cap_reached``). 0: no cap, as the page.
    max_requests_per_linger: int = 40
    #: The sandbox's own rule, not the page's (the page keeps asking): every
    #: request the backend spoke on counts as one unanswered message until she
    #: writes. From the fifth on, each further wait is doubled again; at the
    #: eighth, or when the next request would come 30 minutes or more after the
    #: first unanswered one, the window asks nothing more until she writes.
    stop_when_unanswered: bool = True
    #: She lets NEKO look at the screen (the page's privacy switch; on by
    #: default for a first start in China). Proactive requests then carry a
    #: screenshot and the window title, taken from the picture library.
    vision: bool = True


@dataclass
class Visuals:
    """Pictures: what she sends in the conversation and what is on her screen."""

    enabled: bool = True
    #: Where the picture library is. Empty: ``<data dir>/visuals/<persona>``.
    library_dir: str = ""
    #: Attach the picture that belongs to a fact when she first tells it.
    send_images: bool = True


@dataclass
class AppClosed:
    """What happens to her computer and the application besides what she does herself.

    She can quit the application, shut the computer down or close its lid
    when she leaves (her ``leave``). On top of that the world does some of it
    for her, by the routine and a seed: see ``tests/nekobox/schedule.py``.
    The stack is really stopped while the application or the computer is
    off; with the lid closed it is asleep: simulated time goes by in one jump
    when it is opened, and nothing of it runs in between.
    """

    #: After the last moment of a day, what becomes of the computer for the night, by the day the
    #: night starts on (Monday to Sunday): the chance it is shut down, and the chance its lid is
    #: closed; otherwise it stays on. It comes back when she next sits down at it.
    overnight: tuple[tuple[float, float], ...] = (
        (0.30, 0.50), (0.30, 0.50), (0.30, 0.50), (0.30, 0.50), (0.15, 0.45), (0.15, 0.45), (0.35, 0.50),
    )
    #: After the morning moment of a day she goes to work (a weekday on which the calendar does not keep
    #: her at home): the chance the laptop is shut down, and the chance its lid is closed (she takes it along).
    leaving_for_work: tuple[float, float] = (0.15, 0.70)
    #: Chance per moment of hers that the computer restarts (an update, it hung): the application is
    #: stopped in order and comes back by itself a few minutes later, its chat window closed.
    restart_probability: float = 0.03
    restart_downtime_seconds: tuple[float, float] = (120.0, 360.0)
    #: When in a moment that happens, in simulated seconds from the moment's start (she may have left by then).
    restart_after_seconds: tuple[float, float] = (120.0, 1200.0)
    #: Chance per day that the application is quit some time after one of her moments (not the day's
    #: last), the computer left on; it runs again when she opens it.
    quit_probability: float = 0.04
    quit_delay_seconds: tuple[float, float] = (600.0, 2400.0)
    #: Days (1-based) on which the application stays closed from the night
    #: before until ``away_until``: she is out of town with the machine off.
    away_days: tuple[int, ...] = ()
    away_until: str = "21:45"
    #: How many times the application is killed (no shutdown, nothing settled), in the evening moment
    #: of a day after the first. With her at the screen she opens it again a few minutes later; when
    #: she is not, it stays closed until she opens it.
    crashes: int = 0
    #: Simulated seconds from such a kill to her opening it again.
    crash_downtime_seconds: tuple[float, float] = (120.0, 600.0)
    #: When in the moment the kill comes, in simulated seconds from the moment's start.
    crash_after_seconds: tuple[float, float] = (180.0, 720.0)


@dataclass
class Snapshots:
    """A copy of the stack's data at the end of every simulated day, and the point a run can resume from."""

    enabled: bool = True


@dataclass
class Probes:
    """Turns in which she asks NEKO about something she told it days earlier (see ``tests/nekobox/probes.py``)."""

    enabled: bool = False
    #: Days (1-based) with probe turns.
    days: tuple[int, ...] = ()
    #: Besides ``days``: every this many days, from ``first_day`` on. 0: only the days listed.
    every_days: int = 0
    first_day: int = 3
    #: Questions on such a day.
    per_day: int = 2
    #: A fact is asked about only when it was first told at least this many days before.
    min_age_days: int = 2
    #: The first question comes after this many exchanges of the session.
    after_exchange: int = 1


@dataclass
class Resilience:
    """What the run does when the free tier pushes back or the network drops."""

    #: Real seconds to wait before a turn is tried again after a rate-limit or
    #: quota answer; one entry per attempt, the last one repeats.
    rate_limit_waits: tuple[float, ...] = (60.0, 180.0, 600.0, 1800.0)
    #: How many such waits one turn may take before the run gives up on it.
    rate_limit_attempts: int = 8
    #: Real seconds to wait before a turn that got no reply is tried again.
    no_reply_waits: tuple[float, ...] = (5.0, 30.0, 120.0)


@dataclass
class Record:
    #: Save every model call the stack makes: the request body (prompts
    #: included), the reply, the product's call type and the simulated time.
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
    #: Another life calendar written for the same persona card (``calendar_<name>.json``). Empty: the
    #: persona's own. The picture library belongs to the persona's own calendar and is not used with another.
    calendar: str = ""
    greeting: bool = True
    simuser: SimUserModel = field(default_factory=SimUserModel)
    neko: NekoSide = field(default_factory=NekoSide)
    routine: Routine = field(default_factory=Routine)
    speed: Speed = field(default_factory=Speed)
    proactive: Proactive = field(default_factory=Proactive)
    visuals: Visuals = field(default_factory=Visuals)
    app_closed: AppClosed = field(default_factory=AppClosed)
    snapshots: Snapshots = field(default_factory=Snapshots)
    resilience: Resilience = field(default_factory=Resilience)
    probes: Probes = field(default_factory=Probes)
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
        if self.neko.free_route not in FREE_ROUTES:
            raise RunConfigError(f"'neko.free_route' must be one of {list(FREE_ROUTES)}, not {self.neko.free_route!r}")
        if self.neko.content_region not in CONTENT_REGIONS:
            raise RunConfigError(
                f"'neko.content_region' must be one of {list(CONTENT_REGIONS)}, not {self.neko.content_region!r}"
            )
        if self.proactive.max_requests_per_linger < 0:
            raise RunConfigError("'proactive.max_requests_per_linger' must be 0 (no cap) or a positive number")
        closed = self.app_closed
        if len(closed.overnight) != 7:
            raise RunConfigError("'app_closed.overnight' has one [shutdown, lid] pair for each night, Monday to Sunday: 7 pairs")
        for where, pair in [(f"app_closed.overnight[{index}]", pair) for index, pair in enumerate(closed.overnight)] + [
            ("app_closed.leaving_for_work", closed.leaving_for_work),
        ]:
            if min(pair) < 0.0 or sum(pair) > 1.0:
                raise RunConfigError(f"'{where}' is two chances (shut down, lid closed): each at least 0, together at most 1")
        for key in ("restart_probability", "quit_probability"):
            if not 0.0 <= getattr(closed, key) <= 1.0:
                raise RunConfigError(f"'app_closed.{key}' must be between 0 and 1")
        _check_routine(self.routine)
        bands = self.speed.turn_seconds
        if not bands or any(share < 0.0 or low < 0.0 or low > high for share, low, high in bands) or abs(sum(band[0] for band in bands) - 1.0) > 1e-6:
            raise RunConfigError("'speed.turn_seconds' is a list of [share, from, to]: shares add up to 1, each range from low to high, nothing negative")
        if closed.crashes < 0:
            raise RunConfigError("'app_closed.crashes' must not be negative")
        if any(day < 2 or day > self.days for day in closed.away_days):
            raise RunConfigError("'app_closed.away_days' must name days from 2 to the last day of the run")
        if not self.resilience.rate_limit_waits or not self.resilience.no_reply_waits:
            raise RunConfigError("'resilience' wait lists must not be empty")
        if self.resilience.rate_limit_attempts < 1:
            raise RunConfigError("'resilience.rate_limit_attempts' must be at least 1")
        probes = self.probes
        if probes.per_day < 0 or probes.every_days < 0 or probes.min_age_days < 0 or probes.after_exchange < 0 or probes.first_day < 1:
            raise RunConfigError("'probes' numbers must not be negative, and 'probes.first_day' is at least 1")
        if any(day < 1 for day in probes.days):
            raise RunConfigError("'probes.days' are days of the run, counted from 1")
        if self.start.tzinfo is not None:
            raise RunConfigError("'start' is local time and takes no UTC offset")
        max_tokens = self.simuser.max_tokens
        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens < 1:
            raise RunConfigError("'simuser.max_tokens' must be a positive whole number: every model call has an output limit")
        for section_name, section in (
            ("routine", self.routine), ("speed", self.speed), ("proactive", self.proactive), ("app_closed", closed),
        ):
            for key, hint in get_type_hints(type(section)).items():
                # A pair of numbers is a range (turns, seconds); a pair of strings is a
                # time window, which may run past midnight and has no such order.
                if get_origin(hint) is tuple and get_args(hint) in ((int, int), (float, float)) and key not in _NOT_RANGES:
                    low, high = getattr(section, key)
                    if low > high:
                        raise RunConfigError(
                            f"'{section_name}.{key}' is a range from low to high; {[low, high]} has them the wrong way round"
                        )
        timeout = self.simuser.timeout
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not timeout >= 1.0:
            raise RunConfigError("'simuser.timeout' must be a number of seconds, at least 1")
        for key in ("floor_opens_per_day", "floor_messages_per_day", "floor_refusals"):
            value = getattr(self.simuser, key)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise RunConfigError(f"'simuser.{key}' must be a whole number, 0 or more")
        budget = self.simuser.budget_usd
        if isinstance(budget, bool) or not isinstance(budget, (int, float)) or not 0.0 <= budget < float("inf"):
            raise RunConfigError("'simuser.budget_usd' must be a number of dollars, 0 or more (0: by the number of days)")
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


#: Keys of sections written in the format before the week of routines, and what took their place.
_ROUTINE_NOW = "a day is now a list of slots per day of the week (routine.monday ... routine.sunday), see tests/nekobox/README.md"
_RETIRED_KEYS: dict[str, dict[str, str]] = {
    "routine": {
        key: _ROUTINE_NOW for key in (
            "wake_time", "morning_chat_window", "morning_turns", "morning_probability", "noon_chat_window", "noon_turns",
            "noon_probability", "evening_chat_window", "evening_turns", "evening_probability", "late_night_window",
            "late_night_turns", "late_night_probability", "walk_away_probability",
        )
    },
    "app_closed": {
        "overnight_probability": "nights are now app_closed.overnight, a [shutdown, lid] pair for each day of the week",
        "morning_start": "the computer is now turned on when she next sits down at it",
    },
}
#: Pairs of numbers that are not a range from low to high: two chances.
_NOT_RANGES = frozenset({"leaving_for_work"})
#: Characters a run name may not contain: path separators, what Windows refuses in a file name, spaces.
_NAME_FORBIDDEN = '\\/:*?"<>| '


def clock_minutes(value: str, where: str) -> int:
    """Minutes after midnight of an ``HH:MM`` time, or a configuration error naming ``where``."""
    try:
        hour, minute = (int(part) for part in str(value).split(":"))
    except ValueError as exc:
        raise RunConfigError(f"'{where}' must be a time HH:MM, not {value!r}") from exc
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise RunConfigError(f"'{where}' must be a time HH:MM, not {value!r}")
    return hour * 60 + minute


def check_slots(slots: tuple[Slot, ...] | list, where: str) -> None:
    """Slots of one day: known kinds, each once, times that read, chances between 0 and 1."""
    seen: set[str] = set()
    for index, (kind, start, end, probability) in enumerate(slots):
        if kind not in SLOT_KINDS:
            raise RunConfigError(f"'{where}[{index}]' is a slot of kind {kind!r}; the kinds are {list(SLOT_KINDS)}")
        if kind in seen:
            raise RunConfigError(f"'{where}' has two slots of kind {kind!r}; a day has each kind once at most")
        seen.add(kind)
        if clock_minutes(start, f"{where}[{index}] from") == clock_minutes(end, f"{where}[{index}] to"):
            raise RunConfigError(f"'{where}[{index}]' starts and ends at the same time")
        if not 0.0 <= probability <= 1.0:
            raise RunConfigError(f"'{where}[{index}]' has a chance of {probability}; it must be between 0 and 1")


def _check_routine(routine: Routine) -> None:
    for name in WEEKDAY_FIELDS:
        check_slots(getattr(routine, name), f"routine.{name}")
    if any(not 0.0 <= value <= 1.0 for value in routine.skip_day_probability):
        raise RunConfigError("'routine.skip_day_probability' are chances between 0 and 1, Monday to Sunday")
    if min(routine.walk_away_linger_seconds) < 0.0:
        raise RunConfigError("'routine.walk_away_linger_seconds' is a range of simulated seconds, nothing negative")
    if not 0.0 <= routine.back_to_work_close_probability <= 1.0:
        raise RunConfigError("'routine.back_to_work_close_probability' must be between 0 and 1")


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
        if key.startswith("_"):
            continue  # a note to the reader, as at the top level of the file
        if key not in hints:
            if key in _RETIRED_KEYS.get(name, ()):
                raise RunConfigError(
                    f"'{name}.{key}' belongs to the format before the week of routines (2026-12-05): "
                    f"{_RETIRED_KEYS[name][key]}"
                )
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
        "name", "start", "days", "seed", "persona", "calendar", "greeting",
        "simuser", "neko", "routine", "speed", "proactive", "record", "ports",
        "visuals", "app_closed", "snapshots", "resilience", "probes",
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
        calendar=_checked(str, raw.get("calendar", ""), "calendar"),
        # Not bool(...): the string "false" is true.
        greeting=_checked(bool, raw.get("greeting", True), "greeting"),
        simuser=_section(SimUserModel, raw.get("simuser"), "simuser"),
        neko=_section(NekoSide, raw.get("neko"), "neko"),
        routine=_section(Routine, raw.get("routine"), "routine"),
        speed=_section(Speed, raw.get("speed"), "speed"),
        proactive=_section(Proactive, raw.get("proactive"), "proactive"),
        visuals=_section(Visuals, raw.get("visuals"), "visuals"),
        app_closed=_section(AppClosed, raw.get("app_closed"), "app_closed"),
        snapshots=_section(Snapshots, raw.get("snapshots"), "snapshots"),
        resilience=_section(Resilience, raw.get("resilience"), "resilience"),
        probes=_section(Probes, raw.get("probes"), "probes"),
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
    "SLOT_KINDS",
    "WEEKDAY_FIELDS",
    "AppClosed",
    "CONTENT_REGIONS",
    "FREE_ROUTES",
    "NekoSide",
    "Resilience",
    "Snapshots",
    "Visuals",
    "Ports",
    "Proactive",
    "Probes",
    "Record",
    "Routine",
    "RunConfig",
    "RunConfigError",
    "SimUserModel",
    "Speed",
    "check_slots",
    "clock_minutes",
    "load_run_config",
    "parse_run_config",
]
