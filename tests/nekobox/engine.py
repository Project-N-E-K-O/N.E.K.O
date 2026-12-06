"""The orchestrator: runs one nekobox run from its configuration to its summary.

One process, the parent. It never imports a product module; everything it
knows about the stack under test comes through the websocket and HTTP
surface of the real main server and through the control channel of the child.

The life of a run:

1. Arm the real-data write guard and list the real data directories.
2. Load the persona and its picture library, resolve the simulated user's
   model, build the plan (sessions, and when the application is closed), lay
   out the run directory. A resumed run restores the latest end-of-day
   snapshot instead and picks the plan up after it.
3. Start the stack; simulated time begins at the configured start.
4. Walk the plan in time order:

   - a **session** (a moment the schedule says she is free): fast-forward to
     its start and hand the moment to the simulated user. She acts through
     tool calls (:mod:`tests.nekobox.simuser.tools`): opens the window, says
     something (and may attach a picture), lets a message go unanswered, goes
     off for a while with the proactive timer running, leaves -- closing the
     window, walking away from it, quitting the application, shutting the
     computer down or closing its lid. The engine carries each call out and
     hands her what came of it; the time each message takes her (reading,
     thinking, typing) is spent by moving the simulated clock, at no real
     cost, with the stack's background loops working through it. It
     decides nothing for her beyond its safety net (a cap on calls and on
     time per moment, the message length, ids she cannot know of, checks of
     her memory tests, model failures, a budget);
   - between her moments the world goes on: a window she walked away from
     stays open, with the proactive timer running, until she is back, or it
     is closed for her after a while (``routine.walk_away_linger_seconds``),
     or the computer goes off or to sleep; the computer is shut down, its lid closed, the
     application quit, restarted or killed, by her (how she left) or by the
     plan (:mod:`tests.nekobox.schedule`). The stack is stopped (in order, or
     killed) and started again later in simulated time, on the same data;
     with the lid closed it sleeps, and opening it moves its clock in one
     jump that wakes nobody on the way;
   - the **end of a simulated day**: the data root is copied as that day's
     snapshot, with a summary of what changed in memory and a checkpoint to
     resume from.

5. Collect what the child observed, stop the stack, check the real data
   directories again, and write ``record/summary.json``.

At every safe point the run looks at its control flags
(:mod:`tests.nekobox.runctl`) and rewrites ``record/progress.json``.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import importlib.util
import json
import os
import random
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from tests.nekobox import filelock, keys, loops, paths, realroot, records, runctl, snapshots
from tests.nekobox.config import CONTENT_REGIONS, FREE_ROUTES, RunConfig, parse_run_config
from tests.nekobox.frontend.features import HER_LINE, NEKO_LINE, Features, Shown, music_commands, strip_music_commands
from tests.nekobox.frontend.headless import FrontendError, HeadlessFrontend, Turn
from tests.nekobox.frontend.proactive import MIN_SECONDS_AFTER_USER_INPUT, ProactiveTimer
from tests.nekobox.llm import LlmCallRecord, LlmError
from tests.nekobox.recorder import RunRecorder
from tests.nekobox.schedule import PlannedDowntime, PlannedSession, build_plan, summarize
from tests.nekobox.llm import usage_usd
from tests.nekobox.simuser.context import CONTEXT_FILE, ContextError
from tests.nekobox.simuser.ledger import Ledger
from tests.nekobox.simuser.persona import IMPROVISED_PREFIX, Persona, load_persona
from tests.nekobox.simuser.simulated_user import (
    DAY_ROLLOVER_HOUR,
    MAX_MESSAGE_CHARS,
    WEEKDAYS,
    WRITING_NAME,
    WRITING_VERSION,
    MomentView,
    SimulatedUser,
    SimUserMessage,
    build_moment_block,
    clock,
    logical_day,
    prompt_digest,
    window_line,
)
from tests.nekobox.simuser.tools import ToolCall, read_leave, read_note, read_press, read_wait
from tests.nekobox.stack import LOCAL_CALLS_PREFIX, LOCAL_FAILED_PREFIX
from tests.nekobox.stack import process as stack_process
from tests.nekobox.stack import provision
from tests.nekobox.visuals.library import Library, Picture, Scene

SESSION_KIND_LABEL = {
    "morning": "早上", "late_morning": "上午", "noon": "中午", "afternoon": "下午", "evening": "晚上", "late_night": "深夜",
}
MAX_CONSECUTIVE_SESSION_FAILURES = 2
# The safety net around her moments: the only things the engine decides for her.
#: Model calls of hers in one moment; at the cap she is told she has to go and the window is closed for her.
MAX_CALLS_PER_MOMENT = 60
#: Simulated minutes one moment may last, by the kind of moment the schedule gave her, before she has to go.
MOMENT_MINUTES = {"morning": 60, "late_morning": 100, "noon": 75, "afternoon": 210, "evening": 210, "late_night": 150}
#: What she is told when her time is up, by the kind of moment.
TIME_UP_TEXT = {
    "morning": "该出门了", "late_morning": "有别的事了", "noon": "午休结束了", "afternoon": "有别的事了",
    "evening": "该睡了", "late_night": "该睡了",
}
#: A moment, and the window she walks away from, end at least this long before the next session or the end of the day.
MOMENT_END_MARGIN_SECONDS = 600.0
#: Simulated seconds that pass when she reads something and does not answer, unless NEKO speaks again first.
SAY_NOTHING_SECONDS = 90.0
#: Her own memory tests ("checking") that count, per simulated day; more are sent and not scored.
MAX_CHECKS_PER_DAY = 5
#: Closures after which the computer is off: it is turned on when she next sits down at it, and the
#: application starts with it. After the others (quit, a crash she was not there for) it runs again when she opens it.
BOOTS_WHEN_SHE_SITS_DOWN = frozenset({"overnight", "work", "shutdown", "away"})
#: What the summary counts restarts and crashes that did not happen by.
NOT_REACHED_COUNT = {"crash": "crashes_not_reached", "restart": "restarts_not_reached"}
NL_CHAR = chr(10)
#: The simulated user's spending stops the run at this much per simulated day, unless the configuration says otherwise.
SIMUSER_BUDGET_USD_PER_DAY = 20.0 / 18.0
SIMUSER_BUDGET_USD_MIN = 1.0
#: A call that read back less than this share of what the call before sent did not find its prefix in the cache.
CACHE_MISS_SHARE = 0.5
#: How long (real seconds) a run that stopped inside a session lets the stack
#: settle after its window is closed, before the last figures are taken.
WIND_DOWN_QUIET_SECONDS = 30.0
#: Real seconds the stack is given to settle before it is stopped in order or snapshotted.
SETTLE_SECONDS = 90.0
EMBEDDING_MODEL_FILE = Path("data") / "embedding_models" / "local-text-retrieval-v1" / "onnx" / "model_quantized.onnx"
#: Status codes the page shows when the provider pushed back on rate or quota.
LIMIT_STATUS_CODES = frozenset({"API_QUOTA_TIME", "API_RATE_LIMIT", "API_RATE_LIMIT_SESSION", "API_ARREARS"})
#: What the stack is told the graphics card is doing while a game is in front.
GAMING_GPU_PERCENT = 72.0
CHECKPOINT_VERSION = 5
#: Taking the run directory: how often it is tried, and how long between tries.
OWNERSHIP_ATTEMPTS = 5
#: How long a resume waits for the stack of the leg before to be gone. That stack looks for its
#: orchestrator every two seconds and, once it is gone, has forty to wind down in before it is ended.
LAST_STACK_WAIT_SECONDS = 60.0
LAST_STACK_WAIT_POLL_SECONDS = 1.0
#: How many times the snapshot of a day is taken before it is kept as one that cannot be resumed from,
#: when each time something was written under the copy.
SNAPSHOT_ATTEMPTS = 3
OWNERSHIP_RETRY_SECONDS = 0.2
#: Record files that are whole documents, not streams: a resume leaves them alone.
_DOCUMENT_FILES = frozenset({"run_config.json", "plan.json", "progress.json", "wakes.json", records.FINDINGS_FILE})
#: What ``run_config.json`` holds besides the configuration: notes of the run that a resume does not parse.
_RUN_CONFIG_NOTES = frozenset({"simuser_model", "simuser_writing", "source_path"})
#: Streams of hers besides the context: one line per moment, one per note she wrote.
MOMENTS_STREAM = "simuser_moments"
NOTES_STREAM = "simuser_notes"
#: Documents about how the run ended. A run that is taken up again has not ended:
#: they go where the cut-off part of the record goes, and the end of this leg writes new ones.
_RETIRED_ON_RESUME = frozenset({"summary.json"})

_LOOPBACK_ADDRESSES = frozenset({"127.0.0.1", "::1", "localhost"})
#: The port of the address the community base URL is pointed at, and the services the sandbox starts.
_DEAD_PORT = int(stack_process.DEAD_LOOPBACK_URL.rsplit(":", 1)[1])
_SERVICES_STARTED = frozenset({"main", "memory", "control"})
#: The real application's port block (main, memory, monitor, commenter, tool, user plugin).
_REAL_APPLICATION_PORTS = frozenset(range(48911, 48917))

_PROMPT_NOW = re.compile(r"现在时间是[^。\\\"]{0,80}")
_PROMPT_GAP = re.compile(r"距离上次[^。\\\"]{0,80}")
_PROMPT_WINDOW = re.compile(r"(?:window_title|active_window): ([^\\\"]{1,120})")
#: How much of a title the pattern above takes at most.
_TITLE_CAPTURE_LIMIT = 120
#: What the product puts after a window title when it says what kind of window
#: it is: "Stardew Valley (gaming/game)".
_TITLE_KIND_NOTE = re.compile(r" \([^()]{1,60}\)$")


def title_is_from(title: str, known: set[str], processes: frozenset[str] | set[str] = frozenset()) -> bool:
    """Whether what a prompt names as the window in front comes from the picture library.

    ``known`` are the library's window titles, ``processes`` its process
    names in lower case. A title counts when it is one of the titles as it
    stands, or with the product's note of the window's kind after it, or cut
    where the pattern that finds titles stops: at its length limit, or at a
    character it does not cross. Sharing a beginning with a library title is
    not enough: "Stardew Valley Wiki - Browser" is not the game.

    For a window it has no name of its own for, the product names the
    process instead, in lower case ("potplayermini64.exe
    (entertainment/video)"). The simulated desktop gave it that process
    name too, so that is the library's as well.
    """
    bare = _TITLE_KIND_NOTE.sub("", title.strip())
    if bare.lower() in processes:
        return True
    for candidate in (title, title.strip(), bare):
        if candidate in known:
            return True
        for name in known:
            if name.startswith(candidate) and len(candidate) < len(name):
                rest = name[len(candidate)]
                if len(candidate) == _TITLE_CAPTURE_LIMIT or rest in ('"', "\\"):
                    return True
    return False


class EngineError(RuntimeError):
    """The run cannot continue."""


class StopRequested(Exception):
    """The ``stop`` control flag was set: wind down, write the summary, leave the run resumable."""


@dataclass
class TurnOutcome:
    """What became of one message of hers."""

    message: SimUserMessage | None = None
    #: The message reached the stack (it is in the conversation whatever followed).
    sent: bool = False
    replied: bool = False
    #: The provider answered with a rate limit or a quota error.
    limited: bool = False
    reason: str = ""
    #: What the message put into the truth ledger: (fact id, text).
    ledger: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class _Floor:
    """The floor at work in the last moment of a day (see ``SimUserModel.floor_opens_per_day``)."""

    #: She has not opened the window today: until she does, nothing else she does is carried out.
    need_open: bool
    #: Messages the day is to have before a ``leave`` is carried out (0: no such part).
    messages_wanted: int
    open_refusals: int = 0
    leave_refusals: int = 0
    #: A ``leave`` was refused: what she says from then on was held out of her by the floor.
    held: bool = False
    #: Each part lets go on its own, once its refusals are used up.
    open_gave_up: bool = False
    leave_gave_up: bool = False

    @property
    def gave_up(self) -> str:
        parts = [why for why, given in (("she would not open the window", self.open_gave_up), ("she kept leaving", self.leave_gave_up)) if given]
        return "; ".join(parts)

    def to_dict(self) -> dict[str, Any]:
        return {
            "need_open": self.need_open, "messages_wanted": self.messages_wanted, "open_refusals": self.open_refusals,
            "leave_refusals": self.leave_refusals, "held": self.held, "gave_up": self.gave_up,
        }


@dataclass
class _Moment:
    """One moment she is free, as it goes: what she did in it and how it ended."""

    session: PlannedSession
    started: float
    #: Simulated epoch at which the safety net ends the moment.
    deadline: float
    calls: int = 0
    messages: int = 0
    #: Messages that got an answer.
    exchanges: int = 0
    opened: int = 0
    said_nothing: int = 0
    waits: int = 0
    notes: int = 0
    checks: int = 0
    checks_not_scored: int = 0
    tools: Counter[str] = field(default_factory=Counter)
    #: Failures in a row of messages that got nothing back, and waits on a rate limit in a row.
    failures: int = 0
    limited_waits: int = 0
    #: What led to the next message she sends, for its conversation row: open, chat, proactive, no_reply, crash_reopen.
    trigger: str = "open"
    #: The application crashed, or the computer restarted, while she was in this moment.
    crashed: bool = False
    restarted: bool = False
    #: Waits of hers away from the screen with the window open, after which she came back in this moment.
    waits_away: int = 0
    #: What she found when she sat down: the window open as she had left it ("open"), dropped by the
    #: server ("dropped"), closed ("closed"), or the application not running ("app_off").
    found: str = ""
    #: When she sat down at an open window, NEKO had stopped asking (nobody had answered for too long).
    found_neko_stopped: bool = False
    over: bool = False
    ok: bool = True
    #: walk_away, close_window, quit_app, shutdown, close_lid (hers); capped, interrupted, gave_up (the safety net's).
    how: str = ""
    why: str = ""
    want_to_come_back: int | None = None
    #: The floor, when this is the last moment of a day it applies to.
    floor: _Floor | None = None
    #: What she is to be told once the calls of the response at hand all have their results.
    untold: str = ""
    #: When she left (simulated epoch); a window she walked away from is closed later.
    left_at: float | None = None

    def end(self, *, ok: bool, how: str, why: str) -> None:
        self.over, self.ok, self.how, self.why = True, ok, how, why


#: Seconds it takes her to press something in the window (simulated, drawn for each press).
PRESS_SECONDS = (2.0, 6.0)

#: Below this share of what the schedule planned for her (what she said before she decided for herself),
#: the report says the run has too little material for its scores to be compared.
MATERIAL_SHORT_SHARE = 0.5


def her_side_summary(
    calls: list[dict[str, Any]], moments: list[dict[str, Any]], conversation: list[dict[str, Any]],
    *, planned_turns: int = 0,
) -> dict[str, Any]:
    """Her side of a run in figures: cost and cache, how much she said and where, how her moments ended.

    ``planned_turns`` is the yardstick of the plan's moments (``PlannedSession.yardstick``): as many
    messages as she said when the engine set the number. Under half of it,
    ``material_short`` is set; she is not made to say more for it.
    """
    ok_calls = [row for row in calls if row.get("ok")]
    prompt = sum(int(row.get("prompt_tokens") or 0) for row in calls)
    cached = sum(int(row.get("cached_tokens") or 0) for row in calls)
    durations = [int(row.get("duration_ms") or 0) for row in ok_calls]
    per_session: Counter[str] = Counter()
    pulled: Counter[str] = Counter()
    for row in conversation:
        if row.get("role") == "user" and row.get("kind") == "message":
            per_session[str(row.get("session_id") or "")] += 1
            if row.get("floor"):
                pulled[str(row["floor"])] += 1
    totals: Counter[str] = Counter()
    tools: Counter[str] = Counter()
    found: Counter[str] = Counter()
    floor_moments = floor_held = floor_opened = 0
    floor_days: set[str] = set()
    for row in moments:
        # A moment she said nothing in is a session of hers too: it counts, with no messages.
        per_session[str(row.get("session_id") or "")] += 0
        totals[f"left:{row.get('how') or 'unknown'}"] += 1
        if row.get("found"):
            found[str(row["found"])] += 1
        found["after_neko_stopped"] += 1 if row.get("found_neko_stopped") else 0
        totals["waits_away_and_back"] += int(row.get("waits_away") or 0)
        floor = row.get("floor") or {}
        if floor.get("need_open") or floor.get("leave_refusals"):
            floor_moments += 1
            floor_days.add(str(row.get("day")))
        if floor.get("leave_refusals"):
            floor_held += 1
        if floor.get("need_open") and int(row.get("opened") or 0) > 0:
            floor_opened += 1
        for name in ("said_nothing", "waits", "notes", "checks", "checks_not_scored", "messages"):
            totals[name] += int(row.get(name) or 0)
        tools.update({str(name): int(count) for name, count in (row.get("tools") or {}).items()})
    return {
        "cost_usd": round(sum(float(row.get("cost_usd") or 0.0) for row in calls), 4),
        "cache_read_share": round(cached / prompt, 4) if prompt else None,
        "cache_misses": sum(1 for row in calls if row.get("cache_missed")),
        "call_ms_mean": round(sum(durations) / len(durations)) if durations else None,
        "call_ms_max": max(durations) if durations else None,
        "messages": sum(per_session.values()),
        "messages_by_session": dict(per_session),
        "moments": len(moments),
        "moments_by_how": {key.split(":", 1)[1]: count for key, count in sorted(totals.items()) if key.startswith("left:")},
        # How she found things when she sat down (the window as she had left it, closed, the application off),
        # how often NEKO had stopped asking by then, and how often she went off and came back inside a moment.
        "found": dict(sorted(found.items())),
        "waits_away_and_back": totals["waits_away_and_back"],
        "said_nothing": totals["said_nothing"],
        "waits": totals["waits"],
        "notes": totals["notes"],
        "checks": totals["checks"],
        "checks_not_scored": totals["checks_not_scored"],
        "tools": dict(tools),
        "want_to_come_back": [
            [row.get("day"), row.get("kind"), row.get("want_to_come_back")] for row in moments
            if row.get("want_to_come_back") is not None
        ],
        "floor": {
            # The floor is at work only in the last moment of a day: its moments are its days.
            "days": len(floor_days), "moments": floor_moments, "opened": floor_opened,
            "held": floor_held, "messages": sum(pulled.values()), "messages_by_kind": dict(pulled),
            "short": sum(1 for row in moments if (row.get("floor") or {}).get("short")),
        },
        "planned_turns": planned_turns,
        "yardstick_messages": planned_turns,
        "material_short": bool(planned_turns) and sum(per_session.values()) < MATERIAL_SHORT_SHARE * planned_turns,
    }


def simuser_budget_usd(config: RunConfig) -> float:
    """What the simulated user may cost this run before it stops: the configured amount, else by the number of days."""
    if config.simuser.budget_usd > 0:
        return float(config.simuser.budget_usd)
    return max(SIMUSER_BUDGET_USD_MIN, round(SIMUSER_BUDGET_USD_PER_DAY * config.days, 2))


def preflight(config: RunConfig, persona: Persona) -> list[str]:
    """Things worth knowing before a run starts. Returns warnings; raises on blockers."""
    warnings: list[str] = []
    if config.start.weekday() != persona.starts_on_weekday:
        raise EngineError(
            f"persona {persona.id!r} expects day 1 to be {WEEKDAYS[persona.starts_on_weekday]}, "
            f"but {config.start.date()} is {WEEKDAYS[config.start.weekday()]}"
        )
    if config.days > persona.length_in_days:
        raise EngineError(f"persona {persona.id!r} has a {persona.length_in_days}-day calendar; asked for {config.days}")
    if importlib.util.find_spec("time_machine") is None:
        raise EngineError(
            "time-machine is not installed in this environment; it is in the dev dependency group (run `uv sync`)"
        )
    if not (paths.PROJECT_ROOT / EMBEDDING_MODEL_FILE).exists():
        warnings.append(
            f"local embedding model not found at {EMBEDDING_MODEL_FILE}: vector search and the loops that need "
            "vectors will be degraded (see docs/deployment/embedding-models.md)"
        )
    if config.probes.enabled:
        warnings.append(
            "'probes' is on, but the engine no longer asks memory questions for her: she tests NEKO's memory "
            "herself when she wants to (say.checking), and only probes.min_age_days is used, to check those tests"
        )
    listening = realroot.real_app_ports_in_use()
    if listening:
        warnings.append(
            f"the real application seems to be running (ports {listening}); it shares the free-tier rate limit "
            "and will change the real data directories on its own while this run goes"
        )
    return warnings


def _quiet_closed_socket_noise(loop: asyncio.AbstractEventLoop) -> None:
    """Keep the Windows proactor from printing a traceback when the server closes a socket first."""
    default = loop.get_exception_handler()

    def handler(loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
        if isinstance(context.get("exception"), (ConnectionResetError, ConnectionAbortedError)):
            return
        if default is not None:
            default(loop, context)
        else:
            loop.default_exception_handler(context)

    loop.set_exception_handler(handler)


def walk_away_linger_seconds(seed: int, session_id: str, bounds: tuple[float, float]) -> float:
    """How long the window she walked away from in ``session_id`` stays open before it is closed for her.

    A generator of its own, from the seed and the session: the engine's own
    draws are not moved, and the same run draws the same time again.
    """
    low, high = bounds
    return low + (high - low) * random.Random(f"{seed}:walk_away_linger:{session_id}").random()


def plan_fingerprint(sessions: list[PlannedSession], downtimes: list[PlannedDowntime]) -> str:
    """A digest of a plan: a resumed run must be walking the plan it was stopped in."""
    payload = json.dumps(
        [[session.to_dict() for session in sessions], [downtime.to_dict() for downtime in downtimes]],
        ensure_ascii=False, sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


class Engine:
    def __init__(self, config: RunConfig, *, run_dir: Path | None = None, log=print, resume: bool = False) -> None:
        self.config = config
        self.log = log
        self.resuming = resume
        self.persona = load_persona(config.persona, calendar=config.calendar)
        self.rng = random.Random(config.seed)
        self.run_dir = run_dir or provision.new_run_dir(config.name)
        self.layout: provision.RunPaths | None = None
        self.recorder: RunRecorder | None = None
        self.stack: stack_process.StackProcess | None = None
        self.front: HeadlessFrontend | None = None
        self.ledger: Ledger | None = None
        self.simuser: SimulatedUser | None = None
        self.library: Library | None = None
        self.plan: list[PlannedSession] = []
        self.downtimes: list[PlannedDowntime] = []
        #: Days she does not go to work (the weekend, days the calendar keeps her at home).
        self._home_days: set[int] = set()
        self._shift = 0.0
        #: Simulated time while the stack is stopped: nothing moves it but the orchestrator.
        self._frozen_sim: float | None = None
        #: Simulated time while the lid of her laptop is closed: the stack runs but sleeps; nothing moves
        #: this but the orchestrator, and opening the lid takes the stack's clock there in one jump.
        self._lid_virtual: float | None = None
        self._lid_since: float | None = None
        #: Since when (simulated epoch) the stack has been awake: running, the lid open.
        self._awake_from: float | None = None
        #: Restarts and crashes of moments that have begun and that have not happened yet: they come at
        #: their simulated time, wherever she is then. Kept by the checkpoint.
        self._timed: list[dict[str, Any]] = []
        #: Proactive requests of the stay at hand (since her last message, or the window's opening), and
        #: whether its cap was recorded as reached.
        self._stay_requests = 0
        self._stay_cap_recorded = False
        #: What a resumed run is to put back once its stack is up: the lid closed, a window open.
        self._resume_lid = False
        self._resume_window: str = ""
        #: The proactive timer of that window and its stay, as the checkpoint kept them.
        self._resume_timer: dict[str, Any] | None = None
        #: When the window she walked away from is closed for her (simulated epoch), while it stands open
        #: with nobody at it; None otherwise. Whatever comes first takes this away: the window closed
        #: (with the application, too), the lid closed. When she is back first, how she leaves this
        #: time decides anew. Kept by the checkpoint.
        self._window_close_at: float | None = None
        self._resume_window_close_at: float | None = None
        #: The lock that makes this process the one orchestrator of the run directory.
        self._owner: Any = None
        #: A planned closure whose session is over and whose stop has not happened yet.
        self._pending_closure: dict[str, Any] | None = None
        #: When a stopped stack is started again; None when it is running, or stopped for good.
        self._down_until: dt.datetime | None = None
        self._down_kind = ""
        self._conversation_seq = 0
        #: Index into the plan of the next session to run, and the last day whose end was handled.
        self._next_session = 0
        self._day_done = 0
        #: The session whose window is open right now, if any, and whether that
        #: window is still loading (what it pushes then is the greeting).
        self._page_session: PlannedSession | None = None
        self._page_opening = False
        self._screen_scene: Scene | None = None
        #: The Ctrl-C that ended this run, if one did; raised again once the summary is written.
        self._interrupted: BaseException | None = None
        #: Why the stack is still there after the run was wound down; empty when it was stopped.
        self._stack_not_stopped = ""
        self._stop_requested = False
        #: Real time at which this orchestrator came into being: what was asked of the run before is not asked of it.
        self._came_up_real = time.time()
        self._neko_call_cursor = 0
        self._wake_cursor = 0
        self._call_seq_seen = 0
        self._wake_origins: list[str] = []
        self._wake_origin_index: dict[str, int] = {}
        self._advance_totals: Counter[str] = Counter()
        self._counts: Counter[str] = Counter()
        #: What the child's network audit and call totals said, per boot: the
        #: boots that are over added up, and the latest reading of the one running.
        self._net_done: Counter[str] = Counter()
        self._net_current: dict[str, int] = {}
        self._loopback_done: Counter[str] = Counter()
        #: The run's port plan, service name -> port, once the ports are reserved.
        self._ports: dict[str, int] = {}
        #: Port -> service of the legs before a resume, read back from the checkpoint.
        self._earlier_port_names: dict[int, str] = {}
        #: What happened to her between two moments, for the block of the next one: when and how she
        #: left, which closures of the application came since, what NEKO sent that she has not seen
        #: (simulated epoch, conversation seq, text), and when the window she walked away from was closed
        #: for her, if it was. Kept by the checkpoint.
        self._her: dict[str, Any] = {
            "last_left": None, "last_left_day": 0, "last_how": "", "closed": [], "unseen": [], "window_left_open": False,
            "window_closed_at": None,
        }
        #: NEKO's messages recorded since she last looked: (simulated epoch, conversation seq, text, kind).
        #: Seq 0 is a line of the window itself (a card, an option, a notice), shown as it is.
        self._fresh: list[tuple[float, int, str, str]] = []
        #: The page's first batch of features (:mod:`tests.nekobox.frontend.features`): one for the run.
        self.features: Features | None = None
        #: What a resumed run puts back into it (the page's local storage), and replies naming a song
        #: whose search the page has still to make.
        self._resume_features: dict[str, Any] = {}
        self._music_to_search: list[str] = []
        #: Greetings NEKO said, counted so that a look at the page can tell whether one came with it.
        self._greetings_heard = 0
        #: Her memory tests that counted, per simulated day. Kept by the checkpoint.
        self._her_checks: Counter[str] = Counter()
        #: Per day of the plan: how often she opened the window and how many messages she sent. The floor
        #: goes by it. Kept by the checkpoint.
        self._her_days: dict[str, dict[str, int]] = {}
        #: The proactive timer of the window that is open; a new window starts a new one. Whether its
        #: stop (nobody answering) is on record yet: once per stop, however many stretches meet it.
        self._timer: ProactiveTimer | None = None
        self._timer_stop_recorded = False
        #: When the open window's timer fires next (simulated epoch), once it has been worked out: a stretch
        #: that ends before then leaves it for the next one, as the page's own countdown goes on.
        self._timer_due: float | None = None
        #: Real time when the last thing she did began: typing time is counted from there.
        self._her_last_action = time.monotonic()
        #: What the simulated user has cost so far, and where the run stops for her spending.
        self._simuser_usd = 0.0
        self._simuser_budget_usd = 0.0
        #: The simulated user's part of the checkpoint a resumed run starts from.
        self._resume_simuser: dict[str, Any] | None = None
        self._loopback_current: dict[str, int] = {}
        self._totals_done: Counter[str] = Counter()
        self._totals_current: dict[str, int] = {}
        self._last_user_message_epoch = 0.0
        self._warnings: list[str] = []
        self._started_real = 0.0
        #: Real seconds this run had already taken before it was resumed.
        self._real_seconds_before = 0.0
        #: From the checkpoint of a resumed run: the last boot number, and whether the stack was up.
        self._resume_boot = 0
        self._resumed_running = True
        self._state = "starting"
        self._current_session = ""

    @classmethod
    def for_resume(cls, run_dir: Path, *, log=print) -> "Engine":
        """The orchestrator of an existing run, to be resumed from its latest end-of-day snapshot."""
        path = run_dir / "record" / "run_config.json"
        try:
            raw = json.loads(path.read_bytes().decode("utf-8"))
        except (OSError, ValueError) as exc:
            raise EngineError(f"{run_dir} is not a run that can be resumed: cannot read {path} ({exc})") from exc
        if isinstance(raw, dict):
            # Anything else is left for the parser to refuse in its own words.
            raw = {key: value for key, value in raw.items() if key not in _RUN_CONFIG_NOTES}
        return cls(parse_run_config(raw, source_path=str(path)), run_dir=run_dir, log=log, resume=True)

    # ------------------------------------------------------------------- clock

    @property
    def stack_up(self) -> bool:
        """The application is running (asleep, with the lid closed, too)."""
        return self._frozen_sim is None

    @property
    def awake(self) -> bool:
        """The application is running and the lid is open: its clock and its loops go on."""
        return self._frozen_sim is None and self._lid_virtual is None

    def sim_epoch(self) -> float:
        if self._lid_virtual is not None:
            return self._lid_virtual
        if self._frozen_sim is not None:
            return self._frozen_sim
        return time.time() + self._shift

    def sim_now(self) -> dt.datetime:
        return dt.datetime.fromtimestamp(self.sim_epoch())

    def _note_clock(self, clock: dict[str, Any]) -> None:
        self._shift = float(clock["sim_epoch"]) - float(clock["real_epoch"])

    async def _read_clock_again(self, *, after: str) -> None:
        """Take the stack's clock anew after real time has passed (a pause, a wait on a limit).

        The clock the orchestrator has goes on at real speed, as the stack's
        own does, so this is a check and not a need. When the control channel
        does not answer just then, the run goes on with what it has and says
        so; one request that timed out is not a reason to end a run of days.
        """
        assert self.stack is not None
        try:
            self._note_clock((await self.stack.state())["clock"])
        except (httpx.HTTPError, OSError, KeyError, TypeError, ValueError) as exc:
            self._event("clock_not_read", after=after, error=f"{type(exc).__name__}: {exc}"[:300])

    def day_end(self, day: int) -> dt.datetime:
        """The moment simulated day ``day`` ends: 04:00 of the morning after."""
        first_midnight = self.config.start.replace(hour=0, minute=0, second=0, microsecond=0)
        return first_midnight + dt.timedelta(days=day, hours=DAY_ROLLOVER_HOUR)

    def _label(self, moment: dt.datetime, session: PlannedSession) -> str:
        return (
            f"第{logical_day(moment, self.config.start)}天 {WEEKDAYS[moment.weekday()]} "
            f"{moment.strftime('%H:%M')} {SESSION_KIND_LABEL.get(session.kind, session.kind)}"
        )

    async def _advance(
        self, *, to: dt.datetime | None = None, by: float | None = None, why: str, at_once: bool = False,
    ) -> None:
        """Fast-forward simulated time, retrying while the child keeps making progress.

        ``at_once``: in one jump that wakes nobody on the way (opening the lid of her laptop).
        """
        assert self.stack is not None and self.recorder is not None
        if by is not None and by <= 0:
            return
        if not self.awake:
            raise EngineError(f"cannot fast-forward ({why}) while the application is closed or asleep")
        target = to.timestamp() if to is not None else self.sim_epoch() + float(by or 0.0)
        stalled = 0
        while target - self.sim_epoch() > 0.05:
            result = await self.stack.advance(
                to_epoch=target, max_real_seconds=self.config.speed.advance_max_real_seconds,
                **({"at_once": True} if at_once else {}),
            )
            self._note_clock(result["clock"])
            stats = result["stats"]
            self.recorder.append(
                "advances",
                {
                    "why": why,
                    **({"at_once": True} if at_once else {}),
                    "target": dt.datetime.fromtimestamp(target).isoformat(timespec="seconds"),
                    "sim_after": result["clock"]["sim_now"],
                    **stats,
                },
            )
            self._advance_totals["calls"] += 1
            self._advance_totals["steps"] += int(stats.get("steps", 0))
            self._advance_totals["jumped_seconds"] += int(stats.get("jumped_seconds", 0))
            self._advance_totals["real_ms"] += int(float(stats.get("real_seconds", 0.0)) * 1000)
            if stats.get("reached"):
                return
            stalled = stalled + 1 if not stats.get("steps") else 0
            if stalled >= 2:
                state = await self.stack.state()
                raise EngineError(
                    f"fast-forward is stuck ({why}): busy={state.get('busy')!r} "
                    f"inflight={state.get('inflight')} executor={state.get('executor_jobs')}"
                )

    # ------------------------------------------------------------- record keeping

    def _event(self, event_name: str, /, **fields: Any) -> None:
        assert self.recorder is not None
        self.recorder.append(
            "events", {"sim_time": self.sim_now().isoformat(timespec="seconds"), "event": event_name, **fields}
        )

    def _say(self, *, role: str, kind: str, text: str, session: PlannedSession, moment: dt.datetime, **extra: Any) -> int:
        """Put one message into the conversation record. Returns its number there."""
        assert self.recorder is not None
        self._conversation_seq += 1
        self._counts[f"{role}:{kind}"] += 1
        label = self._label(moment, session)
        self.recorder.append(
            "conversation",
            {
                "seq": self._conversation_seq,
                "sim_time": moment.isoformat(timespec="seconds"),
                "sim_day": logical_day(moment, self.config.start),
                "sim_label": label,
                "session_id": session.session_id,
                "role": role,
                "kind": kind,
                "text": text,
                **extra,
            },
        )
        if role == "assistant":
            # On her screen from now on; she sees it with the result of whatever she does next.
            self._fresh.append((moment.timestamp(), self._conversation_seq, text, kind))
        return self._conversation_seq

    def _on_simuser_call(self, record: LlmCallRecord) -> None:
        """Keep one of her model calls: its tokens, what it cost, and whether it found its prefix in the cache."""
        assert self.recorder is not None
        usd = usage_usd(
            record.model, prompt_tokens=record.prompt_tokens, cached_tokens=record.cached_tokens,
            completion_tokens=record.completion_tokens, cache_write_tokens=record.cache_write_tokens,
        )
        self._simuser_usd += usd
        previous = int(record.extra.get("previous_prompt_tokens") or 0)
        cached = int(record.extra.get("accepted_cached_tokens", record.cached_tokens) or 0)
        # Everything the call before sent is the beginning of this one: read back far less of it, the cache missed.
        missed = bool(record.ok and previous and cached < previous * CACHE_MISS_SHARE)
        self.recorder.append(
            "simuser_calls",
            {
                "sim_time": self.sim_now().isoformat(timespec="seconds"), **record.to_dict(),
                "cost_usd": round(usd, 6), "cache_missed": missed,
            },
        )
        if missed:
            self._counts["simuser_cache_misses"] += 1
            self._event(
                "simuser_cache_miss", previous_prompt_tokens=previous, prompt_tokens=record.prompt_tokens,
                cached_tokens=cached, cache_write_tokens=record.cache_write_tokens,
            )

    def _check_budget(self, where: str) -> None:
        """The simulated user's spending is the insurance against a run gone wrong: at the limit the run stops, resumably."""
        if self._simuser_budget_usd and self._simuser_usd >= self._simuser_budget_usd:
            self._event("simuser_budget_reached", spent_usd=round(self._simuser_usd, 4), budget_usd=self._simuser_budget_usd)
            self.log(
                f"[nekobox] the simulated user has cost ${self._simuser_usd:.2f} of the ${self._simuser_budget_usd:.2f} "
                "this run may spend on her; stopping (raise simuser.budget_usd in record/run_config.json to go on)"
            )
            self._stop_requested = True
            raise StopRequested(f"simulated user budget reached ({where})")

    async def _collect_from_child(self) -> None:
        """Pull what the child has observed since the last pull: outbound calls and wake-ups."""
        assert self.stack is not None and self.recorder is not None
        batch = await self.stack.calls(self._neko_call_cursor)
        # A whole batch is read and converted before any of it is written. An
        # entry of the wrong shape then leaves record and cursor as they were,
        # instead of half a batch that the next pull would write a second time.
        calls = [
            {**call, "sim_time": dt.datetime.fromtimestamp(call["sim_time"]).isoformat(timespec="seconds")}
            for call in batch["calls"]
        ]
        next_call_cursor = batch["next"]
        wakes = await self.stack.wakes(self._wake_cursor)
        origins, new_wakes, next_wake_cursor = list(wakes["origins"]), list(wakes["wakes"]), wakes["next"]
        # The child numbers its timer origins per boot; the run's own numbering
        # is by origin name, so wake-ups of every boot land in one table.
        # New names get their numbers here and are entered in the tables below,
        # once the record that carries them is written. Entered first, a write
        # that failed would leave numbers in memory that no record explains,
        # and the next pull, reading the same wake-ups again, would not send them.
        new_origins: dict[str, str] = {}
        pending_numbers: dict[str, int] = {}
        translated: list[list[Any]] = []
        for stamp, index in new_wakes:
            origin = origins[index] if 0 <= index < len(origins) else "?"
            number = self._wake_origin_index.get(origin, pending_numbers.get(origin))
            if number is None:
                number = len(self._wake_origins) + len(pending_numbers)
                pending_numbers[origin] = number
                new_origins[str(number)] = origin
            translated.append([stamp, number])
        for call in calls:
            self.recorder.append("neko_calls", call)
            self._call_seq_seen = max(self._call_seq_seen, int(call.get("seq") or 0))
        self._neko_call_cursor = next_call_cursor
        if translated:
            self.recorder.append(
                "wakes", {"boot": getattr(self.stack, "boot", 1), "new_origins": new_origins, "wakes": translated}
            )
        for origin, number in sorted(pending_numbers.items(), key=lambda item: item[1]):
            self._wake_origins.append(origin)
            self._wake_origin_index[origin] = number
        self._wake_cursor = next_wake_cursor

    async def _read_child_audit(self) -> None:
        """Take the running boot's network audit and call totals, for the run's own sums."""
        assert self.stack is not None
        net = await self.stack.net()
        self._net_current = {str(host): int(count) for host, count in (net.get("resolved") or {}).items()}
        # Which ports of this machine the stack connected to: its own, and none of the real application's.
        self._loopback_current = {
            str(address): int(count) for address, count in (net.get("connected") or {}).items()
            if str(address).rsplit(":", 1)[0] in _LOOPBACK_ADDRESSES
        }
        totals = (await self.stack.state()).get("totals") or {}
        self._totals_current = {str(name): int(count) for name, count in totals.items()}

    def _boot_is_over(self) -> None:
        """The running boot ended: what was read of it joins the sums of the boots before."""
        self._net_done.update(self._net_current)
        self._totals_done.update(self._totals_current)
        self._loopback_done.update(self._loopback_current)
        self._net_current = {}
        self._totals_current = {}
        self._loopback_current = {}

    def _net_resolved(self) -> dict[str, int]:
        return dict(self._net_done + Counter(self._net_current))

    def _child_totals(self) -> dict[str, int]:
        return dict(self._totals_done + Counter(self._totals_current))

    def _local_calls_by_port(self) -> list[dict[str, Any]]:
        """The stack's calls to this machine, per port, with the service each port was planned for.

        The sandbox starts the main and the memory server only. The other
        services the product talks to on this machine have a port in the plan
        and nothing listening on it, and the community address is pointed at
        a port nothing uses; the product keeps asking all of them. This table
        says how often, so that the tens of thousands of failed local calls
        of a day are accounted for by name.
        """
        names = self._port_names()
        names[_DEAD_PORT] = "community (pointed at a dead address)"
        table: dict[int, dict[str, Any]] = {}
        for key, count in self._child_totals().items():
            for prefix, field_name in ((LOCAL_CALLS_PREFIX, "calls"), (LOCAL_FAILED_PREFIX, "failed")):
                if key.startswith(prefix) and key[len(prefix):].isdigit():
                    port = int(key[len(prefix):])
                    row = table.setdefault(port, {"port": port, "service": names.get(port, "not in the port plan"), "calls": 0, "failed": 0})
                    row[field_name] = count
        for row in table.values():
            row["started_by_sandbox"] = row["service"] in _SERVICES_STARTED
        return [table[port] for port in sorted(table)]

    def _port_names(self) -> dict[int, str]:
        """Port -> service, over every leg of the run.

        The ports of earlier legs first: a run that was taken up again may
        have got another block of ports, and what was counted before the
        resume belongs to the services those ports were planned for then.
        """
        return {**self._earlier_port_names, **{port: name for name, port in self._ports.items()}}

    def _loopback_connections(self) -> dict[str, int]:
        return dict(self._loopback_done + Counter(self._loopback_current))

    def _wake_log(self) -> dict[str, Any]:
        """Every wake-up of the run, as one table, read back from the record."""
        assert self.recorder is not None
        origins: dict[int, str] = {}
        wakes: list[list[Any]] = []
        for row in self.recorder.read_stream("wakes"):
            for number, origin in (row.get("new_origins") or {}).items():
                origins[int(number)] = origin
            wakes.extend(row.get("wakes") or [])
        return {"origins": [origins.get(index, "?") for index in range(max(origins, default=-1) + 1)], "wakes": wakes}

    def _real_seconds(self) -> float:
        if not self._started_real:
            return round(self._real_seconds_before, 1)
        return round(self._real_seconds_before + (time.monotonic() - self._started_real), 1)

    def _write_progress(self, state: str | None = None, **extra: Any) -> None:
        if state is not None:
            self._state = state
        if self.layout is None:
            return
        runctl.write_progress(
            self.run_dir,
            {
                "state": self._state,
                "name": self.config.name,
                "run_dir": str(self.run_dir),
                "pid": os.getpid(),
                "pid_started": runctl.process_started(os.getpid()),
                # Says that whether this orchestrator lives can be read off the directory's lock.
                "owner_lock": self._owner is not None,
                "sim_time": self.sim_now().isoformat(timespec="seconds"),
                "sim_day": logical_day(self.sim_now(), self.config.start),
                "days": self.config.days,
                "days_done": self._day_done,
                "days_snapshotted": len(snapshots.list_days(self.run_dir)),
                "sessions_done": self._next_session,
                "sessions_total": len(self.plan),
                "current_session": self._current_session,
                "application_running": self.stack_up,
                "lid_closed": self._lid_virtual is not None,
                "application_closed_until": self._down_until.isoformat(timespec="seconds") if self._down_until else None,
                "boot": getattr(self.stack, "boot", 0) if self.stack is not None else 0,
                "control_port": (getattr(self.stack, "ports", None) or {}).get("control") if self.stack is not None else None,
                "real_seconds": self._real_seconds(),
                "updated_at": dt.datetime.now().isoformat(timespec="seconds"),
                "counts": {key: self._counts[key] for key in sorted(self._counts) if not key.endswith("_real_ms")},
                **extra,
            },
        )

    async def _control_point(self, where: str) -> None:
        """A safe place to stop or to wait: honour the control flags, then say where the run is."""
        if runctl.flag_is_set(self.run_dir, "stop"):
            self._stop_requested = True
            raise StopRequested(where)
        if runctl.flag_is_set(self.run_dir, "pause"):
            self._event("run_paused", where=where)
            self._write_progress("paused", paused_at=where)
            self.log(f"[nekobox] paused ({where}); remove {runctl.flag_path(self.run_dir, 'pause')} to go on")
            while runctl.flag_is_set(self.run_dir, "pause"):
                if runctl.flag_is_set(self.run_dir, "stop"):
                    self._stop_requested = True
                    raise StopRequested(where)
                await asyncio.sleep(1.0)
            if self.stack_up and self.stack is not None:
                # Simulated time went on at real speed meanwhile.
                await self._read_clock_again(after="pause")
            self._event("run_continued", where=where)
        self._write_progress("running")

    # ------------------------------------------------------------------- set-up

    def _build_plan(self) -> None:
        plan = build_plan(self.config, self.persona)
        self.downtimes, self.plan, self._home_days = plan.downtimes, plan.sessions, plan.home

    def _plan_summary(self) -> dict[str, Any]:
        return summarize(self.plan, days=self.config.days, downtimes=self.downtimes)

    def _load_library(self) -> None:
        visuals = self.config.visuals
        if not visuals.enabled:
            return
        if self.config.calendar and self.config.calendar != self.config.persona:
            # The scenes are tied to facts of the persona's own calendar.
            self._warnings.append(f"no pictures in this run: the picture library does not belong to calendar {self.config.calendar!r}")
            return
        directory = Path(visuals.library_dir).expanduser() if visuals.library_dir else None
        self.library = Library(self.persona, directory=directory)
        drawn = self.library.render_templates()
        summary = self.library.summary()
        self.log(
            f"[nekobox] picture library {summary['directory']}: {summary['pictures_on_disk']} of "
            f"{summary['scenes']} scenes have a picture" + (f" ({len(drawn)} drawn now)" if drawn else "")
        )
        if summary["missing"]:
            self._warnings.append(
                f"{len(summary['missing'])} scenes have no picture and will not be used: {summary['missing']} "
                "(generated pictures are made with `python -m tests.nekobox visuals generate`)"
            )

    def prepare(self) -> None:
        """Everything before the stack starts: checks, keys, plan, run directory."""
        config = self.config
        self._warnings = preflight(config, self.persona)
        model = keys.resolve_model_config(
            provider=config.simuser.provider,
            model=config.simuser.model,
            key_source=config.simuser.key_source,
            max_tokens=config.simuser.max_tokens,
            timeout=config.simuser.timeout,
        )
        self._build_plan()
        self._load_library()
        for warning in self._warnings:
            self.log(f"[nekobox] warning: {warning}")
        paths.ensure_data_dirs()
        if self.resuming:
            self._prepare_resume()
        else:
            self.layout = provision.provision(
                self.run_dir,
                core_api=config.neko.core_api,
                assist_api=config.neko.assist_api,
                character_name=config.neko.character_name,
                language=config.neko.language,
                user_profile=self.persona.profile,
                core_config_overrides=config.neko.core_config_overrides,
            )
            self._take_ownership()
            self.recorder = RunRecorder(self.layout.record)
            self.ledger = Ledger(self.persona, path=self.recorder.path("ledger.jsonl"))
        assert self.recorder is not None and self.ledger is not None
        self.simuser = SimulatedUser(
            self.persona, self.ledger, model, character_name=config.neko.character_name,
            context_path=self.recorder.path(CONTEXT_FILE), extra_body=config.simuser.extra_body,
            on_call=self._on_simuser_call,
        )
        self._simuser_budget_usd = simuser_budget_usd(config)
        if self.resuming:
            self._take_up_her_side()
        else:
            self.simuser.begin()
            self.recorder.write_json(
                "run_config.json",
                {**config.to_record(), "simuser_model": model.summary(), "simuser_writing": self._writing_note()},
            )
        self.recorder.write_json(
            "plan.json",
            {
                "summary": self._plan_summary(),
                "fingerprint": plan_fingerprint(self.plan, self.downtimes),
                "sessions": [session.to_dict() for session in self.plan],
                "app_closed": [downtime.to_dict() for downtime in self.downtimes],
                "pictures": self.library.summary() if self.library is not None else None,
            },
        )

    def _writing_note(self) -> dict[str, Any]:
        """How the simulated user is written, for ``run_config.json`` and the report."""
        assert self.simuser is not None
        return {
            "version": WRITING_VERSION, "name": WRITING_NAME, "prompt_digest": self.simuser.prompt_digest,
            "api": "responses", "budget_usd": round(self._simuser_budget_usd, 2),
        }

    def _take_up_her_side(self) -> None:
        """A resumed run: her context read back from its file, checked against what the checkpoint kept of it."""
        assert self.simuser is not None and self.recorder is not None
        kept = self._resume_simuser or {}
        try:
            self.simuser.restore(self.recorder.path(CONTEXT_FILE))
        except ContextError as exc:
            raise EngineError(f"the simulated user's context cannot be taken up: {exc}") from exc
        items, digest = len(self.simuser.context), self.simuser.context.digest()
        if items != int(kept.get("context_items") or 0) or digest != kept.get("context_sha256"):
            raise EngineError(
                f"the simulated user's context read back ({items} items, {digest[:16]}) is not the one the checkpoint "
                f"kept ({kept.get('context_items')} items, {str(kept.get('context_sha256'))[:16]})"
            )
        between = kept.get("between") or {}
        self._her = {
            "last_left": between.get("last_left"), "last_left_day": int(between.get("last_left_day") or 0),
            "last_how": str(between.get("last_how") or ""), "closed": list(between.get("closed") or []),
            "unseen": [list(item) for item in between.get("unseen") or []],
            "window_left_open": bool(between.get("window_left_open")),
            "window_closed_at": between.get("window_closed_at"),
        }
        self.simuser.shown_fact_ids = set(kept.get("shown_fact_ids") or [])
        self.simuser.last_prompt_tokens = int(kept.get("last_prompt_tokens") or 0)
        self._her_checks = Counter(kept.get("checks_by_day") or {})
        self._her_days = {str(day): {str(key): int(value) for key, value in counts.items()} for day, counts in (kept.get("days") or {}).items()}
        # What she cost is not taken back with the record: the calls of the half days that were cut off
        # (kept under record/discarded/) were paid for too, and count against the budget.
        calls = [self.recorder.path("simuser_calls.jsonl")]
        calls += sorted((self.recorder.dir / "discarded").glob("*/simuser_calls.jsonl"))
        self._simuser_usd = sum(
            usage_usd(
                str(row.get("model") or ""), prompt_tokens=int(row.get("prompt_tokens") or 0),
                cached_tokens=int(row.get("cached_tokens") or 0), completion_tokens=int(row.get("completion_tokens") or 0),
                cache_write_tokens=int(row.get("cache_write_tokens") or 0),
            )
            for path in calls for row in records.iter_jsonl(path)
        )
        self._event("simuser_context_restored", items=items, sha256=digest, matches_checkpoint=True)

    def _take_ownership(self) -> None:
        """Become the one orchestrator of the run directory, or refuse to go on."""
        if self._owner is not None:
            return
        # More than one try: whoever asks whether a run can be resumed holds
        # the lock for the instant of asking, and that is not an orchestrator.
        for attempt in range(OWNERSHIP_ATTEMPTS):
            self._owner = runctl.hold_run(self.run_dir)
            if self._owner is not None:
                break
            if attempt + 1 < OWNERSHIP_ATTEMPTS:
                time.sleep(OWNERSHIP_RETRY_SECONDS)
        if self._owner is None:
            raise EngineError(
                f"another orchestrator is at work in {self.run_dir}; a run directory has one at a time"
            )
        # Whoever launched this process is looking for the directory it runs in.
        runctl.note_launch(self.run_dir)

    def _release_ownership(self) -> None:
        owner, self._owner = self._owner, None
        if owner is not None:
            owner.release()

    def _wait_for_the_last_stack(self) -> filelock.HeldLock:
        """Go on only once the stack of the leg before is gone; refuse when it does not go.

        Returns the stack's lock, held. It is kept until everything is back
        in place: a stack that was still coming up when its orchestrator was
        killed has not asked for the lock yet, and would get it, and write,
        the moment it were let go.

        An orchestrator that was killed lets go of the run directory at once.
        The stack it started notices seconds later and then winds down, and
        until it is gone it still writes to the data root and the record: its
        last model calls come back, its servers flush what they hold. Put back
        to a snapshot under it, the run would be the snapshot with that
        stack's last writes on top.
        """
        deadline = time.monotonic() + LAST_STACK_WAIT_SECONDS
        said = False
        while True:
            free = runctl.hold_stack(self.run_dir)
            if free is not None:
                return free
            if time.monotonic() >= deadline:
                holder = runctl.stack_holder(self.run_dir).get("pid")
                raise EngineError(
                    f"the stack of this run's last leg (process {holder}) is still running after "
                    f"{LAST_STACK_WAIT_SECONDS:.0f} s; nothing was put back. End that process, then resume again"
                )
            if not said:
                said = True
                self.log("[nekobox] the stack of the leg before is still winding down; waiting for it to be gone")
            time.sleep(LAST_STACK_WAIT_POLL_SECONDS)

    def _resumable_checkpoint(self) -> tuple[int, dict[str, Any]]:
        """The checkpoint a resume starts from, after everything that can be checked without writing."""
        found = snapshots.latest_resumable(self.run_dir)
        if found is None:
            raise EngineError(f"{self.run_dir} has no end-of-day snapshot to resume from")
        day, checkpoint = found
        if checkpoint.get("version") != CHECKPOINT_VERSION:
            raise EngineError(f"snapshot of day {day} was written by another version of nekobox")
        her = checkpoint.get("simuser") or {}
        written_now = prompt_digest(self.persona, character_name=self.config.neko.character_name)
        if her.get("writing_version") != WRITING_VERSION or her.get("prompt_digest") != written_now:
            raise EngineError(
                f"the simulated user of this run was written as version {her.get('writing_version')} "
                f"({her.get('prompt_digest')}); this code writes version {WRITING_VERSION} ({written_now}): "
                "her context would not go on as it was"
            )
        fingerprint = plan_fingerprint(self.plan, self.downtimes)
        if checkpoint.get("plan_fingerprint") != fingerprint:
            raise EngineError(
                f"the plan built now ({fingerprint}) is not the plan this run was stopped in "
                f"({checkpoint.get('plan_fingerprint')}): the code or the configuration changed since"
            )
        self.layout = provision.run_paths(self.run_dir)
        # What the checkpoint says was on record has to be there still. Memory
        # put back to that day with half of that day's conversation gone would
        # be a run that knows things its record cannot show.
        try:
            snapshots.check_streams(
                self.layout.record, checkpoint["stream_offsets"], keep=_DOCUMENT_FILES | _RETIRED_ON_RESUME
            )
        except snapshots.SnapshotError as exc:
            raise EngineError(f"the record of {self.run_dir} is not what the snapshot of day {day} left: {exc}") from exc
        return day, checkpoint

    def _put_back(
        self, day: int, checkpoint: dict[str, Any]
    ) -> tuple[Any, dict[str, int], dict[str, int] | None, list[int], list[str]]:
        """Put the data root, the record and the stack's logs back to where the checkpoint of ``day`` left them."""
        restored = snapshots.restore_root(self.run_dir, self.layout.root, day)
        discarded = snapshots.new_discard_dir(self.layout.record)
        cut = snapshots.cut_back_streams(
            self.layout.record, checkpoint["stream_offsets"], keep=_DOCUMENT_FILES, retire=_RETIRED_ON_RESUME,
            discarded=discarded,
        )
        # The stack's logs go back to the checkpoint too. Everything counted from
        # them (which loop worked on which day) would otherwise count the half
        # day that is run again twice. A checkpoint of an earlier version has
        # no sizes for them; then they are left as they are.
        cut_logs: dict[str, int] | None = None
        rotated: list[str] = []
        if isinstance(checkpoint.get("log_offsets"), dict):
            # Looked for before the cut, which moves away every file the checkpoint does not know.
            rotated = snapshots.rotated_since(self.layout.root / "logs", checkpoint["log_offsets"])
            cut_logs = snapshots.cut_back_streams(
                self.layout.root / "logs", checkpoint["log_offsets"], discarded=discarded / "logs"
            )
        # A snapshot of a later day (one taken while the stack was at work cannot be resumed from) shows
        # a day that is about to be walked again. It goes with the rest of what is set aside.
        retired = snapshots.retire_days_after(self.run_dir, day, discarded / "snapshots")
        return restored, cut, cut_logs, retired, rotated

    def _prepare_resume(self) -> None:
        """Put the run back to its latest end-of-day snapshot and take up its state from there."""
        # The run directory is this orchestrator's from before the checkpoint is
        # chosen. Chosen first, it could be a day behind by the time the lock is
        # had: another orchestrator may have run a day and let go in between,
        # and that finished day would be put back and run a second time.
        self._take_ownership()
        try:
            day, checkpoint = self._resumable_checkpoint()
            no_stack = self._wait_for_the_last_stack()
        except BaseException:
            # Nothing was written; the directory is nobody's again.
            self._release_ownership()
            raise
        try:
            restored, cut, cut_logs, retired, rotated = self._put_back(day, checkpoint)
        finally:
            # Let go only now, whether it worked or not: the next stack this orchestrator starts asks for it.
            no_stack.release()
        self.recorder = RunRecorder(self.layout.record)
        self.ledger = Ledger.load(self.persona, self.recorder.path("ledger.jsonl"))
        # Her context is read back once she exists (prepare); what the checkpoint kept of it is checked then.
        self._resume_simuser = checkpoint.get("simuser") or {}
        self._resume_features = dict(self._resume_simuser.get("features") or {})
        for row in self.recorder.read_stream("wakes"):
            for number, origin in (row.get("new_origins") or {}).items():
                while len(self._wake_origins) <= int(number):
                    self._wake_origins.append("?")
                self._wake_origins[int(number)] = origin
                self._wake_origin_index[origin] = int(number)
        state = checkpoint["rng_state"]
        self.rng.setstate((state[0], tuple(state[1]), state[2]))
        self._counts = Counter(checkpoint["counts"])
        self._advance_totals = Counter(checkpoint["advance_totals"])
        self._conversation_seq = int(checkpoint["conversation_seq"])
        self._last_user_message_epoch = float(checkpoint["last_user_message_epoch"])
        self._next_session = int(checkpoint["next_session"])
        self._day_done = day
        self._call_seq_seen = int(checkpoint.get("call_seq_seen") or 0)
        self._net_done = Counter(checkpoint.get("net_resolved") or {})
        self._loopback_done = Counter(checkpoint.get("loopback_connections") or {})
        self._totals_done = Counter(checkpoint.get("child_totals") or {})
        self._earlier_port_names = {
            int(port): str(name) for port, name in (checkpoint.get("port_names") or {}).items() if str(port).isdigit()
        }
        self._real_seconds_before = float(checkpoint.get("real_seconds") or 0.0)
        self._frozen_sim = float(checkpoint["sim_epoch"])
        down_until = checkpoint.get("down_until")
        self._down_until = dt.datetime.fromisoformat(down_until) if down_until else None
        self._down_kind = str(checkpoint.get("down_kind") or "")
        self._resume_boot = int(checkpoint.get("boot") or 0)
        self._resumed_running = bool(checkpoint.get("stack_running"))
        pending = checkpoint.get("pending_closure")
        self._pending_closure = pending if isinstance(pending, dict) else None
        self._timed = [dict(item) for item in checkpoint.get("timed") or [] if isinstance(item, dict)]
        self._resume_lid = bool(checkpoint.get("lid_closed"))
        self._resume_window = str(checkpoint.get("window_session") or "")
        timer = checkpoint.get("window_timer")
        self._resume_timer = timer if isinstance(timer, dict) else None
        close_at = checkpoint.get("window_close_at")
        self._resume_window_close_at = float(close_at) if close_at is not None else None
        self._counts["resumes"] += 1
        self._event(
            "run_resumed", from_day=day, checkpoint_sim_time=checkpoint["sim_time"], next_session=self._next_session,
            restored_files=restored["files"], cut_back=cut, cut_back_logs=cut_logs, retired_snapshots=retired,
            rotated_logs=rotated,
            pending_closure=self._pending_closure,
        )
        # The snapshot's own event was written after its checkpoint and went with the cut.
        self._event("day_snapshot", day=day, snapshot=snapshots.read_meta(self.run_dir, day), read_back=True)
        self.log(
            f"[nekobox] resuming after day {day} ({checkpoint['sim_time']}); "
            f"{len(self.plan) - self._next_session} of {len(self.plan)} sessions to go"
        )
        if rotated:
            self.log(
                f"[nekobox] warning: the stack rotated {len(rotated)} log file(s) after the checkpoint ({rotated[0]}); "
                "what is counted from the logs of the day that is walked again may be off"
            )

    def _her_checkpoint(self) -> dict[str, Any]:
        """What a resume needs of her side beyond the record: how far her context went, and her state between moments."""
        assert self.simuser is not None
        return {
            "writing_version": WRITING_VERSION,
            "prompt_digest": self.simuser.prompt_digest,
            "context_items": len(self.simuser.context),
            "context_sha256": self.simuser.context.digest(),
            "between": {**self._her, "unseen": [list(item) for item in self._her["unseen"]]},
            "shown_fact_ids": sorted(self.simuser.shown_fact_ids),
            "last_prompt_tokens": self.simuser.last_prompt_tokens,
            "checks_by_day": dict(self._her_checks),
            "days": {day: dict(counts) for day, counts in self._her_days.items()},
            # What the page keeps in the browser: the tour's rounds, the icebreaker's days, the labels used.
            "features": self.features.to_dict() if self.features is not None else {},
        }

    def _checkpoint(self, day: int) -> dict[str, Any]:
        assert self.layout is not None and self.stack is not None
        state = self.rng.getstate()
        # The hours awake so far go into the counts the checkpoint keeps; the stretch goes on from here.
        self._note_awake()
        if self.awake:
            self._awake_from = self.sim_epoch()
        return {
            "version": CHECKPOINT_VERSION,
            "day": day,
            "sim_time": self.sim_now().isoformat(timespec="seconds"),
            "sim_epoch": self.sim_epoch(),
            "stack_running": self.stack_up,
            "down_until": self._down_until.isoformat(timespec="seconds") if self._down_until else None,
            "down_kind": self._down_kind,
            "next_session": self._next_session,
            "plan_fingerprint": plan_fingerprint(self.plan, self.downtimes),
            "rng_state": [state[0], list(state[1]), state[2]],
            "counts": dict(self._counts),
            "advance_totals": dict(self._advance_totals),
            "conversation_seq": self._conversation_seq,
            "last_user_message_epoch": self._last_user_message_epoch,
            "call_seq_seen": self._call_seq_seen,
            "net_resolved": self._net_resolved(),
            "loopback_connections": self._loopback_connections(),
            "child_totals": self._child_totals(),
            "port_names": {str(port): name for port, name in self._port_names().items()},
            "boot": getattr(self.stack, "boot", 1),
            "real_seconds": self._real_seconds(),
            "stream_offsets": snapshots.stream_offsets(self.layout.record),
            "log_offsets": snapshots.stream_offsets(self.layout.root / "logs"),
            "pending_closure": self._pending_closure,
            "timed": [dict(item) for item in self._timed],
            "lid_closed": self._lid_virtual is not None,
            # The window she left open, if one is: a resumed run opens it again (its stack is a new one).
            "window_session": self._page_session.session_id if self._page_session is not None and self.front is not None
            and self.front.window_open else "",
            # Its proactive timer and the stay it is in: the window goes on as it was, a stopped one stays stopped.
            "window_timer": self._window_timer_state(),
            # And when it is closed for her, if she walked away from it: put back, it is closed at the same time.
            "window_close_at": self._window_close_at,
            "simuser": self._her_checkpoint(),
        }

    # ------------------------------------------------- the application, on and off

    async def _start_stack(self, at: dt.datetime, *, why: str) -> None:
        """Start the stack with simulated time at ``at``."""
        assert self.stack is not None
        self.stack.call_seq_base = self._call_seq_seen
        started = time.monotonic()
        state = await self.stack.start(start_iso=at.isoformat(timespec="seconds"))
        self._frozen_sim = None
        self._lid_virtual = None
        self._down_until = None
        self._down_kind = ""
        self._note_clock(state["clock"])
        self._awake_from = self.sim_epoch()
        self._neko_call_cursor = 0
        self._wake_cursor = 0
        self._screen_scene = None
        self._counts["boots"] += 1
        self._counts["boot_real_ms"] += int((time.monotonic() - started) * 1000)
        self._event(
            "app_started", boot=self.stack.boot, why=why, real_seconds=round(time.monotonic() - started, 1),
            shims=len(state.get("shims") or []),
        )
        self.log(f"[nekobox] application started (boot {self.stack.boot}, {why}), simulated time {state['clock']['sim_now']}")
        await self._set_desktop(None, attended=False)

    def _note_awake(self) -> None:
        """Count the stretch the stack has been awake up to now; the caller says whether a new one begins."""
        if self._awake_from is not None:
            self._counts["awake_sim_seconds"] += max(0, int(round(self.sim_epoch() - self._awake_from)))
            self._awake_from = None

    async def _close_window_with_app(self, kind: str, session: PlannedSession | None) -> None:
        """The application goes, and its chat window with it: what the window still held is filed."""
        assert self.front is not None
        owner = self._page_session or session
        if not self.front.window_open:
            return
        if owner is None:
            await self._page_goes()
            await self.front.close()
            return
        await self._close_page(owner, ok=True, ending=f"app_{kind}")

    async def _stop_stack(
        self, *, kind: str, killed: bool, until: dt.datetime | None, tell_later: bool = True, how: str = "",
        session: PlannedSession | None = None,
    ) -> None:
        """Stop the stack: in order, or killed. Simulated time stands still until it is started again.

        The chat window goes with the application: closed first when it is
        quit in order, as the application closes its windows; with it, when
        it is killed. ``tell_later``: she hears of it when she next sits down
        (it happened while she was not in a moment, or she did it herself and
        the block says how she left). ``how`` says more about the kind (a
        night with the computer shut down: ``overnight``, ``shutdown``).
        """
        assert self.stack is not None and self.front is not None
        exit_code: int | None
        if killed:
            try:
                await self._collect_from_child()
                await self._read_child_audit()
            except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError) as exc:
                self._event("collect_failed", error=f"{type(exc).__name__}: {exc}"[:300])
            frozen_at = self.sim_epoch()
            exit_code = await self.stack.kill()
            owner = self._page_session or session
            if self.front.window_open:
                # Killed under it: the socket dies with the application; what it held is filed as it was.
                await self._page_goes(server_gone=True)
                leftover = await self.front.close() or []
                if owner is not None:
                    for turn in leftover:
                        self._record_unsolicited(turn, owner, kind="proactive", taken_at=kind)
                    self._event(
                        "page_closed", session_id=owner.session_id, ending=f"app_{kind}", ok=True, closed_by="server",
                        server_close=self.front.closed_by_server,
                    )
                self._page_session = None
                self._page_opening = False
                self._screen_scene = None
                # The window went with the application: nothing is left to close for her.
                self._window_close_at = None
        else:
            await self._close_window_with_app(kind, session)
            try:
                await self.stack.wait_quiet(SETTLE_SECONDS)
                await self._collect_from_child()
                await self._read_child_audit()
            except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError) as exc:
                self._event("collect_failed", error=f"{type(exc).__name__}: {exc}"[:300])
            frozen_at = self.sim_epoch()
            exit_code = await self.stack.stop(reason=f"nekobox:{kind}")
        self._boot_is_over()
        self._note_awake()
        self._lid_virtual = None
        self._frozen_sim = frozen_at
        self._down_until = until
        self._down_kind = kind
        self._timer = None
        label = f"{kind}:{how}" if how else kind
        if tell_later:
            self._her["closed"].append(label)
        self._counts[f"app_closed:{label}"] += 1
        self._event(
            "app_stopped", kind=kind, how=how, killed=killed, exit_code=exit_code, boot=self.stack.boot,
            until=until.isoformat(timespec="seconds") if until else None,
        )
        self.log(
            f"[nekobox] application {'killed' if killed else 'closed'} ({label}) at "
            f"{self.sim_now().strftime('%m-%d %H:%M')}" + (f", back at {until.strftime('%m-%d %H:%M')}" if until else "")
        )

    async def _close_lid(self, *, kind: str, tell_later: bool) -> None:
        """The lid of her laptop is closed: the stack sleeps, its clock stands still until the lid is opened.

        Whatever was in flight is let finish first, as a laptop finishes what
        it is doing before it sleeps. The chat window, open or not, stays as it is.
        """
        assert self.stack is not None
        try:
            await self.stack.wait_quiet(SETTLE_SECONDS)
            await self._collect_from_child()
            await self._read_child_audit()
        except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError) as exc:
            self._event("collect_failed", error=f"{type(exc).__name__}: {exc}"[:300])
        self._note_awake()
        self._lid_virtual = self._lid_since = self.sim_epoch()
        # The lid came first: a window she walked away from stays open under it, and she finds it so.
        self._window_close_at = None
        if tell_later:
            self._her["closed"].append(f"{kind}:lid")
        self._counts[f"lid_closed:{kind}"] += 1
        self._event("lid_closed", kind=kind, window_open=bool(self.front is not None and self.front.connected))
        self.log(f"[nekobox] lid closed ({kind}) at {self.sim_now().strftime('%m-%d %H:%M')}")

    async def _open_lid(self, *, why: str) -> None:
        """The lid is opened: the stack's clock goes to now in one jump, and whatever came due fires, once, together."""
        assert self._lid_virtual is not None
        target, closed_at = self._lid_virtual, self._lid_since
        self._lid_virtual = self._lid_since = None
        await self._advance(to=dt.datetime.fromtimestamp(target), why="lid_closed", at_once=True)
        self._awake_from = self.sim_epoch()
        self._counts["lid_opened"] += 1
        self._event(
            "lid_opened", why=why, closed_minutes=round((target - closed_at) / 60.0) if closed_at is not None else None,
        )

    async def _settle(self) -> bool:
        """Wait for the stack to be quiet and bring in what it has to hand over. False when it would not settle."""
        assert self.stack is not None
        if not self.stack_up:
            return True
        try:
            settled = await self.stack.wait_quiet(SETTLE_SECONDS)
            quiet = bool(settled.get("quiet", True)) if isinstance(settled, dict) else True
            await self._collect_from_child()
            await self._read_child_audit()
        except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError) as exc:
            quiet = False
            self._event("collect_failed", error=f"{type(exc).__name__}: {exc}"[:300])
        return quiet

    async def _snapshot_of(self, day: int, quiet: bool) -> tuple[dict[str, Any], bool]:
        """Take the snapshot of ``day``, again when something was written under the copy. Returns it and whether it is quiet.

        The stack is quiet when the copy starts, and nothing holds it still
        while the copy is made: its timers go on, and one of them may write to
        memory or call a model in that moment. A copy made across such a write
        does not go with the sizes its checkpoint took of the record, and may
        have files from two moments in it. The state of the data root and of
        the record before and after the copy says whether that happened; when
        it did, the snapshot is taken again, and after the last try it is kept
        like one of a stack that was not quiet: for what it shows of the day,
        and not as one a resume starts from.
        """
        assert self.layout is not None

        def take(checkpoint: dict[str, Any] | None, quiet_now: bool) -> dict[str, Any]:
            return snapshots.take(
                self.run_dir,
                self.layout.root,
                day=day,
                sim_time=self.sim_now().isoformat(timespec="seconds"),
                character_name=self.config.neko.character_name,
                stack_running=self.stack_up,
                checkpoint=checkpoint,
                quiet=quiet_now,
            )

        for attempt in range(SNAPSHOT_ATTEMPTS):
            if not quiet:
                break
            if not self.stack_up:
                return take(self._checkpoint(day), True), True  # nobody is there to write under it
            before = snapshots.root_state(self.layout.root)
            checkpoint = self._checkpoint(day)
            # Copied without its checkpoint. It gets one below, after the copy was looked at: killed in
            # between, this run leaves a snapshot nobody resumes from, not one that may be half and half.
            take(None, True)
            written = snapshots.written_between(before, snapshots.root_state(self.layout.root))
            sizes = snapshots.stream_offsets(self.layout.record)
            taken = checkpoint["stream_offsets"]
            written += [f"record/{name}" for name in sorted(sizes.keys() | taken.keys()) if sizes.get(name) != taken.get(name)]
            if not written:
                return snapshots.make_resumable(self.run_dir, day, checkpoint), True
            self._counts["snapshots_retaken"] += 1
            self._event("day_snapshot_written_under", day=day, attempt=attempt + 1, written=written[:8])
            if attempt + 1 < SNAPSHOT_ATTEMPTS:
                quiet = await self._settle()
        # A stack that was still at work, or that kept writing: the copy is kept for what it shows of the
        # day (the counts, the difference to the day before), marked as taken that way, without a checkpoint.
        return take(None, False), False

    async def _end_of_day(self, day: int) -> None:
        """Snapshot the data root as the end of ``day`` and note what changed in memory."""
        assert self.layout is not None and self.stack is not None
        quiet = await self._settle()
        self._day_done = day
        # Written before the checkpoint takes the streams' sizes, so that a run
        # resumed from this day still has the event that says the day ended.
        self._event("day_end", day=day, application_running=self.stack_up)
        if self.config.snapshots.enabled:
            started = time.monotonic()
            if self._current_session:
                # A day that ends inside one of her moments (a restart running past four o'clock): the copy is
                # kept for what it shows, but no run is resumed from the middle of a moment it could not finish.
                self._event("day_snapshot_inside_a_moment", day=day, session_id=self._current_session)
                quiet = False
            meta, quiet = await self._snapshot_of(day, quiet)
            if not quiet:
                self._event("day_snapshot_while_busy", day=day)
                self._counts["snapshots_while_busy"] += 1
            self._counts["snapshot_real_ms"] += int((time.monotonic() - started) * 1000)
            self._event("day_snapshot", day=day, snapshot=meta)
            self.log(
                f"[nekobox] end of day {day}: " + ", ".join(
                    f"{name} {meta['counts'].get(name, 0)} (+{change['added']} -{change['removed']} ~{change['changed']})"
                    for name, change in meta["changes"].items()
                )
            )
        self._write_progress()

    async def _reach(self, target: dt.datetime, *, why: str) -> None:
        """Bring the run to ``target`` between her moments, handling on the way every day that ends,
        every reopening that is due, every restart or crash that comes at its time, and the closing of
        the window she walked away from.

        A window she left open stays open with the proactive timer running and
        nobody at the machine (see :meth:`_move_to`) until it is closed for her
        (``routine.walk_away_linger_seconds`` after she left), or something
        else comes first: whatever comes first counts.
        """
        while True:
            due: list[tuple[dt.datetime, int, str]] = []
            if self._day_done < self.config.days:
                boundary = self.day_end(self._day_done + 1)
                if boundary <= target:
                    due.append((boundary, 0, "day_end"))
            if not self.stack_up and self._down_until is not None and self._down_until <= target:
                due.append((self._down_until, 1, "reopen"))
            timed = self._next_timed(target.timestamp())
            if timed is not None:
                due.append((dt.datetime.fromtimestamp(timed["at"]), 2, "timed"))
            if self._window_close_at is not None and self._window_close_at <= target.timestamp():
                due.append((dt.datetime.fromtimestamp(self._window_close_at), 3, "window_close"))
            if not due:
                break
            moment, _order, what = min(due)
            await self._control_point(what)
            if what == "reopen":
                # Restarts and crashes whose time came while it was off do not happen.
                self._frozen_sim = max(self.sim_epoch(), moment.timestamp())
                self._drop_missed_timed()
                await self._start_stack(max(moment, self.sim_now()), why=f"reopened after {self._down_kind}")
                continue
            await self._move_to(moment, why="until_day_end" if what == "day_end" else why)
            if what == "timed":
                assert timed is not None
                await self._fire_timed(timed, present=False, moment=None)
                continue
            if what == "window_close":
                await self._close_window_left_open()
                continue
            await self._end_of_day(self._day_done + 1)
        await self._move_to(target, why=why)

    async def _close_window_left_open(self) -> None:
        """The window she walked away from has stood open long enough: it is closed for her, nobody there.

        What NEKO said into it up to then is still hers to see when she is
        back, as it would be in the window's history; her next block says how
        long the window stayed open and when it was closed.
        """
        assert self.front is not None
        self._window_close_at = None
        session = self._page_session
        if session is None or not self.front.window_open:
            return
        await self._close_page(session, ok=True, ending="left_open_too_long")
        self._fold_unseen()
        now = self.sim_now()
        self._her["window_closed_at"] = now.isoformat(timespec="seconds")
        left = self._her.get("last_left")
        minutes = round((now - dt.datetime.fromisoformat(left)).total_seconds() / 60.0, 1) if left else None
        self._counts["windows_closed_for_her"] += 1
        self._event("window_closed_for_her", session_id=session.session_id, open_minutes=minutes)

    async def _move_to(self, when: dt.datetime, *, why: str) -> None:
        """Let simulated time go on to ``when`` outside her moments, whatever state the computer is in.

        Off, or with the lid closed, nothing runs: the clock only moves on
        paper. On, with a window she left open, the window's proactive timer
        runs as on a page nobody is looking at, and what NEKO says joins what
        she has not seen yet. Otherwise the stack is fast-forwarded.
        """
        epoch = when.timestamp()
        if self._lid_virtual is not None:
            self._lid_virtual = max(self._lid_virtual, epoch)
        elif not self.stack_up:
            self._frozen_sim = max(self.sim_epoch(), epoch)
        else:
            if self.front is not None and self.front.connected and self._page_session is not None and epoch > self.sim_epoch():
                await self._idle(self._page_session, epoch - self.sim_epoch(), attended=False, until=epoch)
                self._fold_unseen()
            # The rest of the way, or all of it: no window, or one the server dropped in the meantime.
            if epoch > self.sim_epoch():
                await self._advance(to=when, why=why)
        self._drop_missed_timed()

    def _fold_unseen(self) -> None:
        """What NEKO said with nobody at the window joins what she will see when she is back."""
        self._her["unseen"].extend([epoch, seq, text] for epoch, seq, text, _kind in self._fresh)
        self._fresh = []

    # ------------------------------------------------------------- restarts and crashes

    def _plan_timed(self, session: PlannedSession, started: float) -> None:
        """The restart or crash planned inside this moment: from now on it is waiting for its time.

        Counted from when the moment really began (``started``, simulated epoch), which is its planned start
        unless something before it ran late.
        """
        for item in self.downtimes:
            if item.timed and item.session_id == session.session_id:
                self._timed.append({
                    "downtime_id": item.downtime_id, "kind": item.kind, "session_id": session.session_id,
                    "at": started + item.at_seconds, "downtime_seconds": item.downtime_seconds,
                })

    def _next_timed(self, until: float) -> dict[str, Any] | None:
        """The earliest restart or crash due by ``until`` that can happen: the application running, the lid open."""
        if not self.awake:
            return None
        due = [item for item in self._timed if float(item["at"]) <= until]
        return min(due, key=lambda item: float(item["at"])) if due else None

    def _drop_missed_timed(self) -> None:
        """A restart or crash whose time came while the application was not running, or asleep, does not happen."""
        if self.awake:
            return
        now = self.sim_epoch()
        for item in [item for item in self._timed if float(item["at"]) <= now]:
            self._timed.remove(item)
            self._event(f"{item['kind']}_not_reached", downtime_id=item["downtime_id"], session_id=item["session_id"])
            self._counts[NOT_REACHED_COUNT.get(str(item["kind"]), f"{item['kind']}_not_reached")] += 1

    async def _timed_now(self, moment: "_Moment") -> str:
        """Before she does the next thing: a restart or crash whose time has come happens, with her there."""
        told = ""
        while not moment.over:
            item = self._next_timed(self.sim_epoch())
            if item is None:
                break
            told += await self._fire_timed(item, present=True, moment=moment)
        self._drop_missed_timed()
        return told

    async def _fire_timed(self, item: dict[str, Any], *, present: bool, moment: "_Moment | None") -> str:
        """A restart or a crash, now. Returns what she sees of it, when she is in a moment.

        A restart stops the application in order; the computer comes back by
        itself a few minutes later and the application starts with it, its
        window closed. A crash kills it, nothing settled: with her at the
        screen she opens it again a few minutes later (and the window, if it
        was open); otherwise it stays closed until she opens it.
        """
        assert self.front is not None
        self._timed.remove(item)
        kind = str(item["kind"])
        down = float(item["downtime_seconds"])
        minutes = max(1, round(down / 60.0))
        in_moment = moment is not None and not moment.over
        session = moment.session if moment is not None else self._page_session
        stamp = clock(self.sim_now())
        if kind == "restart":
            self._event("app_restart", downtime_id=item["downtime_id"], in_moment=in_moment, present=present)
            back = self.sim_now() + dt.timedelta(seconds=down)
            await self._stop_stack(kind="restart", killed=False, until=back, tell_later=not in_moment, session=session)
            # The computer comes back by itself; a day that ends meanwhile ends first.
            await self._reach(back, why="restart")
            if moment is not None and in_moment:
                moment.restarted = True
                return (
                    f"\n[{stamp}] 电脑要装更新，自己重启了一次。过了 {minutes} 分钟软件跟着开机又启动了，聊天窗口是关着的。"
                )
            return ""
        window_was_open = self.front.connected
        self._event("app_crash", downtime_id=item["downtime_id"], in_moment=in_moment, present=present)
        await self._stop_stack(kind="crash", killed=True, until=None, tell_later=not in_moment, session=session)
        if moment is None or not in_moment:
            return ""
        moment.crashed = True
        if not present:
            return f"\n[{stamp}] 你不在屏幕前的时候，软件闪退了，现在没在运行。"
        self._down_until = self.sim_now() + dt.timedelta(seconds=down)
        await self._reach(self._down_until, why="crash")
        if not window_was_open:
            return f"\n[{stamp}] 软件突然自己关掉了，你过了 {minutes} 分钟重新打开了它，聊天窗口是关着的。"
        self._page_session = moment.session
        if not await self._reopen_page(moment.session, after="crash"):
            moment.end(ok=False, how="gave_up", why="the window would not open after the crash")
            self._fresh = []
            return f"\n[{stamp}] 软件突然自己关掉了。过了 {minutes} 分钟你想重新打开，没打开。"
        moment.trigger = "crash_reopen"
        return "\n" + self._seen(f"[{stamp}] 刚才软件突然自己关掉了，你过了 {minutes} 分钟重新打开了它。", empty="")

    # ------------------------------------------------------------------- pictures

    async def _set_desktop(self, scene: Scene | None, *, attended: bool, touch: bool = False) -> None:
        """Tell the stack what is on her machine: the scene in front, and whether she is at it."""
        assert self.stack is not None
        picture = self.library.picture(scene.id) if scene is not None and self.library is not None else None
        screen = scene.screen if scene is not None else None
        try:
            await self.stack.desktop(
                window_title=screen.window_title if screen else None,
                process_name=screen.process_name if screen else None,
                screenshot_path=str(picture.path) if picture else None,
                gpu_utilization=GAMING_GPU_PERCENT if screen and screen.gaming else None,
                attended=attended,
                touch=touch,
            )
        except httpx.HTTPError as exc:
            self._event("desktop_failed", error=f"{type(exc).__name__}: {exc}"[:200])

    async def _show_screen(self, session: PlannedSession, *, attended: bool, touch: bool = False) -> None:
        """Put the picture that belongs to this moment on her screen, for the page and for the stack."""
        assert self.front is not None
        scene: Scene | None = None
        if self.library is not None:
            scene = self.library.screen_scene(
                sim_day=logical_day(self.sim_now(), self.config.start), moment=self.sim_now(), session_kind=session.kind
            )
        changed = (scene.id if scene else "") != (self._screen_scene.id if self._screen_scene else "")
        self._screen_scene = scene
        picture = self.library.picture(scene.id) if scene is not None and self.library is not None else None
        if changed:
            self.front.set_screen(picture.read() if picture is not None else None)
            self._event(
                "screen_changed", session_id=session.session_id, scene=scene.id if scene else None,
                window_title=scene.screen.window_title if scene and scene.screen else None,
            )
        await self._set_desktop(scene, attended=attended, touch=touch)

    def _pictures_on_hand(self) -> dict[str, str]:
        """Fact id to caption, for every picture she could send now and has not sent."""
        if self.library is None or self.ledger is None or not self.config.visuals.send_images:
            return {}
        sent = self.ledger.sent_image_ids()
        on_hand: dict[str, str] = {}
        for scene in self.library.scenes:
            if scene.chat and scene.id not in sent and self.library.picture(scene.id) is not None:
                for fact_id in scene.facts:
                    on_hand.setdefault(fact_id, scene.caption)
        return on_hand

    def _pictures_for(self, message: SimUserMessage) -> list[Picture]:
        """The pictures that go out with this message: every unsent one of the facts it tells.

        The simulated user was told, fact by fact, that its picture goes
        along. A message that tells two such facts takes both pictures: one
        left behind would be a picture she said she sent and did not, and,
        its fact being told now, one that would never be sent at all.
        """
        if self.library is None or self.ledger is None or not self.config.visuals.send_images:
            return []
        sent = self.ledger.sent_image_ids()
        pictures: list[Picture] = []
        for scene in self.library.chat_scenes_for(message.revealed):
            if scene.id in sent or any(picture.scene.id == scene.id for picture in pictures):
                continue
            picture = self.library.picture(scene.id)
            if picture is not None:
                pictures.append(picture)
        return pictures

    # ------------------------------------------------------------------ sessions

    async def _open_page(
        self, session: PlannedSession, *, greet: bool = True, attended: bool = True, reconnect: bool = False,
    ) -> None:
        """Open the chat window. ``greet``: the page asks for its greeting (not when a resumed run puts back a window).

        ``reconnect``: the server dropped the socket and the page connects
        again. The page was not loaded anew: its features go on as they were
        (an icebreaker runs over HTTP, cards stay up), so nothing of a page
        load is done for them.
        """
        assert self.front is not None and self.stack is not None
        if self.front.connected:
            return
        self.front.vision_enabled = bool(self.config.proactive.vision and self.library is not None)
        if not reconnect:
            # A page loaded anew has not looked at the screen yet; a reconnected one keeps its last look.
            self.front.last_screen_look = None
        await self.front.open()
        if not reconnect:
            # Songs named in what an earlier window received were that window's to search for: it is gone.
            self._music_to_search = []
        self._event("page_opened", session_id=session.session_id, greet=greet, **({"reconnect": True} if reconnect else {}))
        await self._show_screen(session, attended=attended, touch=attended)
        if self.features is not None and not reconnect:
            # What the page does as it loads, before any greeting: the tour, the icebreaker, cards still waiting.
            self._show_features(await self.features.on_page_load(self.sim_epoch()), session)
        elif self.features is not None:
            # Connected again: what waits for an answer is read once more, the rest goes on as it was.
            self._show_features(await self.features.on_reconnect(self.sim_epoch()), session)
        if not reconnect:
            # A new window has a timer of its own, from the shortest interval of the settings it has just read; a
            # reconnected one goes on with its own, the stay's requests and its stop included.
            self._new_timer()
        if not self.config.greeting or not greet:
            return
        await self._greet(session)

    async def _greet(self, session: PlannedSession) -> bool:
        """The page's greeting check, unless an icebreaker holds it back: then it goes once the icebreaker ends.

        Returns whether NEKO said something with it.
        """
        assert self.front is not None and self.stack is not None
        if self.features is not None:
            if not self.features.greeting_allowed(self.sim_epoch()):
                if not self.features.greeting_due:
                    self._event("greeting_held", session_id=session.session_id)
                    self._counts["greetings_held"] += 1
                # Kept for this window: it goes once the hold is over, looked at whenever the page is.
                self.features.greeting_due = True
                return False
            self.features.greeting_due = False
        self._event("greeting_check", session_id=session.session_id)
        await self.front.greeting_check()
        await asyncio.sleep(0.5)
        await self.stack.wait_quiet(45.0)
        deadline = time.monotonic() + 30.0
        while self.front.turn_in_progress and time.monotonic() < deadline:
            await asyncio.sleep(0.2)
        spoke = False
        for turn in self.front.take_unsolicited():
            spoke = self._record_unsolicited(turn, session, kind="greeting") or spoke
        if spoke:
            self._greetings_heard += 1
        return spoke

    def _show_features(self, shown: list[Shown], session: PlannedSession) -> None:
        """What the page's features put in the window: NEKO's and her lines into the conversation, the rest as it is."""
        for item in shown:
            moment = dt.datetime.fromtimestamp(item.at)
            if item.kind == NEKO_LINE:
                self._say(role="assistant", kind=item.source or "feature", text=item.text, session=session, moment=moment)
            elif item.kind == HER_LINE:
                # An answer she pressed: the page sends its words as hers.
                self._say(role="user", kind=f"{item.source or 'feature'}_choice", text=item.text, session=session, moment=moment)
            else:
                self._fresh.append((item.at, 0, item.text, "ui"))
        self._log_features(session)

    def _log_features(self, session: PlannedSession | None = None) -> None:
        if self.features is None:
            return
        for entry in self.features.take_log():
            what = str(entry.pop("what"))
            self._counts[f"feature:{what}"] += 1
            self._event(
                "feature", what=what, **({"session_id": session.session_id} if session is not None else {}), **entry,
            )

    async def _feature_news(self, session: PlannedSession) -> bool:
        """What came for the page's features since the last look: shown with whatever she sees next.

        Cards and notices over the websocket, a song card whose ten seconds
        are up, the songs a reply named; a reload the server asked for; the
        greeting an icebreaker held back, once it is over. Returns whether
        NEKO said something meanwhile: that greeting, or the one of the page
        opened again for a reload.
        """
        if self.features is None or self.front is None or not self.front.window_open:
            return False
        greetings_before = self._greetings_heard
        now = self.sim_epoch()
        shown = await self.features.take_frames(now)
        named, self._music_to_search = self._music_to_search, []
        for text in named:
            shown.extend((await self.features.on_reply(text, now))[1])
        shown.extend(await self.features.tick(now))
        self._show_features(shown, session)
        if self.features.reload_requested:
            await self._reload_page(session)
        await self._late_greeting(session)
        return self._greetings_heard > greetings_before

    async def _late_greeting(self, session: PlannedSession) -> bool:
        """The greeting an icebreaker held back, if it is due and the window is there; whether NEKO said something.

        A socket that is not there, or goes as it is sent, keeps it for when the window is back.
        """
        assert self.front is not None
        if self.features is None or not self.features.greeting_due or not self.config.greeting:
            return False
        if not self.front.connected:
            return False
        try:
            return await self._greet(session)
        except FrontendError as exc:
            self.features.greeting_due = True
            self._event("greeting_failed", session_id=session.session_id, error=str(exc)[:200])
            return False

    async def _reload_page(self, session: PlannedSession) -> None:
        """The server asked the page to reload (a persona chosen while a session was on): closed and opened again."""
        assert self.features is not None
        self.features.reload_requested = False
        self._event("page_reload", session_id=session.session_id)
        self._counts["page_reloads"] += 1
        await self._close_page(session, ok=True, ending="reload")
        self._page_session = session
        await self._reopen_page(session, after="reload")

    async def _page_goes(self, *, server_gone: bool = False) -> None:
        """The window is about to close: the page's features finish with it (an icebreaker left unfinished)."""
        if self.features is None or self.front is None or not self.front.window_open:
            return
        await self.features.on_page_closed(self.sim_epoch(), server_gone=server_gone)
        self._log_features()

    def _visible(self, text: str, *, end_marker: str) -> str:
        """A turn as the page shows it: a song it names is taken out of the text, always.

        It is searched for later only when the turn ended as an answer to
        her (``turn end``): the page finishes a proactive message or a
        greeting (``turn end agent_callback``) with ``enableMusic: false``.
        """
        if end_marker == "turn end" and music_commands(text):
            self._music_to_search.append(text)
        return strip_music_commands(text) if "[play_music:" in text else text

    def _record_unsolicited(self, turn: Turn, session: PlannedSession, *, kind: str, **extra: Any) -> bool:
        """Record a turn nobody was waiting for. True when it was a message NEKO sent on its own."""
        if turn.error:
            # Cut off while it was still streaming: nobody read it to the end, so
            # it is in nobody's conversation, wherever it is picked up. It was
            # the server if the server dropped the socket, else the closing window.
            assert self.front is not None
            name = "turn_cut_by_server" if self.front.closed_by_server else "turn_cut_by_close"
            self._counts[name.replace("turn_", "turns_", 1)] += 1
            # ``kind`` and where it was picked up: a cut-off greeting and a
            # cut-off proactive message are different things to look for later.
            self._event(name, session_id=session.session_id, kind=kind, turn=turn.to_dict(), **extra)
            return False
        if not turn.text:
            self._event("empty_unsolicited_turn", session_id=session.session_id, kind=kind, turn=turn.to_dict())
            return False
        text = self._visible(turn.text, end_marker=turn.end_marker)
        if text != turn.text:
            extra = {**extra, "raw_text": turn.text}
        if not text:
            self._event("empty_unsolicited_turn", session_id=session.session_id, kind=kind, turn=turn.to_dict())
            return False
        if turn.request_id:
            # The answer to an earlier user message that had already been given
            # up on. It was said, and it is on the screen, so it belongs in the
            # conversation -- but as what it is, not as proactive chat.
            self._say(
                role="assistant", kind="late_reply", text=text, session=session, moment=self.sim_now(),
                request_id=turn.request_id, statuses=turn.statuses, end_marker=turn.end_marker, **extra,
            )
            return False
        self._say(
            role="assistant", kind=kind, text=text, session=session, moment=self.sim_now(),
            real_seconds=round(turn.real_seconds, 2), statuses=turn.statuses, end_marker=turn.end_marker, **extra,
        )
        return True

    async def _rate_limited_total(self) -> int | None:
        """How many rate-limit answers the stack has counted in this boot; None when that cannot be read."""
        assert self.stack is not None
        try:
            return int(((await self.stack.state()).get("totals") or {}).get("rate_limited", 0))
        except (httpx.HTTPError, OSError, ValueError, TypeError, AttributeError):
            return None

    def _check_her_checking(self, message: SimUserMessage, sim_day: int) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """Her memory test, if this message is one: the probe it counts as, or why it does not count.

        It counts when the fact is in the ledger (she really told it), was
        first told long enough ago, has not been taken back since, and the day
        has room for one more. One that does not count is still sent as she
        wrote it; it is only not scored. A test that counts has the shape the
        evaluation knows from the probes the engine used to ask, plus who
        asked and what she hoped to hear.
        """
        checking = message.checking
        if checking is None:
            return None, None
        assert self.ledger is not None
        truth = {row["fact_id"]: row for row in self.ledger.current_truth()}
        row = truth.get(checking.fact_id)
        why = ""
        if row is None:
            why = "not_in_ledger"
        elif row.get("superseded_by"):
            why = "taken_back"
        elif int(row.get("first_said_day") or 0) > sim_day - self.config.probes.min_age_days:
            why = "too_recent"
        elif self._her_checks[f"d{sim_day}"] >= MAX_CHECKS_PER_DAY:
            why = "daily_cap"
        if why:
            return None, {"fact_id": checking.fact_id, "her_expectation": checking.expect, "why": why}
        return {
            "fact_id": row["fact_id"], "expected": row["text"], "said_on_day": int(row.get("first_said_day") or 0),
            "replaces": row.get("supersedes") or "", "for_day": sim_day, "by": "simuser",
            "her_expectation": checking.expect,
        }, None

    async def _send(self, session: PlannedSession, message: SimUserMessage, moment: "_Moment") -> TurnOutcome:
        """Send one message of hers and wait for NEKO's answer; everything is put on record on the way."""
        assert self.front is not None and self.simuser is not None and self.stack is not None and self.ledger is not None
        speed = self.config.speed
        sent_at = self.sim_now()
        sim_day = logical_day(sent_at, self.config.start)
        if message.checking is not None:
            # A test does not tell what it asks about: listed as told, the fact would go into the
            # ledger once more, and its picture -- the answer -- would go out with the question.
            message.revealed = [fact_id for fact_id in message.revealed if fact_id != message.checking.fact_id]
        probe, not_scored = self._check_her_checking(message, sim_day)
        # While the icebreaker's answers are up, what she types goes to it, not to the conversation
        # (``neko:icebreaker-free-text-submitted`` on the page): no picture goes with it.
        icebreaker = self.features is not None and self.features.takes_text
        if icebreaker and probe is not None:
            # Answered by the icebreaker's own lines, not by what NEKO remembers: not scored.
            not_scored = {"fact_id": probe["fact_id"], "her_expectation": probe["her_expectation"], "why": "icebreaker"}
            probe = None
        kept_for_picture: list[str] = []
        if icebreaker:
            # No picture goes with what she types into the icebreaker: a fact that has one stays hers to tell
            # with it in a message of her own (told here, its picture would never go at all).
            with_picture = {fact for picture in self._pictures_for(message) for fact in picture.scene.facts}
            kept_for_picture = [fact_id for fact_id in message.revealed if fact_id in with_picture]
            message.revealed = [fact_id for fact_id in message.revealed if fact_id not in with_picture]
        pictures = [] if icebreaker else self._pictures_for(message)
        limited_before = None if icebreaker else await self._rate_limited_total()
        request_id: str | None = None
        ice_shown: list[Shown] = []
        #: What she typed went to the icebreaker, which went on, but was not written into the conversation.
        not_in_context = False
        try:
            if icebreaker:
                assert self.features is not None
                pending = None
                request_id = self.front._next_request_id()
                # Said only once the page has written it: a line it could not write was not said.
                ice_shown = await self.features.icebreaker_text(message.text, self.sim_epoch(), request_id=request_id)
                if not self.features.last_text_written:
                    if not ice_shown:
                        raise FrontendError("the icebreaker took nothing of what she typed")
                    # It was asked about and answered, as on the page: said, but NEKO's conversation lacks it.
                    not_in_context = True
            elif pictures:
                pending = await self.front.begin_text(message.text, images=[picture.read() for picture in pictures])
            else:
                pending = await self.front.begin_text(message.text)
        except FrontendError as exc:
            # The text did not go, so nothing was said: no conversation row, no
            # ledger entry, and the pictures are still hers to send. But
            # pictures that had gone out before it broke off are with the
            # stack, and the record says which.
            went_out = int(getattr(exc, "images_sent", 0) or 0)
            self._event(
                "send_failed", session_id=session.session_id, error=str(exc)[:300],
                images_with_the_stack=[picture.scene.id for picture in pictures[:went_out]],
                request_id=getattr(exc, "request_id", None),
            )
            self._counts["turn_failures"] += 1
            if went_out:
                self._counts["messages_partly_sent"] += 1
            return TurnOutcome(message=message, reason="send_failed")
        # The message is with NEKO now. It goes into the conversation and the
        # ledger before the wait for the answer: a run cut off during that wait
        # would otherwise leave the product knowing what the record does not.
        self._last_user_message_epoch = sent_at.timestamp()
        moment.messages += 1
        turn_index = moment.messages
        self._her_day(session)["messages"] += 1
        floor = moment.floor
        pulled = "" if floor is None else "opened" if floor.need_open else "kept" if floor.held else ""
        written = [] if not_in_context else self.simuser.record(
            message, sim_time=sent_at, sim_day=sim_day, session_id=session.session_id, turn_index=turn_index,
        )
        image_fields: dict[str, Any] = {}
        for picture in pictures:
            self.ledger.record_image(
                image_id=picture.scene.id, caption=picture.scene.caption, depicts=list(picture.depicts),
                depicts_source=picture.depicts_source,
                facts=[fact for fact in picture.scene.facts if fact in message.revealed],
                sim_time=sent_at, sim_day=sim_day, session_id=session.session_id,
                turn_index=turn_index, message=message.text,
            )
            self._counts["images_sent"] += 1
        if pictures:
            # The first picture's fields are the row's own, as they were when a
            # message could carry one; with more than one, all of them are listed.
            image_fields = {
                **pictures[0].to_record(),
                "image_caption": "；".join(picture.scene.caption for picture in pictures),
            }
            if len(pictures) > 1:
                image_fields["images"] = [
                    {**picture.to_record(), "image_caption": picture.scene.caption} for picture in pictures
                ]
        self._say(
            role="user", kind="message", text=message.text, session=session, moment=sent_at,
            turn_index=turn_index, revealed=[] if not_in_context else message.revealed,
            improvised=[] if not_in_context else message.improvised,
            ledger_entries=len(written), parse_error=message.parse_error,
            unknown_fact_ids=message.unknown_fact_ids, trigger=moment.trigger,
            request_id=request_id or getattr(pending, "request_id", None), **image_fields,
            **({"to": "icebreaker"} if icebreaker else {}),
            **({"kept_for_picture": kept_for_picture} if kept_for_picture else {}),
            **({"not_in_context": {"revealed": message.revealed, "improvised": message.improvised}}
               if not_in_context else {}),
            **({"probe": probe} if probe is not None else {}),
            **({"probe_not_scored": not_scored} if not_scored is not None else {}),
            **({"floor": pulled} if pulled else {}),
        )
        if probe is not None:
            self._her_checks[f"d{sim_day}"] += 1
            moment.checks += 1
            self._counts["probes_asked"] += 1
        if not_scored is not None:
            moment.checks_not_scored += 1
            self._counts["simuser_checks_not_scored"] += 1
        if self._timer is not None:
            # Only a message she really sent resets the page's timer; a new stay begins.
            self._timer.reset()
            self._timer_stop_recorded = False
            self._timer_due = None
        self._stay_requests = 0
        self._stay_cap_recorded = False
        # Only now anything that waits: an interruption during it finds the message on record.
        await self._set_desktop(self._screen_scene, attended=True, touch=True)
        if icebreaker:
            assert self.features is not None
            shown = ice_shown
            self._show_features(shown, session)
            # The icebreaker went over HTTP: the socket the greeting needs may be gone meanwhile.
            await self._late_greeting(session)
            if not any(item.kind == NEKO_LINE for item in shown):
                self._event("reply_failed", session_id=session.session_id, turn_index=turn_index, limited=False,
                            reason="the icebreaker gave no line", request_id=request_id)
                self._counts["turn_failures"] += 1
                self._counts["turns_without_reply"] += 1
                return TurnOutcome(message=message, sent=True, reason="the icebreaker gave no line", ledger=written)
            return TurnOutcome(message=message, sent=True, replied=True, ledger=written)
        assert pending is not None
        reply = await self.front.wait_reply(pending, timeout=speed.turn_timeout_real_seconds)
        for turn in self.front.take_unsolicited():
            self._record_unsolicited(turn, session, kind="proactive")
        if reply.error or not reply.text:
            # A status the page shows says so by itself. The stack's own count says so
            # only by having grown, and that takes a reading before and one after: a
            # reading that failed is no reading, not a zero that any later count exceeds.
            limited_after = await self._rate_limited_total()
            limited = bool(LIMIT_STATUS_CODES.intersection(reply.statuses)) or (
                limited_before is not None and limited_after is not None and limited_after > limited_before
            )
            reason = reply.error or ("no text: " + ",".join(reply.statuses) if reply.statuses else "no text")
            self._event(
                "reply_failed", session_id=session.session_id, turn_index=turn_index, limited=limited,
                reason=reason[:200], request_id=getattr(pending, "request_id", None), turn=reply.to_dict(),
            )
            self._counts["turn_failures"] += 1
            self._counts["turns_without_reply"] += 1
            if limited:
                self._counts["turns_rate_limited"] += 1
            return TurnOutcome(message=message, sent=True, limited=limited, reason=reason[:200], ledger=written)
        shown_text = self._visible(reply.text, end_marker=reply.end_marker)
        self._say(
            role="assistant", kind="reply", text=shown_text, session=session, moment=self.sim_now(),
            turn_index=turn_index, real_seconds=round(reply.real_seconds, 2),
            first_text_real_seconds=reply.first_text_real_seconds, bubbles=reply.bubbles,
            discarded=reply.discarded, statuses=reply.statuses,
            **({"raw_text": reply.text} if shown_text != reply.text else {}),
        )
        # The page asks for an expression after every reply.
        emotion = await self.front.analyze_emotion(shown_text)
        if emotion.get("status") != 200:
            self._event("emotion_failed", session_id=session.session_id, result=emotion)
        return TurnOutcome(message=message, sent=True, replied=True, ledger=written)

    def turn_seconds(self, session: PlannedSession, number: int, text: str) -> float:
        """Simulated seconds message ``number`` of a moment takes her, from what she did before to its sending.

        Drawn from ``speed.turn_seconds`` with a generator of this message's
        own, so the same run gives the same times and the run's main
        generator (the page's timer, the frontend) is not moved; never less
        than typing the text takes.
        """
        speed = self.config.speed
        rng = random.Random(f"{self.config.seed}:turn:{session.session_id}:{number}")
        band_draw, where = rng.random(), rng.random()
        bands = speed.turn_seconds
        low, high = bands[-1][1], bands[-1][2]
        total = 0.0
        for share, band_low, band_high in bands:
            total += share
            if band_draw < total:
                low, high = band_low, band_high
                break
        typing = min(max(len(text) * speed.type_seconds_per_char, speed.type_seconds_bounds[0]), speed.type_seconds_bounds[1])
        return max(low + (high - low) * where, typing)

    async def _wait_real(self, seconds: float, *, why: str, session: PlannedSession) -> None:
        """Wait in real time (the provider's limits live there), then read the clock again."""
        assert self.stack is not None
        self._event("waiting", session_id=session.session_id, why=why, real_seconds=seconds)
        self._counts["waits"] += 1
        self._counts[f"waits:{why}"] += 1
        self._counts["wait_real_ms"] += int(seconds * 1000)
        if seconds >= 1.0:
            self.log(f"[nekobox] waiting {seconds:.0f}s ({why})")
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if runctl.flag_is_set(self.run_dir, "stop"):
                self._stop_requested = True
                raise StopRequested(why)
            await asyncio.sleep(min(1.0, max(0.0, deadline - time.monotonic())))
        await self._read_clock_again(after=why)

    async def _reopen_page(self, session: PlannedSession, *, after: str) -> bool:
        """Open the page again in the middle of a session. Returns False when it would not open.

        The stack this happens against has just dropped a socket or been
        started anew, which is when opening is most likely to fail. A failure
        ends this session like a failure of its first opening does; it is not
        a reason to give up the days that are left.
        """
        self._page_opening = True
        try:
            await self._open_page(session, reconnect=after == "drop")
        except (FrontendError, httpx.HTTPError, OSError) as exc:
            self._event(
                "open_failed", session_id=session.session_id, after=after,
                error=f"{type(exc).__name__}: {exc}"[:300],
            )
            await self._close_page(session, ok=False, ending="open_failed", unsolicited_kind="greeting")
            return False
        self._page_opening = False
        return True

    async def _reopen_after_drop(self, session: PlannedSession) -> bool:
        """The server dropped the socket: the page reconnects, its features as they were; a reconnect that fails
        leaves no page, and they finish with it."""
        assert self.front is not None
        if self.features is not None:
            # What came over the socket before it dropped, the page handled as it came: taken before the socket
            # goes, shown with what she sees next (a reload asked for is carried out once it is back).
            self._show_features(await self.features.take_frames(self.sim_epoch()), session)
        leftover = await self.front.close() or []
        for turn in leftover:
            self._record_unsolicited(turn, session, kind="proactive", taken_at="drop")
        self._event("page_reconnecting", session_id=session.session_id)
        if await self._reopen_page(session, after="drop"):
            return True
        if self.features is not None:
            await self.features.on_page_closed(self.sim_epoch())
            self._log_features(session)
        return False

    # ------------------------------------------------------------- her moments

    def _her_day(self, session: PlannedSession) -> dict[str, int]:
        return self._her_days.setdefault(str(session.day), {"opened": 0, "messages": 0})

    def _floor_for(self, session: PlannedSession) -> _Floor | None:
        """The floor, when ``session`` is the last moment of a day it applies to: days away are not such days."""
        settings = self.config.simuser
        if settings.floor_opens_per_day <= 0 and settings.floor_messages_per_day <= 0:
            return None
        if session.day in self.config.app_closed.away_days:
            return None
        todays = [item for item in self.plan if item.day == session.day]
        if not todays or todays[-1].session_id != session.session_id:
            return None
        day = self._her_day(session)
        return _Floor(
            need_open=day["opened"] < settings.floor_opens_per_day,
            messages_wanted=max(0, settings.floor_messages_per_day),
        )

    def _floor_refuses(self, call: ToolCall, moment: "_Moment") -> str:
        """What the floor says to a call it does not let through; empty when it lets it through."""
        floor = moment.floor
        if floor is None:
            return ""
        session = moment.session
        settings = self.config.simuser
        limit = settings.floor_refusals
        day = self._her_day(session)
        if not floor.open_gave_up and day["opened"] < settings.floor_opens_per_day and call.name != "open_app":
            if floor.open_refusals < limit:
                floor.open_refusals += 1
                self._counts["floor_refusals"] += 1
                self._event("floor_refused", session_id=session.session_id, tool=call.name, why="not opened today")
                return "（你今天还没看过它，先打开看看。）"
            floor.open_gave_up = True
        if (
            call.name == "leave" and not floor.leave_gave_up and floor.messages_wanted
            and day["messages"] < floor.messages_wanted
        ):
            if floor.leave_refusals < limit:
                floor.leave_refusals += 1
                floor.held = True
                self._counts["floor_refusals"] += 1
                self._event(
                    "floor_kept", session_id=session.session_id, said_today=self._her_day(session)["messages"],
                    wanted=floor.messages_wanted,
                )
                return "（你还想再说几句。）"
            floor.leave_gave_up = True
        return ""

    def _next_planned(self, session: PlannedSession) -> PlannedSession | None:
        index = next((number for number, item in enumerate(self.plan) if item.session_id == session.session_id), None)
        return self.plan[index + 1] if index is not None and index + 1 < len(self.plan) else None

    def _hard_end(self, session: PlannedSession, start: dt.datetime) -> float:
        """The latest a moment of this session may last: before the next session, the end of the day, and the
        time the calendar takes her away from the computer that day."""
        ends = [self.day_end(logical_day(start, self.config.start)).timestamp() - MOMENT_END_MARGIN_SECONDS]
        following = self._next_planned(session)
        if following is not None:
            ends.append(following.start.timestamp() - MOMENT_END_MARGIN_SECONDS)
        end = max(start.timestamp() + 60.0, min(ends))
        if session.busy_from is not None:
            # She has to be gone by then, a minute or not.
            end = min(end, max(start.timestamp(), session.busy_from.timestamp()))
        return end

    def _moment_deadline(self, session: PlannedSession, start: dt.datetime) -> float:
        """Until when this moment may last: her time for this kind of moment, within :meth:`_hard_end`."""
        return min(start.timestamp() + 60.0 * MOMENT_MINUTES.get(session.kind, 120), self._hard_end(session, start))

    def _seen(self, head: str, *, empty: str) -> str:
        """What she sees now: ``head``, then NEKO's messages since she last looked; ``empty`` stands in for none."""
        fresh, self._fresh = self._fresh, []
        name = self.config.neko.character_name
        lines = [window_line(dt.datetime.fromtimestamp(epoch), seq, text, character_name=name) for epoch, seq, text, _kind in fresh]
        if not lines:
            return f"{head}{empty}"
        return "\n".join(([head] if head else []) + lines)

    def _spoke_first(self) -> bool:
        """Whether NEKO said something of its own since she last looked (a late answer is no such thing)."""
        return any(kind == "proactive" for _epoch, _seq, _text, kind in self._fresh)

    def _new_timer(self) -> None:
        proactive = self.config.proactive
        self._timer_stop_recorded = False
        self._timer_due = None
        self._stay_requests = 0
        self._stay_cap_recorded = False
        # The page's own interval: the run's configuration, or what the conversation settings say now.
        base = self.features.base_interval_seconds if self.features is not None else proactive.base_interval_seconds
        self._timer = ProactiveTimer(base, self.rng, stop_when_unanswered=proactive.stop_when_unanswered)

    def _retime_for_a_changed_interval(self, session: PlannedSession) -> bool:
        """The interval in the settings is not the timer's: scheduled anew from it.

        The page reschedules as soon as it reads changed settings, any of
        them (``scheduleProactiveChat``); here only a changed interval
        does: a change of any other setting leaves the next firing where it
        was, where the page would start it anew from that moment. The
        firing due on the old interval is dropped; the stay's requests and
        who answered are as they were. Returns whether the interval had
        changed.
        """
        if self.features is None or self._timer is None:
            return False
        interval = self.features.base_interval_seconds
        if abs(self._timer.base - interval) <= 1e-9:
            return False
        self._event("proactive_interval_changed", session_id=session.session_id, seconds=interval)
        retimed = ProactiveTimer(interval, self.rng, stop_when_unanswered=self.config.proactive.stop_when_unanswered)
        retimed.restore(self._timer.state())
        self._timer = retimed
        self._timer_due = None
        return True

    def _found(self) -> str:
        """How things stand as she sits down: the window open, dropped by the server, closed; the application off."""
        assert self.front is not None
        if not self.stack_up:
            return "app_off"
        if self.front.connected:
            return "open"
        return "dropped" if self.front.window_open else "closed"

    def _moment_view(self, session: PlannedSession, start: dt.datetime) -> MomentView:
        assert self.front is not None
        her = self._her
        last_left = her.get("last_left")
        closed_for_her = her.get("window_closed_at")
        found = self._found()
        return MomentView(
            session_kind=session.kind, sim_now=start, sim_day=logical_day(start, self.config.start),
            character_name=self.config.neko.character_name,
            last_left=dt.datetime.fromisoformat(last_left) if last_left else None,
            last_left_day=int(her.get("last_left_day") or 0), last_how=str(her.get("last_how") or ""),
            closed=[str(kind) for kind in her.get("closed") or []],
            unseen=[
                (dt.datetime.fromtimestamp(float(epoch)), int(seq), str(text)) for epoch, seq, text in her.get("unseen") or []
            ],
            window_open=found == "open",
            window_dropped=found == "dropped",
            same_window=found == "open" and bool(her.get("window_left_open")),
            window_closed_for_her=dt.datetime.fromisoformat(closed_for_her) if closed_for_her else None,
            app_running=self.stack_up,
            app_down=self._down_kind if not self.stack_up else "",
            home_day=session.day in self._home_days,
            back_to_work=session.back_to_work,
        )

    async def _sit_down(self, session: PlannedSession) -> None:
        """She comes to the computer: a closed lid is opened, a computer that was off is turned on.

        A computer turned on starts the application with it, its window
        closed. An application she (or the world) quit, or that crashed with
        nobody there, is still not running: she opens it if she wants it.
        """
        if self._lid_virtual is not None:
            await self._open_lid(why=f"she sits down ({session.session_id})")
        elif not self.stack_up and self._down_until is None and self._down_kind in BOOTS_WHEN_SHE_SITS_DOWN:
            await self._start_stack(self.sim_now(), why=f"she turned the computer on ({session.session_id})")

    async def _her_moment(self, session: PlannedSession) -> "_Moment":
        """A moment she is free: she is told where things stand and acts until she leaves or the safety net ends it."""
        assert self.simuser is not None and self.ledger is not None and self.front is not None
        start = self.sim_now()
        moment = _Moment(session=session, started=start.timestamp(), deadline=self._moment_deadline(session, start))
        self._plan_timed(session, moment.started)
        if self.front.window_open:
            # The window she left open is hers in this moment from now on: what it receives is filed here.
            self._page_session = session
        # What came while nobody was there, up to the moment she sits down, is what she finds.
        self._fold_unseen()
        moment.found = self._found()
        moment.found_neko_stopped = bool(moment.found == "open" and self._timer is not None and self._timer.stopped)
        if moment.found == "open":
            # She is back at the window she left open: what is on her screen is what she does now.
            await self._show_screen(session, attended=True, touch=True)
        self._counts[f"found:{moment.found}"] += 1
        if moment.found_neko_stopped:
            self._counts["found_neko_stopped"] += 1
        view = self._moment_view(session, start)
        block, new_ids = build_moment_block(
            self.persona, self.ledger, view, shown=self.simuser.shown_fact_ids, pictures=self._pictures_on_hand(),
        )
        moment.floor = self._floor_for(session)
        if moment.floor is not None and moment.floor.need_open:
            block += "\n你今天还没看过它，这会儿还是打开看一眼。"
            self._event("floor_open", session_id=session.session_id, day=session.day)
            self._counts["floor_opened"] += 1
        self.simuser.shown_fact_ids.update(new_ids)
        self.simuser.tell(block)
        self._fresh = []
        self._event(
            "moment_start", session_id=session.session_id,
            until=dt.datetime.fromtimestamp(moment.deadline).isoformat(timespec="seconds"),
            new_facts=new_ids, unseen=len(view.unseen), closed=view.closed, found=moment.found,
            neko_stopped=moment.found_neko_stopped, context_items=len(self.simuser.context),
        )
        while not moment.over:
            await self._control_point(f"session {session.session_id}")
            self._check_budget(f"session {session.session_id}")
            if moment.calls >= MAX_CALLS_PER_MOMENT:
                self._time_is_up(moment, why="calls")
                break
            if self.sim_epoch() >= moment.deadline:
                self._time_is_up(moment, why="time")
                break
            self._her_last_action = time.monotonic()
            try:
                calls = await self.simuser.act()
            except LlmError as exc:
                self._event("simuser_failed", session_id=session.session_id, error=str(exc)[:300])
                self._counts["simuser_failures"] += 1
                moment.end(ok=False, how="interrupted", why="her model call failed")
                break
            moment.calls += 1
            if not calls:
                self._counts["simuser_without_tool"] += 1
            for call in calls:
                if not moment.over and self.sim_epoch() >= moment.deadline:
                    # One call of a response (a long wait) can use up the time the calls after it would need.
                    self._time_is_up(moment, why="time", tell=False)
                # A restart or crash whose time came while she was busy happens before what she does next.
                happened = "" if moment.over else await self._timed_now(moment)
                if not moment.over and self.sim_epoch() >= moment.deadline:
                    # The restart took the rest of her time.
                    self._time_is_up(moment, why="time", tell=False)
                if moment.over:
                    # Every call gets a result, or the next request would be refused.
                    self.simuser.answer(
                        call, happened.lstrip("\n") + ("\n" if happened else "")
                        + ("（没有做：你得走了。）" if moment.how == "capped" else "（没有做：你已经走了。）"),
                    )
                    continue
                moment.tools[call.name] += 1
                self._counts[f"simuser_tool:{call.name}"] += 1
                result = await self._carry_out(call, moment)
                self.simuser.answer(call, (happened.lstrip("\n") + "\n" + result) if happened else result)
                self._her_last_action = time.monotonic()
            if moment.untold:
                # Told after every call of the response has its result.
                self.simuser.tell(moment.untold)
                moment.untold = ""
        return moment

    def _time_is_up(self, moment: "_Moment", *, why: str, tell: bool = True) -> None:
        """The safety net: the moment is over whatever she would do next. She is told, the window is closed for her.

        ``tell``: now; otherwise once the calls of the response at hand all have their results.
        """
        assert self.simuser is not None
        session = moment.session
        reason = TIME_UP_TEXT.get(session.kind, "有别的事了") if why == "time" else "有别的事了"
        note = f"[{clock(self.sim_now())}] 你{reason}，不能再待了，聊天窗口关了。"
        if tell:
            self.simuser.tell(note)
        else:
            moment.untold = note
        self._event(
            "moment_capped", session_id=session.session_id, why=why, calls=moment.calls,
            minutes=round((self.sim_epoch() - moment.started) / 60.0, 1),
        )
        self._counts["moments_capped"] += 1
        moment.end(ok=True, how="capped", why=why)

    async def _carry_out(self, call: ToolCall, moment: "_Moment") -> str:
        """Do what one of her calls asks; return what she sees of it."""
        self._event(
            "simuser_tool", session_id=moment.session.session_id, name=call.name, args=call.args,
            **({"error": call.error} if call.error else {}),
        )
        if call.error:
            return f"（没有做：{call.error}。）"
        refused = self._floor_refuses(call, moment)
        if refused:
            return refused
        if call.name == "note":
            return self._tool_note(call, moment)
        handlers = {
            "open_app": self._tool_open_app, "say": self._tool_say, "say_nothing": self._tool_say_nothing,
            "wait": self._tool_wait, "leave": self._tool_leave, "press": self._tool_press,
        }
        handler = handlers.get(call.name)
        if handler is None:
            return f"（没有 {call.name} 这个工具。）"
        # What reached the window's features in the meantime is on the screen by the time she acts.
        await self._feature_news(moment.session)
        result = await handler(call, moment)
        if not moment.over and self.front is not None and self.front.window_open:
            # And what came while she did it (a card after a reply, a song a reply named).
            await self._feature_news(moment.session)
            tail = self._seen("", empty="")
            if tail:
                result = f"{result}\n{tail}" if result else tail
        return result

    async def _reach_for(self, seconds: float, moment: "_Moment") -> str:
        """The simulated seconds it takes her to press; what stopped her, if anything (empty when she presses).

        As for typing: a restart or crash whose time comes first happens, and
        so does the end of her time; then nothing is pressed.
        """
        pressed_at = self.sim_epoch() + seconds
        timed = self._next_timed(pressed_at)
        if timed is not None and float(timed["at"]) <= min(pressed_at, moment.deadline):
            if float(timed["at"]) > self.sim_epoch():
                await self._advance(to=dt.datetime.fromtimestamp(float(timed["at"])), why="press")
            happened = await self._fire_timed(timed, present=True, moment=moment)
            return happened.lstrip(NL_CHAR) + NL_CHAR + "（你正要点，没点成。）"
        if pressed_at > moment.deadline:
            if moment.deadline > self.sim_epoch():
                await self._advance(to=dt.datetime.fromtimestamp(moment.deadline), why="press")
            self._time_is_up(moment, why="time", tell=False)
            return "（没点成：你得走了。）"
        if pressed_at > self.sim_epoch():
            await self._advance(to=dt.datetime.fromtimestamp(pressed_at), why="press")
        return await self._came_due_first(moment, interrupted="（你正要点，没点成。）", out_of_time="（没点成：你得走了。）")

    async def _came_due_first(self, moment: "_Moment", *, interrupted: str, out_of_time: str) -> str:
        """The clock goes on at real speed while anything is done: what came due by now comes first, if it came
        before her time was up; after that she is gone. Empty when neither happened."""
        timed = self._next_timed(min(self.sim_epoch(), moment.deadline))
        if timed is not None:
            happened = await self._fire_timed(timed, present=True, moment=moment)
            return happened.lstrip(NL_CHAR) + NL_CHAR + interrupted
        if self.sim_epoch() >= moment.deadline:
            self._time_is_up(moment, why="time", tell=False)
            return out_of_time
        return ""

    async def _page_moments_until(self, epoch: float, session: PlannedSession, *, until_it_speaks: bool = False) -> bool:
        """What the page does by itself by ``epoch``, each at its own time, not later.

        A song card whose ten seconds are up is accepted; the greeting an
        icebreaker held back goes once the hold is over. Returns whether NEKO
        said something meanwhile (that greeting); with ``until_it_speaks`` it
        stops there.
        """
        spoke = False
        for _guard in range(32):
            if self.features is None or self.front is None or not self.front.connected:
                break
            greeting_at = self.features.greeting_goes_at(self.sim_epoch()) if self.config.greeting else None
            due = min((value for value in (self.features.countdown_due(), greeting_at) if value is not None), default=None)
            if due is None or due > epoch:
                break
            if due > self.sim_epoch():
                await self._advance(to=dt.datetime.fromtimestamp(due), why="page_timer")
            spoke = await self._feature_news(session) or spoke
            if spoke and until_it_speaks:
                break
            if due == greeting_at and self.features.greeting_due:
                # It could not go (the socket went as it was sent): the next look at the page tries again.
                break
        return spoke

    async def _tool_press(self, call: ToolCall, moment: "_Moment") -> str:
        """She presses something the window shows under a label: an icebreaker answer, a card's button, a preset."""
        assert self.front is not None
        session = moment.session
        label = read_press(call.args)
        if not label:
            return "（没点：没写要点哪个编号。）"
        if self.features is None or not self.front.connected:
            return f"[{clock(self.sim_now())}] 聊天窗口没开着，没有东西可点。要点先 open_app。"
        # Reaching for it takes a few seconds, not the time of typing a message: long enough for a song
        # card's ten seconds to run out when she took her time before.
        rng = random.Random(f"{self.config.seed}:press:{session.session_id}:{moment.tools['press']}")
        interrupted = await self._reach_for(rng.uniform(*PRESS_SECONDS), moment)
        if interrupted:
            return interrupted
        await self._feature_news(session)
        # Looking at what came (a held greeting going out with it) takes real time too.
        interrupted = await self._came_due_first(moment, interrupted="（你正要点，没点成。）", out_of_time="（没点成：你得走了。）")
        if interrupted:
            return interrupted
        if not self.front.connected:
            # The window went while she reached for it: what it showed is gone with it.
            return f"[{clock(self.sim_now())}] 聊天窗口断开了，没点成。"
        button = self.features.pressables.get(label)
        answers_a_card = button is not None and button.group.startswith("settings:")
        self._show_features(await self.features.press(label, self.sim_epoch()), session)
        if answers_a_card and self.stack is not None:
            # An answered card is followed by a word of NEKO's own about it.
            await asyncio.sleep(0.5)
            await self.stack.wait_quiet(30.0)
            deadline = time.monotonic() + 20.0
            while self.front.turn_in_progress and time.monotonic() < deadline:
                await asyncio.sleep(0.2)
            self._take_what_came(session)
        await self._feature_news(session)
        return self._seen("", empty="")

    async def _tool_open_app(self, call: ToolCall, moment: "_Moment") -> str:
        assert self.front is not None
        session = moment.session
        started = ""
        if not self.stack_up:
            # She quit it, or it crashed with nobody there: opening it starts it.
            await self._start_stack(self.sim_now(), why=f"she opened the application ({session.session_id})")
            self._counts["started_by_her"] += 1
            started = "软件启动了，"
        if self.front.connected:
            # Switching to the window that was open all along is looking at it, as far as the floor goes.
            moment.opened += 1
            self._her_day(session)["opened"] += 1
            return self._seen(f"[{clock(self.sim_now())}] 聊天窗口本来就开着。", empty="")
        if self.front.window_open:
            # The server dropped it: what it held is filed and its tasks ended before a new one opens.
            if not await self._reopen_after_drop(session):
                self._fresh = []
                moment.end(ok=False, how="gave_up", why="the window would not open again after a drop")
                return f"[{clock(self.sim_now())}] 聊天窗口打不开，软件没反应。"
            moment.opened += 1
            moment.trigger = "open"
            self._her_day(session)["opened"] += 1
            return self._seen(f"[{clock(self.sim_now())}] 聊天窗口重新打开了。", empty="它还没说话。")
        self._page_session = session
        self._page_opening = True
        try:
            await self._open_page(session)
        except (FrontendError, httpx.HTTPError, OSError) as exc:
            self._event("open_failed", session_id=session.session_id, error=f"{type(exc).__name__}: {exc}"[:300])
            # Opening can fail after the socket is up (the wait for the greeting
            # goes through the control channel). Left open, the next session
            # would take this page for its own: no greeting, no "just opened".
            # What it had pushed by then is the greeting that was asked for.
            await self._close_page(session, ok=False, ending="open_failed", unsolicited_kind="greeting")
            self._fresh = []
            moment.end(ok=False, how="gave_up", why="the window would not open")
            return f"[{clock(self.sim_now())}] 聊天窗口打不开，软件没反应。"
        self._page_opening = False
        moment.opened += 1
        moment.trigger = "open"
        self._her_day(session)["opened"] += 1
        return self._seen(f"[{clock(self.sim_now())}] {started}聊天窗口打开了。", empty="它还没说话。")

    async def _tool_say(self, call: ToolCall, moment: "_Moment") -> str:
        assert self.front is not None and self.simuser is not None
        session = moment.session
        message = self.simuser.read_say(call)
        if not message.text:
            return "（没发出去：这条消息是空的。）"
        if message.too_long:
            self._counts["simuser_too_long"] += 1
            self._event("simuser_too_long", session_id=session.session_id, chars=len(message.text))
            return f"（没发出去：这条有 {len(message.text)} 个字，超过 {MAX_MESSAGE_CHARS} 字了。重新写一条短一点的。）"
        if not self.front.connected:
            return f"[{clock(self.sim_now())}] 聊天窗口没开着，消息没发出去。要说话先 open_app。"
        interrupted = await self._type(message, moment)
        if interrupted:
            return interrupted
        outcome = await self._send(session, message, moment)
        told = self._ledger_note(message, outcome)
        if not outcome.replied:
            went = outcome.sent
            if not await self._after_failure(moment, outcome):
                return self._seen("", empty="") + f"\n[{clock(self.sim_now())}] {'它一直没有回复' if went else '消息一直发不出去'}，你不等了。" + told
            text = self._seen("", empty="")
            if went:
                return (text + "\n" if text else "") + f"[{clock(self.sim_now())}] 它没有回复。" + told
            return (text + "\n" if text else "") + f"[{clock(self.sim_now())}] 这条没发出去（连接出错了）。"
        moment.failures = 0
        moment.limited_waits = 0
        moment.exchanges += 1
        moment.trigger = "chat"
        return self._seen("", empty="") + told

    def _ledger_note(self, message: SimUserMessage, outcome: TurnOutcome) -> str:
        """What the safety net tells her about her report: ids it did not know, and the ids of what she made up."""
        parts: list[str] = []
        if message.unknown_fact_ids:
            parts.append(f"（about 里的 {'、'.join(message.unknown_fact_ids)} 不是你知道的事的 id，没记。）")
        made_up = [
            f"[{fact_id}] {text.rstrip('。.')}" for fact_id, text in outcome.ledger if fact_id.startswith(IMPROVISED_PREFIX)
        ]
        if made_up:
            parts.append(f"（你临场说的记下了：{'；'.join(made_up)}。以后再提到时把 id 写进 about。）")
        return "".join("\n" + part for part in parts)

    async def _after_failure(self, moment: "_Moment", outcome: TurnOutcome) -> bool:
        """A message that got nothing back, or did not go: wait as configured. False when the session gives up.

        A message that got no answer is not sent again as it was: it is with
        the stack (the product keeps it in its history), so she is told that
        nothing came back and does whatever she does next. After a rate-limit
        or quota answer the run first waits, in real time, as long as the
        configuration says.
        """
        assert self.front is not None
        resilience = self.config.resilience
        session = moment.session
        if outcome.limited:
            moment.limited_waits += 1
            if moment.limited_waits > resilience.rate_limit_attempts:
                self._event("session_gave_up", session_id=session.session_id, why="rate limited too often")
                moment.end(ok=False, how="gave_up", why="rate limited too often")
                return False
            waits = resilience.rate_limit_waits
            await self._wait_real(waits[min(moment.limited_waits, len(waits)) - 1], why="rate_limit", session=session)
        else:
            moment.failures += 1
            if moment.failures > len(resilience.no_reply_waits):
                self._event("session_gave_up", session_id=session.session_id, why=outcome.reason)
                moment.end(ok=False, how="gave_up", why=outcome.reason or "no reply")
                return False
            await self._wait_real(resilience.no_reply_waits[moment.failures - 1], why="no_reply", session=session)
        if not self.front.connected and not await self._reopen_after_drop(session):
            # The socket went with the failure and the page could not reconnect:
            # this session is over, the run is not.
            moment.end(ok=False, how="gave_up", why="the page could not reconnect")
            return False
        if outcome.sent:
            moment.trigger = "no_reply"
        return True

    async def _type(self, message: SimUserMessage, moment: "_Moment") -> str:
        """The simulated time it takes her to read, think and type this message; what stopped her, if anything.

        Drawn for the message (:meth:`turn_seconds`); the real seconds she took
        to decide on it are part of it. It costs no real time, and the page
        sends no proactive request while she types. A restart or crash whose
        time comes first happens then, and the message is not sent; so it is
        not when her time is up first. Empty when she sends it.
        """
        taken = self.turn_seconds(moment.session, moment.messages + 1, message.text)
        typed_at = self.sim_epoch() + max(0.0, taken - (time.monotonic() - self._her_last_action))
        timed = self._next_timed(typed_at)
        if timed is not None and float(timed["at"]) <= min(typed_at, moment.deadline):
            if float(timed["at"]) > self.sim_epoch():
                await self._advance(to=dt.datetime.fromtimestamp(float(timed["at"])), why="typing")
            happened = await self._fire_timed(timed, present=True, moment=moment)
            return happened.lstrip(NL_CHAR) + NL_CHAR + "（你正打着字，这条没发出去。）"
        if typed_at > moment.deadline:
            if moment.deadline > self.sim_epoch():
                await self._advance(to=dt.datetime.fromtimestamp(moment.deadline), why="typing")
            self._time_is_up(moment, why="time", tell=False)
            return "（没发出去：还没打完你就得走了。）"
        if typed_at > self.sim_epoch():
            await self._advance(to=dt.datetime.fromtimestamp(typed_at), why="typing")
        return await self._came_due_first(
            moment, interrupted="（你正打着字，这条没发出去。）", out_of_time="（没发出去：还没打完你就得走了。）",
        )

    async def _tool_say_nothing(self, call: ToolCall, moment: "_Moment") -> str:
        assert self.front is not None
        moment.said_nothing += 1
        if not self.front.connected:
            return f"[{clock(self.sim_now())}] 聊天窗口没开着。"
        happened = await self._let_time_pass(moment, SAY_NOTHING_SECONDS, attended=True, until_it_speaks=True)
        if self._spoke_first():
            moment.trigger = "proactive"
        return self._seen("", empty=f"[{clock(self.sim_now())}] 它没有再说什么。") + happened

    async def _tool_wait(self, call: ToolCall, moment: "_Moment") -> str:
        assert self.front is not None
        minutes, doing, at_screen = read_wait(call.args)
        moment.waits += 1
        seconds = max(0.0, min(minutes * 60.0, moment.deadline - self.sim_epoch()))
        self._event(
            "her_wait", session_id=moment.session.session_id, minutes=minutes, doing=doing, at_screen=at_screen,
            seconds_given=round(seconds),
        )
        away_from_an_open_window = not at_screen and self.front.connected
        happened = await self._let_time_pass(moment, seconds, attended=at_screen)
        if self._spoke_first():
            moment.trigger = "proactive"
        if away_from_an_open_window and not moment.over:
            # She went off and is back in the same moment.
            moment.waits_away += 1
        now = f"现在 {clock(self.sim_now())}。" + happened.lstrip("\n")
        if happened:
            now += "\n"
        if not self.stack_up:
            return now + "软件没在运行。"
        if not self.front.connected:
            return now + "聊天窗口关着。"
        return self._seen(
            now + ("这期间它发来：" if at_screen else "你回到屏幕前，看到它发来："), empty="",
        ) if self._fresh else now + "这期间它没有发消息。"

    async def _tool_leave(self, call: ToolCall, moment: "_Moment") -> str:
        """She is done for now; how she leaves is carried out once the moment is over (:meth:`_carry_out_leaving`)."""
        assert self.front is not None
        how, want = read_leave(call.args)
        if how == "walk_away" and not self.front.connected:
            # Walking away from a window that is not open is just leaving.
            how = "left"
        if how in ("quit_app", "close_window") and not self.stack_up:
            # Nothing to quit or close: the application is not running.
            how = "left"
        moment.end(ok=True, how=how, why="she left")
        moment.left_at = self.sim_epoch()
        moment.want_to_come_back = want
        self._event(
            "her_leave", session_id=moment.session.session_id, how=how, want_to_come_back=want,
            how_as_written=call.args.get("how"),
        )
        now = clock(self.sim_now())
        if how == "walk_away":
            return f"[{now}] 你走开了，聊天窗口还开着。"
        if how == "left":
            return f"[{now}] 你走开了，聊天窗口没开着。"
        if how == "quit_app":
            return f"[{now}] 你退出了软件。"
        if how == "shutdown":
            return f"[{now}] 你关了机。"
        if how == "close_lid":
            return f"[{now}] 你合上了电脑。"
        if not self.front.connected:
            return f"[{now}] 你走了，聊天窗口本来就没开着。"
        return f"[{now}] 你关了聊天窗口。"

    async def _let_time_pass(
        self, moment: "_Moment", seconds: float, *, attended: bool, until_it_speaks: bool = False,
    ) -> str:
        """Time goes by in her moment while she does not write: up to ``seconds``, within the moment's time.

        With the window open the proactive timer runs (``attended``: she is at
        the screen); otherwise the clock just moves on, on paper when the
        application is not running. A restart or a crash whose time comes
        meanwhile happens then; what she sees of it is returned. With
        ``until_it_speaks`` the stretch ends as soon as NEKO says something.
        """
        assert self.front is not None
        end = min(self.sim_epoch() + max(0.0, seconds), moment.deadline)
        told = ""
        while self.sim_epoch() < end - 0.05 and not moment.over:
            timed = self._next_timed(end)
            stretch_end = float(timed["at"]) if timed is not None else end
            if stretch_end > self.sim_epoch():
                if self.awake and self.front.connected:
                    delivered = await self._idle(
                        moment.session, stretch_end - self.sim_epoch(), attended=attended, until=stretch_end,
                        until_it_speaks=until_it_speaks,
                    )
                    if until_it_speaks and delivered:
                        # What she sees ends the wait, but a restart or crash whose time came while NEKO was
                        # speaking has happened by the time she looks.
                        if timed is not None and self.sim_epoch() >= float(timed["at"]) - 0.05 and timed in self._timed:
                            told += await self._fire_timed(timed, present=attended, moment=moment)
                        break
                elif self.awake:
                    await self._advance(to=dt.datetime.fromtimestamp(stretch_end), why="her_wait")
                else:
                    self._frozen_sim = max(self.sim_epoch(), stretch_end)
            if timed is not None and self.sim_epoch() >= float(timed["at"]) - 0.05 and timed in self._timed:
                told += await self._fire_timed(timed, present=attended, moment=moment)
            elif timed is None and not self.awake:
                break
        self._drop_missed_timed()
        return told

    def _tool_note(self, call: ToolCall, moment: "_Moment") -> str:
        assert self.recorder is not None
        now = self.sim_now()
        self.recorder.append(
            NOTES_STREAM,
            {
                "sim_time": now.isoformat(timespec="seconds"), "sim_day": logical_day(now, self.config.start),
                "session_id": moment.session.session_id, "after_message": moment.messages, **read_note(call.args),
            },
        )
        moment.notes += 1
        self._counts["simuser_notes"] += 1
        return "记下了。"

    async def _idle(
        self, session: PlannedSession, seconds: float, *, attended: bool, until: float, until_it_speaks: bool = False,
    ) -> int:
        """The window is open and she does not write: simulated time goes on and the proactive timer runs.

        ``attended``: she is at the machine (the stack sees someone there). The
        stretch ends after ``seconds``, at ``until`` at the latest, or, with
        ``until_it_speaks``, as soon as NEKO has said something. Returns how
        many times NEKO said something of its own: a proactive request that
        delivered a message, or a greeting the page had held back (not a
        proactive request, and not counted as one). She answers none of them
        here: what she makes of them is hers, with her next call.
        """
        assert self.front is not None and self.stack is not None
        proactive = self.config.proactive
        end_epoch = min(self.sim_epoch() + max(0.0, seconds), until)
        await self._show_screen(session, attended=attended)
        if self._timer is None:
            self._new_timer()
        timer = self._timer
        assert timer is not None
        delivered_total = 0
        cap = proactive.max_requests_per_linger

        async def stopped_at(when: float) -> bool:
            # Nobody answered for long enough: the sandbox sends nothing more until she writes.
            # The window's timer outlives one stretch: the stop is recorded once, the first time it is met.
            already = timer.stopped
            if not timer.stop_due(when):
                return False
            if not self._timer_stop_recorded:
                self._timer_stop_recorded = True
                if not already and when > self.sim_epoch():
                    # Stopped by the thirty minutes: that is when the request would have come, and when it is on record.
                    await self._advance(to=dt.datetime.fromtimestamp(when), why="proactive_timer")
                self._event("proactive_stopped", session_id=session.session_id, unanswered=timer.unanswered)
            return True

        while True:
            # Settings read since the next firing was worked out (with a reply, at the end of the last stretch)
            # may have changed the interval: that firing is not waited for. From here on it is the window's
            # timer as it is now, retimed here or with the last look.
            self._retime_for_a_changed_interval(session)
            assert self._timer is not None
            timer = self._timer
            earliest = self._last_user_message_epoch + MIN_SECONDS_AFTER_USER_INPUT
            if self._timer_due is None:
                self._timer_due = self.sim_epoch() + timer.next_delay()
            fire_at = max(self._timer_due, earliest)
            # What the page does by itself before then (or before the stretch's end) comes first, at its own
            # time: a song card's ten seconds, a held greeting (which, NEKO having spoken, may end the stretch).
            if await self._page_moments_until(min(fire_at, end_epoch), session, until_it_speaks=until_it_speaks):
                delivered_total += 1
                if until_it_speaks:
                    self._take_what_came(session)
                    return delivered_total
            if self._timer is not timer or self._retime_for_a_changed_interval(session):
                # The page's own moments looked at it: a reload gave the window a timer of its own, or a new
                # interval was read. The firing worked out on the old timer is not waited for, nor is a stop it
                # would have met, nor is the stretch given up for it.
                continue
            if fire_at >= end_epoch:
                # The next firing is not in this stretch: whether it would be held back is decided when it comes.
                break
            # Before the sandbox cap: a stop that happens now is recorded.
            if await stopped_at(fire_at):
                break
            if proactive.enabled and cap and self._stay_requests >= cap:
                # The insurance: the sandbox's own stop should have come long before.
                if not self._stay_cap_recorded:
                    self._stay_cap_recorded = True
                    self._counts["proactive_cap_reached"] += 1
                    self._event(
                        "proactive_cap_reached", session_id=session.session_id, requests=self._stay_requests, cap=cap,
                        unanswered=timer.unanswered, stopped=timer.stopped,
                    )
                break
            if not proactive.enabled:
                break
            await self._control_point(f"idle in {session.session_id}")
            # A window lost meanwhile is seen to just below.
            if self.sim_epoch() < fire_at:
                await self._advance(to=dt.datetime.fromtimestamp(fire_at), why="proactive_timer")
            if self.sim_epoch() >= end_epoch:
                # Simulated time went on while the run was paused, and the stretch is
                # over: the request that was due belongs to no stretch any more.
                break
            if not self.front.connected:
                self._event("page_lost_during_linger", session_id=session.session_id, closed=self.front.closed_by_server)
                return delivered_total
            await self._show_screen(session, attended=attended)
            if await stopped_at(self.sim_epoch()):
                # A pause, or the screen being set up, took the firing past the line.
                break
            if self.sim_epoch() >= end_epoch:
                # Setting up the screen took the firing past the stretch's end.
                break
            page_fields: dict[str, Any] = {}
            if self.features is not None:
                if await self._feature_news(session):
                    delivered_total += 1
                    if until_it_speaks:
                        self._take_what_came(session)
                        return delivered_total
                if self.sim_epoch() >= end_epoch:
                    # A reload or a greeting that went with the look took the firing past the stretch's end.
                    break
                if not self.front.connected:
                    return delivered_total
                # A reload just now gave the window a timer of its own: from here on it is that one.
                assert self._timer is not None
                timer = self._timer
                held_until = self.features.proactive_held_until(self.sim_epoch())
                if held_until is not None:
                    # The page sends nothing now (an icebreaker, or proactive chat turned off): the next firing
                    # is looked at once that is over, or not in this stretch.
                    self._counts["proactive_held"] += 1
                    self._event(
                        "proactive_held", session_id=session.session_id,
                        until=None if held_until == float("inf") else dt.datetime.fromtimestamp(held_until).isoformat(timespec="seconds"),
                    )
                    self._timer_due = min(held_until, end_epoch)
                    continue
                if self._retime_for_a_changed_interval(session):
                    # Read with the look just now: the firing due on the old interval is not sent.
                    continue
                page_fields = self.features.proactive_request(self.sim_epoch()) or {}
            request_started = time.monotonic()
            result = await self.front.proactive_chat(
                enabled_modes=list(page_fields.get("enabled_modes", proactive.enabled_modes)),
                base_interval_seconds=float(page_fields.get("base_interval_seconds", proactive.base_interval_seconds)),
                now=self.sim_epoch(),
                **{key: page_fields[key] for key in (
                    "is_music_occupied", "mini_game_invite_enabled", "theater_invite_enabled", "vision_chat_enabled",
                    "vision_interval_seconds",
                ) if key in page_fields},
            )
            if result.get("skipped"):
                # The page sent nothing after all: not a request of the stay, and its timer keeps its level.
                self._counts["proactive_skipped"] += 1
                self._event("proactive_skipped", session_id=session.session_id, why=result["skipped"])
                self._timer_due = None
                continue
            request_seconds = time.monotonic() - request_started
            self._counts["proactive_real_ms"] += int(request_seconds * 1000)
            self._stay_requests += 1
            body = result.get("body") if isinstance(result.get("body"), dict) else {}
            action = str(body.get("action") or "")
            reason = str(body.get("reason_code") or "")
            # Fired: the next firing is worked out afresh from here.
            self._timer_due = None
            timer.request_sent(
                status=result.get("status"), reason_code=reason,
                next_schedule_fixed_mode=body.get("next_schedule_fixed_mode"),
                action=action, success=body.get("success"), now=self.sim_epoch(),
            )
            sent = result.get("sent") or {}
            self._counts[f"proactive:{action or result.get('status')}"] += 1
            self._counts["proactive_requests"] += 1
            if sent.get("screenshot"):
                self._counts["proactive_with_screenshot"] += 1
            scene_id = self._screen_scene.id if self._screen_scene else None
            self._event(
                "proactive_request", session_id=session.session_id, status=result.get("status"), action=action,
                reason_code=reason, level=timer.level, fixed_mode=timer.fixed_mode, unanswered=timer.unanswered,
                source_mode=body.get("source_mode"), error=result.get("error"),
                real_seconds=round(request_seconds, 2), modes=sent.get("enabled_modes"),
                screenshot=bool(sent.get("screenshot")), window_title=sent.get("window_title"), scene=scene_id,
                attended=attended,
            )
            if action != "chat":
                continue
            deadline = time.monotonic() + 20.0
            turns: list[Turn] = []
            while time.monotonic() < deadline:
                turns.extend(self.front.take_unsolicited())
                if turns and not self.front.turn_in_progress:
                    break
                await asyncio.sleep(0.2)
            # Record every turn before asking whether any was delivered: any() over
            # a generator would stop at the first and drop the rest.
            recorded = [
                self._record_unsolicited(
                    turn, session, kind="proactive", source_mode=body.get("source_mode"),
                    with_screenshot=bool(sent.get("screenshot")),
                    scene=scene_id if sent.get("screenshot") else None,
                )
                for turn in turns
            ]
            if self.features is not None:
                # Cards that came with it: shown after its message, reported as shown.
                self._show_features(await self.features.on_proactive_answer(body, self.sim_epoch()), session)
            if any(recorded):
                delivered_total += 1
                if until_it_speaks:
                    self._take_what_came(session)
                    return delivered_total
        if await self._page_moments_until(end_epoch, session, until_it_speaks=until_it_speaks):
            delivered_total += 1
            if until_it_speaks:
                self._take_what_came(session)
                return delivered_total
        if self.sim_epoch() < end_epoch:
            await self._advance(to=dt.datetime.fromtimestamp(end_epoch), why="idle_attended" if attended else "idle_away")
        self._take_what_came(session)
        if self.front.connected and await self._feature_news(session):
            delivered_total += 1
        return delivered_total

    def _take_what_came(self, session: PlannedSession) -> None:
        """File what the window received without a request of the sandbox's: a late answer above all."""
        assert self.front is not None
        for turn in self.front.take_unsolicited():
            self._record_unsolicited(turn, session, kind="proactive")

    def _after_her_moment(self, moment: "_Moment") -> None:
        """Her moment is over and her leaving carried out: keep how it went, and what the next block tells her about it."""
        assert self.recorder is not None and self.front is not None
        now = self.sim_now()
        session = moment.session
        # A window she left open goes on receiving what NEKO says, and she sees it when she is back. After a
        # window she closed, nothing more came.
        left_open = self.front.connected
        unseen = [[epoch, seq, text] for epoch, seq, text, _kind in self._fresh] if left_open else []
        self._fresh = []
        left = dt.datetime.fromtimestamp(moment.left_at) if moment.left_at is not None else now
        self._her = {
            "last_left": left.isoformat(timespec="seconds"), "last_left_day": logical_day(left, self.config.start),
            "last_how": moment.how or "close_window", "closed": [], "unseen": unseen, "window_left_open": left_open,
            "window_closed_at": None,
        }
        closes_at = self._window_close_at
        floor = moment.floor
        short = False
        if floor is not None:
            day = self._her_day(session)
            short = day["opened"] < self.config.simuser.floor_opens_per_day or day["messages"] < floor.messages_wanted
            if short:
                self._event(
                    "floor_short", session_id=session.session_id, opened=moment.opened, said_today=day["messages"],
                    wanted=floor.messages_wanted, why=floor.gave_up or moment.why,
                )
                self._counts["floor_short"] += 1
        self._counts[f"moments_left:{moment.how or 'unknown'}"] += 1
        self._counts["waits_away_and_back"] += moment.waits_away
        self.recorder.append(
            MOMENTS_STREAM,
            {
                "session_id": session.session_id, "kind": session.kind, "day": session.day,
                "started": dt.datetime.fromtimestamp(moment.started).isoformat(timespec="seconds"),
                "ended": now.isoformat(timespec="seconds"),
                "minutes": round((now.timestamp() - moment.started) / 60.0, 1),
                "ok": moment.ok, "how": moment.how, "why": moment.why, "want_to_come_back": moment.want_to_come_back,
                "calls": moment.calls, "messages": moment.messages, "answered": moment.exchanges,
                "opened": moment.opened, "said_nothing": moment.said_nothing, "waits": moment.waits, "notes": moment.notes,
                "checks": moment.checks, "checks_not_scored": moment.checks_not_scored, "tools": dict(moment.tools),
                "found": moment.found, "found_neko_stopped": moment.found_neko_stopped, "waits_away": moment.waits_away,
                "window_left_open": left_open, "unseen_after": len(unseen),
                "window_closes_at": dt.datetime.fromtimestamp(closes_at).isoformat(timespec="seconds") if closes_at is not None else None,
                "back_to_work": session.back_to_work or None,
                "crashed": moment.crashed, "restarted": moment.restarted,
                "floor": {**floor.to_dict(), "short": short} if floor is not None else None,
            },
        )

    async def _carry_out_leaving(self, moment: "_Moment") -> None:
        """Do what she chose when she left: leave the window open, close it, quit, shut down, close the lid.

        The safety net's endings (her time was up, the window would not
        open, her model failed) close the window.
        """
        assert self.front is not None
        session = moment.session
        how = moment.how
        if how in ("walk_away", "close_lid") and self.front.connected:
            # Open, and nobody at it: the proactive timer goes on until she is back, the window is closed for
            # her, or the computer goes off or to sleep. Under a closed lid it just stays open.
            close_at = None
            if how == "walk_away":
                left = moment.left_at if moment.left_at is not None else self.sim_epoch()
                close_at = left + walk_away_linger_seconds(
                    self.config.seed, session.session_id, self.config.routine.walk_away_linger_seconds,
                )
                self._window_close_at = close_at
            self._event(
                "window_left_open", session_id=session.session_id, how=how,
                closes_at=dt.datetime.fromtimestamp(close_at).isoformat(timespec="seconds") if close_at is not None else None,
            )
        elif self._page_session is not None or self.front.window_open:
            await self._close_page(self._page_session or session, ok=moment.ok, ending=how or "closed")
        else:
            # She never opened it, or it was closed already (a window that would not open).
            await self._after_page_closed(session)
        if how == "quit_app" and self.stack_up:
            await self._stop_stack(kind="quit", killed=False, until=None, tell_later=False, session=session)
        elif how == "shutdown" and self.stack_up:
            await self._stop_stack(kind="shutdown", killed=False, until=None, tell_later=False, session=session)
        elif how == "shutdown":
            # The application was off already (quit, or crashed with nobody there): the computer goes off
            # all the same, and when she next sits down it is turned on and the application starts with it.
            self._down_kind, self._down_until = "shutdown", None
            self._event("computer_shut_down", session_id=session.session_id, application_was="off")
        elif how == "close_lid" and self.awake:
            await self._close_lid(kind="her", tell_later=False)

    async def _run_session(self, session: PlannedSession) -> bool:
        """One moment the schedule says she is free. What happens in it is hers (see :meth:`_her_moment`)."""
        assert self.front is not None and self.stack is not None
        await self._reach(session.start, why="until_session")
        await self._sit_down(session)
        await self._control_point(f"before {session.session_id}")
        self._current_session = session.session_id
        self.log(f"[nekobox] {self.sim_now().strftime('%m-%d %H:%M')} session {session.session_id} ({session.kind})")
        self._event("session_start", session=session.to_dict())
        moment = await self._her_moment(session)
        await self._carry_out_leaving(moment)
        self._after_her_moment(moment)
        self._current_session = ""
        return moment.ok

    async def _world_closure(self, downtime: PlannedDowntime) -> None:
        """What the plan does to the computer after one of her moments, unless it is off or asleep already."""
        if not self.awake:
            self._event(
                "app_closed_skipped", downtime=downtime.to_dict(),
                why="the application was not running or the lid was closed already",
            )
            return
        if downtime.how == "lid":
            await self._close_lid(kind=downtime.kind, tell_later=True)
        else:
            await self._stop_stack(
                kind=downtime.kind, killed=downtime.killed, until=downtime.until, how=downtime.how, tell_later=True,
            )

    async def _after_session(self, session: PlannedSession) -> None:
        """Close the application, shut the computer down or close its lid, if the plan says so after this session."""
        for downtime in self.downtimes:
            if downtime.timed or downtime.session_id != session.session_id:
                continue
            if not self.awake:
                await self._world_closure(downtime)  # says it was skipped
                continue
            stop_at = self.sim_now() + dt.timedelta(seconds=downtime.stop_delay_seconds)
            if downtime.until is not None and stop_at >= downtime.until:
                self._event("app_closed_skipped", downtime=downtime.to_dict(), why="the session ran past the reopening")
                continue
            following = self._next_planned(session)
            if downtime.until is None and following is not None and stop_at >= following.start:
                # Her next moment comes first: the plan's closure is not carried out, and the moment is not pushed back.
                self._event("app_closed_skipped", downtime=downtime.to_dict(), why="her next moment comes first")
                continue
            # The way to the stop can cross the end of a day, and that day's
            # checkpoint already has this session behind it. It has to say
            # that the stop is still to come, or a run resumed from it would
            # leave the application running through the whole closure.
            self._pending_closure = {
                "downtime_id": downtime.downtime_id, "stop_at": stop_at.isoformat(timespec="seconds"),
            }
            await self._reach(stop_at, why="until_app_closed")
            await self._world_closure(downtime)
            self._pending_closure = None

    async def _finish_pending_closure(self) -> None:
        """After a resume: carry out the closure that was on its way when the checkpoint was taken."""
        pending, self._pending_closure = self._pending_closure, None
        if pending is None:
            return
        downtime = next((item for item in self.downtimes if item.downtime_id == pending.get("downtime_id")), None)
        if downtime is None or not self.awake:
            self._event("app_closure_not_resumed", pending=pending, why="no such closure in the plan, or already closed")
            return
        stop_at = dt.datetime.fromisoformat(str(pending["stop_at"]))
        self._event("app_closure_resumed", downtime=downtime.to_dict(), stop_at=pending["stop_at"])
        if stop_at > self.sim_now():
            await self._reach(stop_at, why="until_app_closed")
        await self._world_closure(downtime)

    async def _close_page(
        self, session: PlannedSession, *, ok: bool, ending: str, unsolicited_kind: str = "proactive"
    ) -> None:
        """Close the window and file what was still on its way under this session.

        A proactive message can finish arriving between the last look and the
        close. It belongs to this session and this simulated time; kept in the
        page object it would come out hours later as the next session's greeting.
        """
        assert self.front is not None
        was_open = self.front.window_open
        await self._page_goes()
        leftover = await self.front.close() or []
        # Non-empty when it was the server that closed the socket. Read after
        # the close: a server close that arrived together with ours is only
        # known once the socket has been wound down.
        server_close = self.front.closed_by_server
        for turn in leftover:
            self._record_unsolicited(turn, session, kind=unsolicited_kind, taken_at="close")
        self._page_session = None
        self._page_opening = False
        self._screen_scene = None
        self._window_close_at = None
        if was_open:
            self._event(
                "page_closed", session_id=session.session_id, ending=ending, ok=ok,
                closed_by="server" if server_close else "client", server_close=server_close,
            )
        await self._after_page_closed(session)

    async def _after_page_closed(self, session: PlannedSession) -> None:
        """Nobody at the machine any more; bring in what the stack has to hand over."""
        if self.stack is None or not self.stack.alive():
            # Nothing to ask a child that is gone. Said out loud: what it did
            # after the last pull is not in the record, and that should show.
            self._event("collect_skipped", session_id=session.session_id, reason="the stack is not running")
            return
        try:
            # The window is closed: nobody is at this machine for the stack to see.
            await self._set_desktop(None, attended=False)
            await self._collect_from_child()
        except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError) as exc:
            # A transport error or an answer of the wrong shape. Bookkeeping
            # only, and the cursors have not moved: the next close, or the end
            # of the run, picks up what this one could not fetch.
            self._event("collect_failed", session_id=session.session_id, error=f"{type(exc).__name__}: {exc}"[:300])

    # ----------------------------------------------------------------------- run

    async def _wind_down(self, *, ended: bool = False) -> tuple[int | None, dict[str, Any]]:
        """The end of a run: close a window still open, last figures from the child, stop the stack.

        The window comes first: closing it can make the product end the
        session and call a model once more, and that belongs in the figures
        collected after it. The page's HTTP client is closed and the stack is
        stopped whatever the steps before them do. A child left running would
        keep its ports and go on calling models with nobody recording it.
        """
        assert self.stack is not None and self.front is not None
        token_usage: dict[str, Any] = {}
        exit_code: int | None = None
        # The session whose window is still open, if the run stopped inside one,
        # and what its unsolicited messages are: the greeting while it loads.
        stopped_in = self._page_session
        stopped_kind = "greeting" if self._page_opening else "proactive"
        try:
            if stopped_in is not None:
                # The window may hold messages nobody has taken. They are filed
                # under that session like at any other close.
                try:
                    # A run that went to its end closes the window she left open as the end of the run, not as a stop.
                    await self._close_page(
                        stopped_in, ok=ended, ending="run_end" if ended else "run_stopped", unsolicited_kind=stopped_kind,
                    )
                except Exception as exc:  # noqa: BLE001 - a window that will not close must not cost the summary
                    self._wind_down_problem("closing the window", exc)
                if self.stack.alive():
                    # Closing the window makes the product end the session, which
                    # can take a model call. A run that ends normally has waited
                    # for the stack to settle; one that stops here waits too, or
                    # that call would be cut off by the stop below and missed.
                    try:
                        await self.stack.wait_quiet(WIND_DOWN_QUIET_SECONDS)
                    except Exception as exc:  # noqa: BLE001 - the figures are taken anyway
                        self._wind_down_problem("waiting for the stack to settle", exc)
            if self.stack.alive():
                try:
                    await self._collect_from_child()
                    await self._read_child_audit()
                    async with httpx.AsyncClient(timeout=20.0, trust_env=False) as client:
                        response = await client.get(f"{self.stack.main_url}/api/token-usage", params={"days": 90})
                        if response.status_code == 200:
                            token_usage = response.json()
                except Exception as exc:  # noqa: BLE001 - figures are lost, the run's record and summary are not
                    # A transport error, an answer that is not JSON, one with a key missing.
                    self._wind_down_problem("collecting from the child", exc)
        except (asyncio.CancelledError, KeyboardInterrupt) as exc:
            # Ctrl-C while winding down. The figures not taken yet are given up;
            # the page and the stack are still closed below, and run() still
            # writes the summary before it passes the interruption on.
            self._note_interruption(exc, during="wind_down")
        finally:
            try:
                # Empty unless closing the window failed above: then this is
                # where what the window held finally comes out.
                for turn in await self.front.aclose() or []:
                    if stopped_in is not None:
                        self._record_unsolicited(turn, stopped_in, kind=stopped_kind, taken_at="close")
            except Exception as exc:  # noqa: BLE001 - a page that will not close must not cost the summary
                self._wind_down_problem("closing the page", exc)
            except (asyncio.CancelledError, KeyboardInterrupt) as exc:
                self._note_interruption(exc, during="wind_down")
            finally:
                # Not negotiable: a child left running keeps its ports and goes
                # on calling models. A stop that is interrupted is done over,
                # however often that happens. Every pass ends in a kill at the
                # latest, so this is over as soon as the interruptions are.
                while True:
                    try:
                        exit_code = await self.stack.stop()
                        closer = getattr(self.stack, "aclose", None)
                        if closer is not None:
                            await closer()
                        break
                    except (asyncio.CancelledError, KeyboardInterrupt) as exc:
                        self._note_interruption(exc, during="wind_down")
                    except stack_process.StackError as exc:
                        # Killed and still there. Trying again would end the same way; it is said,
                        # and the run still gets its summary.
                        self._wind_down_problem("stopping the stack", exc)
                        self._stack_not_stopped = str(exc)[:300]
                        break
        return exit_code, token_usage

    def _note_interruption(self, exc: BaseException, *, during: str) -> None:
        """Remember the first Ctrl-C of a run; run() raises it again after the summary."""
        if self._interrupted is not None:
            return
        self._interrupted = exc
        self.log("[nekobox] run interrupted; winding down and writing the summary")
        if self.recorder is not None:
            self._event("run_interrupted", during=during)

    def _wind_down_problem(self, step: str, exc: BaseException) -> None:
        problem = f"{type(exc).__name__}: {exc}"[:300]
        self.log(f"[nekobox] {step} failed: {problem}")
        if self.recorder is not None:
            # Through _event like every other event, so it carries the simulated time.
            self._event("wind_down_failed", step=step, error=problem)

    def _token_usage_from_disk(self) -> dict[str, Any]:
        """The product's own usage file, for a run that ends with the application closed."""
        assert self.layout is not None
        path = self.layout.root / "config" / "token_usage.json"
        try:
            data = json.loads(path.read_bytes().decode("utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    async def run(self) -> dict[str, Any]:
        """Run to the end, or to whatever stops it; the summary is written either way."""
        try:
            return await self._run_owned()
        finally:
            # Only now, after the summary and the last progress: until then
            # nobody else may take this run directory up.
            self._release_ownership()

    async def _run_owned(self) -> dict[str, Any]:
        guard = stack_process.arm_write_guard()
        roots = guard.roots()
        before = realroot.snapshot(roots)
        ports_before = realroot.real_app_ports_in_use()
        self.prepare()
        assert self.layout is not None and self.recorder is not None
        config = self.config
        ports, reservation = stack_process.reserve_ports(config.ports.plan, config.ports.base)
        self._ports = dict(ports)
        self.stack = stack_process.StackProcess(
            self.layout,
            ports,
            start_iso=config.start.isoformat(timespec="seconds"),
            language=config.neko.language,
            wake_min_delay=config.speed.wake_min_delay,
            coalesce_seconds=config.speed.coalesce_seconds,
            record_prompts=config.record.prompts,
            non_mainland=FREE_ROUTES[config.neko.free_route],
            china_region=CONTENT_REGIONS[config.neko.content_region],
        )
        self.front = HeadlessFrontend(
            self.stack.main_url, config.neko.character_name, language=config.neko.language, rng=self.rng
        )
        # The page's features, with a random source of their own: ids they make move nothing else of the run.
        self.features = Features(
            self.front, enabled_modes=config.proactive.enabled_modes,
            base_interval_seconds=config.proactive.base_interval_seconds, language=config.neko.language,
            rng=random.Random(f"{config.seed}:features"),
        )
        if self._resume_features:
            # The browser's storage outlives the application: the tour and the icebreaker days go on from it.
            self.features.restore(self._resume_features)
        _quiet_closed_socket_noise(asyncio.get_running_loop())
        self._started_real = time.monotonic()
        failure = ""
        self._interrupted = None
        token_usage: dict[str, Any] = {}
        # A stop asked of an earlier leg of this run is done with. One asked for
        # since this orchestrator came up (while it was reading its keys or
        # putting the data root back) is meant for it, and is not thrown away.
        runctl.clear_flag_set_before(self.run_dir, "stop", self._came_up_real)
        if not self.resuming:
            self._frozen_sim = config.start.timestamp()
        try:
            self.log(f"[nekobox] run directory: {self.run_dir}")
            self._write_progress("starting")
            if runctl.flag_is_set(self.run_dir, "stop"):
                self._stop_requested = True
                raise StopRequested("before the application was started")
            if self.resuming:
                self.stack.boot = self._resume_boot
                if self._resumed_running:
                    await self._start_stack(self.sim_now(), why="resumed")
                    await self._put_back_what_was_open()
                await self._finish_pending_closure()
            else:
                await self._start_stack(config.start, why="run start")
            self.log(
                f"[nekobox] {len(self.plan) - self._next_session} sessions to run, "
                f"application closed {len(self.downtimes)} times in the plan"
            )
            consecutive_failures = 0
            for index in range(self._next_session, len(self.plan)):
                session = self.plan[index]
                ok = await self._run_session(session)
                self._counts["sessions_ok" if ok else "sessions_failed"] += 1
                self._next_session = index + 1
                consecutive_failures = 0 if ok else consecutive_failures + 1
                if consecutive_failures >= MAX_CONSECUTIVE_SESSION_FAILURES:
                    raise EngineError(f"{consecutive_failures} sessions in a row failed; stopping the run")
                await self._after_session(session)
                self._write_progress()
            await self._reach(self.day_end(config.days), why="until_run_end")
            if self.stack_up:
                await self.stack.wait_quiet(120.0)
            self._write_progress("finishing")
        except StopRequested as exc:
            failure = f"stopped on request ({exc})"
            self.log(f"[nekobox] {failure}; {runctl.resumable_note(self.run_dir)}")
            self._event("run_stopped", where=str(exc))
        except Exception as exc:  # noqa: BLE001 - whatever stopped the run, the record and summary are still written
            import traceback

            failure = f"{type(exc).__name__}: {exc}"[:2000]
            self.log(f"[nekobox] run failed: {failure}")
            self.recorder.append("events", {"event": "run_failed", "error": failure, "traceback": traceback.format_exc()[-4000:]})
        except (asyncio.CancelledError, KeyboardInterrupt) as exc:
            # Ctrl-C. The run ends here, but not without its record: it is wound
            # down and summed up like any other, and the interruption is raised
            # again once that is on disk.
            failure = "interrupted"
            self._note_interruption(exc, during="run")
        finally:
            try:
                exit_code, token_usage = await self._wind_down(ended=not failure and self._interrupted is None)
            finally:
                reservation.release()
        if not self._stack_not_stopped and self.stack_up:
            # The stack is stopped, and the simulated clock stopped with it:
            # what is written from here on says "not running", at this time.
            self._frozen_sim = self.sim_epoch()
        if self._interrupted is not None and not failure:
            # The sessions were all done; the Ctrl-C came while winding down.
            failure = "interrupted while winding down"
        if self._stack_not_stopped:
            # The stack is still there. Nothing written from here on says that it is not, and the
            # run did not end well, however its sessions went and whatever else ended it: said
            # beside any other reason, and what the run's last state goes by.
            problem = f"the stack could not be stopped: {self._stack_not_stopped}"
            failure = f"{failure}; {problem}" if failure else problem
        after = realroot.snapshot(roots)
        summary = self._summarize(
            failure=failure,
            exit_code=exit_code,
            token_usage=token_usage or self._token_usage_from_disk(),
            real_data=realroot.report(
                roots=roots,
                before=before,
                after=after,
                refused=guard.take_recorded(),
                real_app_ports_before=ports_before,
                real_app_ports_after=realroot.real_app_ports_in_use(),
            ),
        )
        self.recorder.write_json("wakes.json", self._wake_log())
        self.recorder.write_json("summary.json", summary)
        self._write_progress(
            "failed" if self._stack_not_stopped
            else "interrupted" if self._interrupted is not None else "stopped" if self._stop_requested
            else "failed" if failure else "finished",
            failure=failure,
        )
        if self._interrupted is not None:
            raise self._interrupted
        return summary

    # ------------------------------------------------------------------- summary

    async def _put_back_what_was_open(self) -> None:
        """A resumed run's stack is a new one: the window she had left open is opened again, without a
        greeting, and a lid that was closed is closed again."""
        session = next((item for item in self.plan if item.session_id == self._resume_window), None)
        if session is not None:
            self._page_session = session
            try:
                await self._open_page(session, greet=False, attended=False)
                self._put_back_window_timer()
                self._window_close_at = self._resume_window_close_at
                self._event("window_put_back", session_id=session.session_id)
            except (FrontendError, httpx.HTTPError, OSError) as exc:
                self._event("open_failed", session_id=session.session_id, after="resume", error=f"{type(exc).__name__}: {exc}"[:300])
                await self._close_page(session, ok=False, ending="open_failed", unsolicited_kind="greeting")
        if self._resume_lid:
            self._note_awake()
            self._lid_virtual = self._lid_since = self.sim_epoch()
            self._event("lid_put_back")

    def _window_timer_state(self) -> dict[str, Any] | None:
        """The open window's proactive timer and its stay, for the checkpoint; None without a window or a timer."""
        if self._timer is None or self.front is None or not self.front.window_open:
            return None
        return {
            "timer": self._timer.state(), "due": self._timer_due, "stop_recorded": self._timer_stop_recorded,
            "stay_requests": self._stay_requests, "stay_cap_recorded": self._stay_cap_recorded,
        }

    def _put_back_window_timer(self) -> None:
        """The window put back after a resume goes on with the timer and stay the checkpoint kept, not a fresh one."""
        kept = self._resume_timer
        if not kept or self._timer is None:
            return
        self._timer.restore(kept.get("timer") or {})
        due = kept.get("due")
        self._timer_due = float(due) if due is not None else None
        self._timer_stop_recorded = bool(kept.get("stop_recorded"))
        self._stay_requests = int(kept.get("stay_requests") or 0)
        self._stay_cap_recorded = bool(kept.get("stay_cap_recorded"))

    def _neko_call_stats(self) -> dict[str, Any]:
        assert self.recorder is not None
        by_endpoint: Counter[str] = Counter()
        by_status: Counter[str] = Counter()
        by_model: Counter[str] = Counter()
        durations: list[int] = []
        for call in self.recorder.read_stream("neko_calls"):
            by_endpoint[f"{call['host']}{call['path']}"] += 1
            by_status[str(call.get("status") if call.get("status") is not None else call.get("error", "error"))[:60]] += 1
            if call.get("model"):
                by_model[str(call["model"])] += 1
                durations.append(int(call.get("duration_ms") or 0))
        durations.sort()
        return {
            "total": sum(by_endpoint.values()),
            "by_endpoint": dict(by_endpoint.most_common(30)),
            "by_status": dict(by_status),
            "model_calls_by_model": dict(by_model),
            "model_call_median_ms": durations[len(durations) // 2] if durations else None,
            "model_call_p90_ms": durations[int(len(durations) * 0.9)] if durations else None,
        }

    def _prompt_evidence(self) -> dict[str, Any]:
        """What the recorded prompts say about time and about the desktop the stack was shown."""
        assert self.layout is not None
        path = self.layout.record / records.LLM_CALLS_FILE
        now_lines: list[str] = []
        gap_lines: list[str] = []
        window_titles: Counter[str] = Counter()
        requests = 0
        with_reply = 0
        for call in records.iter_jsonl(path):
            requests += 1
            if isinstance(call.get("response"), dict):
                with_reply += 1
            # Only what was sent to the model is evidence of what the stack was
            # shown. A reply that happens to say "window_title: ..." is the
            # model talking, not the desktop.
            prompt = json.dumps(call.get("request"), ensure_ascii=False)
            for match in _PROMPT_NOW.findall(prompt):
                if match not in now_lines:
                    now_lines.append(match)
            for match in _PROMPT_GAP.findall(prompt):
                if match not in gap_lines:
                    gap_lines.append(match)
            for match in _PROMPT_WINDOW.findall(prompt):
                # As it was found, spaces at its end included: a title cut at a
                # quote ends in the space before the quote, and that space is
                # what tells it from a shorter, different title.
                window_titles[match] += 1
        # Every window title a prompt mentions has to come from the picture
        # library: one that does not would be the real machine showing through.
        known: set[str] = set()
        processes: set[str] = set()
        if self.library is not None:
            for scene in self.library.scenes:
                if scene.screen is not None:
                    known.add(scene.screen.window_title)
                    process_name = str(getattr(scene.screen, "process_name", "") or "")
                    if process_name:
                        processes.add(process_name.lower())
        foreign = sorted(title for title in window_titles if not title_is_from(title, known, processes))
        return {
            "requests_recorded": requests,
            "requests_with_reply_recorded": with_reply,
            "current_time_lines": now_lines[:3] + now_lines[-3:] if len(now_lines) > 6 else now_lines,
            "distinct_current_time_lines": len(now_lines),
            "chat_gap_lines": gap_lines[:12],
            "window_titles_in_prompts": dict(window_titles.most_common(40)),
            "window_titles_not_from_library": foreign,
        }

    def _memory_evidence(self) -> dict[str, Any]:
        assert self.layout is not None
        character_dir = self.layout.root / "memory" / self.config.neko.character_name
        files = {}
        if character_dir.is_dir():
            for item in sorted(character_dir.iterdir()):
                if item.is_file():
                    files[item.name] = item.stat().st_size
        stamps: list[str] = []
        facts_path = character_dir / "facts.json"
        if facts_path.exists():
            try:
                data = json.loads(facts_path.read_bytes().decode("utf-8"))
            except ValueError:
                data = []
            rows = data if isinstance(data, list) else data.get("facts", []) if isinstance(data, dict) else []
            stamps = sorted(str(row.get("created_at")) for row in rows if isinstance(row, dict) and row.get("created_at"))
        return {
            "character_dir_files": files,
            "facts_count": len(stamps),
            "facts_created_at_first": stamps[0] if stamps else None,
            "facts_created_at_last": stamps[-1] if stamps else None,
            "counts": snapshots.collection_counts(snapshots.memory_index(character_dir)),
        }

    def _summarize(self, **parts: Any) -> dict[str, Any]:
        assert self.layout is not None and self.ledger is not None and self.recorder is not None
        config = self.config
        simuser_rows = self.recorder.read_stream("simuser_calls")
        simuser = {
            "calls": len(simuser_rows),
            "failed_calls": sum(1 for row in simuser_rows if not row.get("ok")),
            **{
                key: sum(int(row.get(key) or 0) for row in simuser_rows)
                for key in (
                    "prompt_tokens", "completion_tokens", "cached_tokens", "cache_write_tokens", "reasoning_tokens",
                    "total_tokens",
                )
            },
            "model": self.simuser.model.model if self.simuser else "",
            **her_side_summary(
                simuser_rows, self.recorder.read_stream(MOMENTS_STREAM), self.recorder.read_stream("conversation"),
                planned_turns=round(sum(session.yardstick for session in self.plan)),
            ),
            "writing": self._writing_note() if self.simuser else None,
            # What the page's features did, as their record counts it (see tests/nekobox/frontend/features.py).
            "features": {
                key.split(":", 1)[1]: count for key, count in sorted(self._counts.items()) if key.startswith("feature:")
            },
            "presses": self._counts["simuser_tool:press"],
            "spent_usd": round(self._simuser_usd, 4),
            "budget_usd": round(self._simuser_budget_usd, 2),
            "context_items": len(self.simuser.context) if self.simuser else 0,
        }
        token_usage = parts["token_usage"] or {}
        neko_tokens: dict[str, Any] = {"by_model": {}, "by_call_type": {}, "prompt_tokens": 0, "completion_tokens": 0, "calls": 0}
        for day in (token_usage.get("daily_stats") or {}).values():
            neko_tokens["prompt_tokens"] += int(day.get("total_prompt_tokens", 0))
            neko_tokens["completion_tokens"] += int(day.get("total_completion_tokens", 0))
            neko_tokens["calls"] += int(day.get("call_count", 0))
            for group in ("by_model", "by_call_type"):
                for name, row in (day.get(group) or {}).items():
                    target = neko_tokens[group].setdefault(name, {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0})
                    target["calls"] += int(row.get("call_count", 0))
                    target["prompt_tokens"] += int(row.get("prompt_tokens", 0))
                    target["completion_tokens"] += int(row.get("completion_tokens", 0))
        resolved = sorted(self._net_resolved().items())
        loopback = self._loopback_connections()
        wake_log = self._wake_log()
        log_dir = self.layout.root / "logs"
        return {
            "name": config.name,
            "run_dir": str(self.run_dir),
            "failure": parts["failure"],
            "stopped_on_request": self._stop_requested,
            "stack_left_running": bool(self._stack_not_stopped),
            "child_exit_code": parts["exit_code"],
            "warnings": self._warnings,
            "sim_start": config.start.isoformat(timespec="seconds"),
            "sim_end": self.sim_now().isoformat(timespec="seconds"),
            "days": config.days,
            "days_done": self._day_done,
            "days_snapshotted": len(snapshots.list_days(self.run_dir)),
            "free_route": config.neko.free_route,
            "content_region": config.neko.content_region,
            "real_seconds": self._real_seconds(),
            "real_seconds_by_part": {
                "fast_forward": round(self._advance_totals["real_ms"] / 1000.0, 1),
                "proactive_requests": round(self._counts["proactive_real_ms"] / 1000.0, 1),
                "starting_the_application": round(self._counts["boot_real_ms"] / 1000.0, 1),
                "snapshots": round(self._counts["snapshot_real_ms"] / 1000.0, 1),
                "waiting_on_limits_and_retries": round(self._counts["wait_real_ms"] / 1000.0, 1),
                "simulated_user_calls": round(sum(int(row.get("duration_ms") or 0) for row in simuser_rows) / 1000.0, 1),
            },
            "plan": self._plan_summary(),
            # Simulated hours with the stack running and its lid open: what the background loops had to work in.
            "awake_sim_hours": round(
                (self._counts["awake_sim_seconds"] + (self.sim_epoch() - self._awake_from if self._awake_from is not None else 0.0))
                / 3600.0, 1,
            ),
            "counts": dict(self._counts),
            "fast_forward": {
                "calls": self._advance_totals["calls"],
                "steps": self._advance_totals["steps"],
                "jumped_sim_seconds": self._advance_totals["jumped_seconds"],
                "real_seconds": round(self._advance_totals["real_ms"] / 1000.0, 1),
            },
            "simuser": simuser,
            "neko_tokens": neko_tokens,
            "neko_calls": self._neko_call_stats(),
            "child_totals": {
                name: count for name, count in self._child_totals().items()
                if not name.startswith((LOCAL_CALLS_PREFIX, LOCAL_FAILED_PREFIX))
            },
            "local_calls_by_port": self._local_calls_by_port(),
            "ledger": self.ledger.summary(),
            "by_day": records.daily_table(self.run_dir, start=config.start, days=config.days),
            "loops": loops.loop_report(wake_log, log_dir),
            "loops_by_day": records.loop_activity_by_day(self.run_dir, start=config.start),
            "wake_origins": loops.summarize_wakes(wake_log),
            "prompt_evidence": self._prompt_evidence(),
            "memory_evidence": self._memory_evidence(),
            "pictures": self.library.summary() if self.library is not None else None,
            "speech": {
                "tts_models_in_token_usage": sorted(name for name in neko_tokens["by_model"] if name.startswith("tts:")),
                "log_lines": {name: len(stamps) for name, stamps in loops.scan_logs(log_dir, {"tts": loops.TTS_PATTERNS}).items()},
            },
            "hosts_resolved": [f"{host} x{count}" for host, count in resolved],
            "loopback_connections": dict(sorted(loopback.items())),
            "connections_to_real_application_ports": {
                address: count for address, count in sorted(loopback.items())
                if address.rsplit(":", 1)[-1].isdigit() and int(address.rsplit(":", 1)[-1]) in _REAL_APPLICATION_PORTS
            },
            "real_data": parts["real_data"],
        }


__all__ = [
    "Engine", "EngineError", "StopRequested", "TurnOutcome", "her_side_summary", "plan_fingerprint", "preflight",
    "simuser_budget_usd", "title_is_from",
]
