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

   - a **session**: fast-forward to its start, open the page, exchange turns
     (the simulated user writes each message with one model call and may
     attach a picture; reading and typing time are spent by moving the
     simulated clock), linger with the proactive timer running and her
     screen visible to it, close the page;
   - the **application closed**: the stack is stopped (in order, or killed)
     and started again later in simulated time, on the same data;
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
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from tests.nekobox import filelock, keys, loops, paths, probes, realroot, records, runctl, snapshots
from tests.nekobox.config import CONTENT_REGIONS, FREE_ROUTES, RunConfig, parse_run_config
from tests.nekobox.frontend.headless import FrontendError, HeadlessFrontend, Turn
from tests.nekobox.frontend.proactive import MIN_SECONDS_AFTER_USER_INPUT, ProactiveTimer
from tests.nekobox.llm import LlmCallRecord, LlmError
from tests.nekobox.recorder import RunRecorder
from tests.nekobox.schedule import PlannedDowntime, PlannedSession, build_downtimes, build_schedule, summarize
from tests.nekobox.simuser.ledger import Ledger
from tests.nekobox.simuser.persona import Persona, load_persona
from tests.nekobox.simuser.simulated_user import (
    DAY_ROLLOVER_HOUR,
    WEEKDAYS,
    SimulatedUser,
    SimUserMessage,
    TurnContext,
    logical_day,
)
from tests.nekobox.stack import LOCAL_CALLS_PREFIX, LOCAL_FAILED_PREFIX
from tests.nekobox.stack import process as stack_process
from tests.nekobox.stack import provision
from tests.nekobox.visuals.library import Library, Picture, Scene

SESSION_KIND_LABEL = {"morning": "早上", "noon": "中午", "evening": "晚上", "late_night": "深夜"}
MAX_EXTRA_TURNS = 4
MAX_PROACTIVE_REPLY_TURNS = 3
MAX_CONSECUTIVE_SESSION_FAILURES = 2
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
CHECKPOINT_VERSION = 1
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
    """What became of one exchange."""

    message: SimUserMessage | None = None
    #: The message reached the stack (it is in the conversation whatever followed).
    sent: bool = False
    replied: bool = False
    #: The provider answered with a rate limit or a quota error.
    limited: bool = False
    reason: str = ""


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
        self.dialogue: list[dict[str, Any]] = []
        self._shift = 0.0
        #: Simulated time while the stack is stopped: nothing moves it but the orchestrator.
        self._frozen_sim: float | None = None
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
        #: Probe turns: the days that have them, the questions chosen and not yet asked, and what
        #: was asked. The last two are read back from the conversation when a run is resumed.
        self._probe_days = set(probes.probe_days(
            enabled=config.probes.enabled, days=config.probes.days, every_days=config.probes.every_days,
            first_day=config.probes.first_day, run_days=config.days,
        ))
        self._probe_backlog: list[dict[str, Any]] = []
        self._probe_days_chosen: set[int] = set()
        self._probes_asked: set[str] = set()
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
            raw = {key: value for key, value in raw.items() if key not in ("simuser_model", "source_path")}
        return cls(parse_run_config(raw, source_path=str(path)), run_dir=run_dir, log=log, resume=True)

    # ------------------------------------------------------------------- clock

    @property
    def stack_up(self) -> bool:
        return self._frozen_sim is None

    def sim_epoch(self) -> float:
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

    async def _advance(self, *, to: dt.datetime | None = None, by: float | None = None, why: str) -> None:
        """Fast-forward simulated time, retrying while the child keeps making progress."""
        assert self.stack is not None and self.recorder is not None
        if by is not None and by <= 0:
            return
        if not self.stack_up:
            raise EngineError(f"cannot fast-forward ({why}) while the application is closed")
        target = to.timestamp() if to is not None else self.sim_epoch() + float(by or 0.0)
        stalled = 0
        while target - self.sim_epoch() > 0.05:
            result = await self.stack.advance(
                to_epoch=target, max_real_seconds=self.config.speed.advance_max_real_seconds
            )
            self._note_clock(result["clock"])
            stats = result["stats"]
            self.recorder.append(
                "advances",
                {
                    "why": why,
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

    def _say(self, *, role: str, kind: str, text: str, session: PlannedSession, moment: dt.datetime, **extra: Any) -> None:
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
        item = {"role": role, "text": text, "session_id": session.session_id, "sim_label": label}
        if extra.get("image_caption"):
            item["image"] = extra["image_caption"]
            item["image_count"] = len(extra.get("images") or [None])
        self.dialogue.append(item)

    def _on_simuser_call(self, record: LlmCallRecord) -> None:
        assert self.recorder is not None
        self.recorder.append("simuser_calls", {"sim_time": self.sim_now().isoformat(timespec="seconds"), **record.to_dict()})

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
        config = self.config
        sessions = build_schedule(
            config.routine,
            run_start=config.start,
            days=config.days,
            seed=config.seed,
            close_linger_seconds=config.proactive.linger_seconds,
            walk_away_linger_seconds=config.routine.walk_away_linger_seconds,
        )
        self.downtimes, self.plan = build_downtimes(
            config.app_closed, sessions, run_start=config.start, days=config.days, seed=config.seed
        )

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
            self.recorder.write_json("run_config.json", {**config.to_record(), "simuser_model": model.summary()})
        assert self.recorder is not None and self.ledger is not None
        self.simuser = SimulatedUser(
            self.persona, self.ledger, model, extra_body=config.simuser.extra_body, on_call=self._on_simuser_call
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
        for row in self.recorder.read_stream("conversation"):
            item = {"role": row["role"], "text": row["text"], "session_id": row["session_id"], "sim_label": row.get("sim_label", "")}
            if row.get("image_caption"):
                item["image"] = row["image_caption"]
                item["image_count"] = len(row.get("images") or [None])
            self.dialogue.append(item)
            asked = row.get("probe")
            if isinstance(asked, dict):
                # A day whose questions were chosen is not chosen for again; what was not asked by the
                # end of that day is not asked later.
                self._probes_asked.add(str(asked.get("fact_id") or ""))
                self._probe_days_chosen.add(int(asked.get("for_day") or 0))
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

    def _checkpoint(self, day: int) -> dict[str, Any]:
        assert self.layout is not None and self.stack is not None
        state = self.rng.getstate()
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
        }

    # ------------------------------------------------- the application, on and off

    async def _start_stack(self, at: dt.datetime, *, why: str) -> None:
        """Start the stack with simulated time at ``at``."""
        assert self.stack is not None
        self.stack.call_seq_base = self._call_seq_seen
        started = time.monotonic()
        state = await self.stack.start(start_iso=at.isoformat(timespec="seconds"))
        self._frozen_sim = None
        self._down_until = None
        self._down_kind = ""
        self._note_clock(state["clock"])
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

    async def _stop_stack(self, *, kind: str, killed: bool, until: dt.datetime | None) -> None:
        """Stop the stack: in order, or killed. Simulated time stands still until it is started again."""
        assert self.stack is not None
        exit_code: int | None
        if killed:
            try:
                await self._collect_from_child()
                await self._read_child_audit()
            except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError) as exc:
                self._event("collect_failed", error=f"{type(exc).__name__}: {exc}"[:300])
            frozen_at = self.sim_epoch()
            exit_code = await self.stack.kill()
        else:
            try:
                await self.stack.wait_quiet(SETTLE_SECONDS)
                await self._collect_from_child()
                await self._read_child_audit()
            except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError) as exc:
                self._event("collect_failed", error=f"{type(exc).__name__}: {exc}"[:300])
            frozen_at = self.sim_epoch()
            exit_code = await self.stack.stop(reason=f"nekobox:{kind}")
        self._boot_is_over()
        self._frozen_sim = frozen_at
        self._down_until = until
        self._down_kind = kind
        self._counts[f"app_closed:{kind}"] += 1
        self._event(
            "app_stopped", kind=kind, killed=killed, exit_code=exit_code, boot=self.stack.boot,
            until=until.isoformat(timespec="seconds") if until else None,
        )
        self.log(
            f"[nekobox] application {'killed' if killed else 'closed'} ({kind}) at "
            f"{self.sim_now().strftime('%m-%d %H:%M')}" + (f", back at {until.strftime('%m-%d %H:%M')}" if until else "")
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
        """Bring the run to ``target``, handling on the way every day that ends and every reopening that is due."""
        while True:
            due: list[tuple[dt.datetime, int, str]] = []
            if self._day_done < self.config.days:
                boundary = self.day_end(self._day_done + 1)
                if boundary <= target:
                    due.append((boundary, 0, "day_end"))
            if not self.stack_up and self._down_until is not None and self._down_until <= target:
                due.append((self._down_until, 1, "reopen"))
            if not due:
                break
            moment, _order, what = min(due)
            await self._control_point(what)
            if what == "reopen":
                await self._start_stack(max(moment, self.sim_now()), why=f"reopened after {self._down_kind}")
                continue
            if self.stack_up:
                if moment > self.sim_now():
                    await self._advance(to=moment, why="until_day_end")
            else:
                self._frozen_sim = max(self.sim_epoch(), moment.timestamp())
            await self._end_of_day(self._day_done + 1)
        if self.stack_up:
            if target > self.sim_now():
                await self._advance(to=target, why=why)
        else:
            self._frozen_sim = max(self.sim_epoch(), target.timestamp())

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

    async def _open_page(self, session: PlannedSession) -> None:
        assert self.front is not None and self.stack is not None
        if self.front.connected:
            return
        self.front.vision_enabled = bool(self.config.proactive.vision and self.library is not None)
        await self.front.open()
        self._event("page_opened", session_id=session.session_id)
        await self._show_screen(session, attended=True, touch=True)
        if not self.config.greeting:
            return
        await self.front.greeting_check()
        await asyncio.sleep(0.5)
        await self.stack.wait_quiet(45.0)
        deadline = time.monotonic() + 30.0
        while self.front.turn_in_progress and time.monotonic() < deadline:
            await asyncio.sleep(0.2)
        for turn in self.front.take_unsolicited():
            self._record_unsolicited(turn, session, kind="greeting")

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
        if turn.request_id:
            # The answer to an earlier user message that had already been given
            # up on. It was said, and it is on the screen, so it belongs in the
            # conversation -- but as what it is, not as proactive chat.
            self._say(
                role="assistant", kind="late_reply", text=turn.text, session=session, moment=self.sim_now(),
                request_id=turn.request_id, statuses=turn.statuses, end_marker=turn.end_marker, **extra,
            )
            return False
        self._say(
            role="assistant", kind=kind, text=turn.text, session=session, moment=self.sim_now(),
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

    def _next_probe(self, session: PlannedSession, exchanges: int) -> dict[str, Any] | None:
        """The question to ask in the turn that is about to happen, when this is the moment for one."""
        assert self.ledger is not None
        day = logical_day(self.sim_now(), self.config.start)
        settings = self.config.probes
        if day in self._probe_days and day not in self._probe_days_chosen:
            self._probe_days_chosen.add(day)
            chosen = probes.select(
                self.ledger.current_truth(), day=day, per_day=settings.per_day, min_age_days=settings.min_age_days,
                asked=self._probes_asked, seed=self.config.seed,
            )
            self._probe_backlog.extend(chosen)
            self._event("probes_chosen", day=day, session_id=session.session_id, facts=[item["fact_id"] for item in chosen])
        stale = [item for item in self._probe_backlog if item["for_day"] != day]
        if stale:
            self._event("probes_dropped", facts=[item["fact_id"] for item in stale], why="their day is over")
            self._probe_backlog = [item for item in self._probe_backlog if item["for_day"] == day]
        if not self._probe_backlog or exchanges < settings.after_exchange:
            return None
        # What she has taken back since the questions were chosen is no question any more: its
        # text would be the expected answer, and the answer would be scored against what no longer holds.
        taken_back = {row["fact_id"] for row in self.ledger.current_truth() if row.get("superseded_by")}
        outdated = [item for item in self._probe_backlog if item["fact_id"] in taken_back]
        if outdated:
            self._event("probes_dropped", facts=[item["fact_id"] for item in outdated], why="taken back since they were chosen")
            self._probe_backlog = [item for item in self._probe_backlog if item["fact_id"] not in taken_back]
        return self._probe_backlog[0] if self._probe_backlog else None

    async def _user_turn(
        self, session: PlannedSession, *, turn_index: int, planned_turns: int, trigger: str,
        probe: dict[str, Any] | None = None,
    ) -> TurnOutcome:
        """One exchange: the simulated user writes, NEKO answers. With ``probe``, she asks about that fact."""
        assert self.front is not None and self.simuser is not None and self.stack is not None and self.ledger is not None
        speed = self.config.speed
        moment = self.sim_now()
        context = TurnContext(
            session_id=session.session_id,
            session_kind=session.kind,
            sim_now=moment,
            sim_day=logical_day(moment, self.config.start),
            turn_index=turn_index,
            planned_turns=planned_turns,
            character_name=self.config.neko.character_name,
            trigger=trigger,
            probe=probe,
        )
        generation_started = time.monotonic()
        try:
            message = await self.simuser.next_message(context, self.dialogue, pictures=self._pictures_on_hand())
        except LlmError as exc:
            self._event("simuser_failed", session_id=session.session_id, error=str(exc)[:300])
            self._counts["simuser_failures"] += 1
            return TurnOutcome(reason="simuser_failed")
        if probe is not None:
            message.end_session = False  # a question is not a goodbye, whatever the model put there
            # Nor does it tell anything, whatever the model listed: a fact listed here would send
            # its picture along with the question (and the answer with it) and go into the ledger
            # as said once more.
            message.revealed = []
            message.improvised = []
        # Typing takes simulated time; the real seconds the model took are part of it.
        typing = min(max(len(message.text) * speed.type_seconds_per_char, speed.type_seconds_bounds[0]), speed.type_seconds_bounds[1])
        await self._advance(by=typing - (time.monotonic() - generation_started), why="typing")
        sent_at = self.sim_now()
        context.sim_now = sent_at
        context.sim_day = logical_day(sent_at, self.config.start)
        pictures = self._pictures_for(message)
        limited_before = await self._rate_limited_total()
        try:
            if pictures:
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
        written = self.simuser.record(message, context)
        image_fields: dict[str, Any] = {}
        for picture in pictures:
            self.ledger.record_image(
                image_id=picture.scene.id, caption=picture.scene.caption, depicts=list(picture.depicts),
                depicts_source=picture.depicts_source,
                facts=[fact for fact in picture.scene.facts if fact in message.revealed],
                sim_time=sent_at, sim_day=context.sim_day, session_id=session.session_id,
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
            turn_index=turn_index, revealed=message.revealed, improvised=message.improvised,
            ledger_entries=written, end_session=message.end_session, parse_error=message.parse_error,
            unknown_fact_ids=message.unknown_fact_ids, trigger=trigger,
            request_id=getattr(pending, "request_id", None), **image_fields,
            **({"probe": dict(probe)} if probe is not None else {}),
        )
        if probe is not None:
            # Asked, whatever comes back: the question is in the product's history now.
            self._probes_asked.add(probe["fact_id"])
            self._probe_backlog = [item for item in self._probe_backlog if item["fact_id"] != probe["fact_id"]]
            self._counts["probes_asked"] += 1
        # Only now anything that waits: an interruption during it finds the message on record.
        await self._set_desktop(self._screen_scene, attended=True, touch=True)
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
            return TurnOutcome(message=message, sent=True, limited=limited, reason=reason[:200])
        self._say(
            role="assistant", kind="reply", text=reply.text, session=session, moment=self.sim_now(),
            turn_index=turn_index, real_seconds=round(reply.real_seconds, 2),
            first_text_real_seconds=reply.first_text_real_seconds, bubbles=reply.bubbles,
            discarded=reply.discarded, statuses=reply.statuses,
        )
        # The page asks for an expression after every reply.
        emotion = await self.front.analyze_emotion(reply.text)
        if emotion.get("status") != 200:
            self._event("emotion_failed", session_id=session.session_id, result=emotion)
        reading = min(max(len(reply.text) * speed.read_seconds_per_char, speed.read_seconds_bounds[0]), speed.read_seconds_bounds[1])
        await self._advance(by=reading, why="reading")
        return TurnOutcome(message=message, sent=True, replied=True)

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

    async def _converse(
        self, session: PlannedSession, *, planned_turns: int, first_trigger: str, hard_cap: int,
        crash: PlannedDowntime | None = None,
    ) -> bool:
        """Exchange turns until the simulated user leaves. Returns False when it broke down.

        A turn that gets no answer is not sent again as it was: the message is
        with the stack (the product keeps it in its history), so the simulated
        user is told that nothing came back and writes whatever she writes
        next. After a rate-limit or quota answer the run first waits, in real
        time, for as long as the configuration says.
        """
        assert self.front is not None
        resilience = self.config.resilience
        trigger = first_trigger
        failures = 0
        limited_waits = 0
        turn_index = 0
        exchanges = 0
        unanswered = 0
        probe_turns = 0
        while turn_index < hard_cap:
            await self._control_point(f"session {session.session_id}")
            turn_index += 1
            # A message that got nothing back was not an exchange: it does not
            # use up one of the turns she meant to have.
            probe = self._next_probe(session, exchanges)
            outcome = await self._user_turn(
                session, turn_index=turn_index, planned_turns=planned_turns + unanswered + probe_turns, trigger=trigger,
                probe=probe,
            )
            if probe is not None and outcome.replied:
                # A question is on top of what she meant to say: it uses up none of her turns. One
                # that got no answer is made up for below, like any message that got none.
                probe_turns += 1
                hard_cap += 1
            if not outcome.replied:
                unanswered += 1
                if outcome.limited:
                    limited_waits += 1
                    if limited_waits > resilience.rate_limit_attempts:
                        self._event("session_gave_up", session_id=session.session_id, why="rate limited too often")
                        return False
                    waits = resilience.rate_limit_waits
                    await self._wait_real(waits[min(limited_waits, len(waits)) - 1], why="rate_limit", session=session)
                else:
                    failures += 1
                    if failures > len(resilience.no_reply_waits):
                        self._event("session_gave_up", session_id=session.session_id, why=outcome.reason)
                        return False
                    await self._wait_real(resilience.no_reply_waits[failures - 1], why="no_reply", session=session)
                if not self.front.connected and not await self._reopen_after_drop(session):
                    # The socket went with the failure and the page could not
                    # reconnect: this session is over, the run is not.
                    return False
                # She saw that nothing came back; what she does about it is hers.
                if outcome.sent:
                    trigger = "no_reply"
                hard_cap += 1
                continue
            failures = 0
            limited_waits = 0
            exchanges += 1
            trigger = "chat"
            assert outcome.message is not None
            if outcome.message.end_session:
                break
            if crash is not None and exchanges == crash.after_turn:
                if not await self._crash_and_reopen(session, crash):
                    return False
                crash = None
                trigger = "crash_reopen"
        return True

    async def _reopen_page(self, session: PlannedSession, *, after: str) -> bool:
        """Open the page again in the middle of a session. Returns False when it would not open.

        The stack this happens against has just dropped a socket or been
        started anew, which is when opening is most likely to fail. A failure
        ends this session like a failure of its first opening does; it is not
        a reason to give up the days that are left.
        """
        self._page_opening = True
        try:
            await self._open_page(session)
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
        assert self.front is not None
        leftover = await self.front.close() or []
        for turn in leftover:
            self._record_unsolicited(turn, session, kind="proactive", taken_at="drop")
        self._event("page_reconnecting", session_id=session.session_id)
        return await self._reopen_page(session, after="drop")

    async def _crash_and_reopen(self, session: PlannedSession, crash: PlannedDowntime) -> bool:
        """The application dies in the middle of a session and she opens it again a few minutes later."""
        assert self.front is not None
        self._event("app_crash", session_id=session.session_id, downtime=crash.to_dict())
        await self._stop_stack(kind="crash", killed=True, until=None)
        leftover = await self.front.close() or []
        for turn in leftover:
            self._record_unsolicited(turn, session, kind="proactive", taken_at="crash")
        self._event(
            "page_closed", session_id=session.session_id, ending="app_crash", ok=True, closed_by="server",
            server_close=self.front.closed_by_server,
        )
        reopen_at = self.sim_now() + dt.timedelta(seconds=crash.downtime_seconds)
        await self._start_stack(reopen_at, why="reopened after crash")
        return await self._reopen_page(session, after="crash")

    async def _linger(self, session: PlannedSession) -> None:
        """The window stays open with the user idle; the proactive timer runs."""
        assert self.front is not None and self.stack is not None
        proactive = self.config.proactive
        end_epoch = self.sim_epoch() + session.linger_seconds
        # Someone who walked away is not at the machine; someone who stays is using it.
        attended = session.ending != "walk_away"
        await self._show_screen(session, attended=attended)
        timer = ProactiveTimer(
            proactive.base_interval_seconds, self.rng, stop_when_unanswered=proactive.stop_when_unanswered
        )
        requests = 0
        cap = proactive.max_requests_per_linger
        def stopped_at(when: float) -> bool:
            # Nobody answered for long enough: the sandbox sends nothing more until she writes.
            if not timer.stop_due(when):
                return False
            self._event("proactive_stopped", session_id=session.session_id, unanswered=timer.unanswered)
            return True

        while True:
            delay = timer.next_delay()
            earliest = self._last_user_message_epoch + MIN_SECONDS_AFTER_USER_INPUT
            fire_at = max(self.sim_epoch() + delay, earliest)
            # Before the window's end and the sandbox cap: a stop that already happened is recorded.
            if stopped_at(fire_at):
                break
            if not proactive.enabled or (cap and requests >= cap) or fire_at >= end_epoch:
                break
            await self._control_point(f"lingering in {session.session_id}")
            await self._advance(to=dt.datetime.fromtimestamp(fire_at), why="proactive_timer")
            if self.sim_epoch() >= end_epoch:
                # Simulated time went on while the run was paused, and the window's
                # time is up: the request that was due belongs to no window any more.
                break
            if not self.front.connected:
                self._event("page_lost_during_linger", session_id=session.session_id, closed=self.front.closed_by_server)
                return
            await self._show_screen(session, attended=attended)
            if stopped_at(self.sim_epoch()):
                # A pause, or the screen being set up, took the firing past the line.
                break
            request_started = time.monotonic()
            result = await self.front.proactive_chat(
                enabled_modes=list(proactive.enabled_modes), base_interval_seconds=proactive.base_interval_seconds,
                now=self.sim_epoch(),
            )
            request_seconds = time.monotonic() - request_started
            self._counts["proactive_real_ms"] += int(request_seconds * 1000)
            requests += 1
            body = result.get("body") if isinstance(result.get("body"), dict) else {}
            action = str(body.get("action") or "")
            reason = str(body.get("reason_code") or "")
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
            delivered = any(recorded)
            # Someone who walked away is not looking at the screen: nothing is answered.
            answers = session.ending != "walk_away" and self.rng.random() < proactive.reply_probability
            if delivered and answers and self.sim_epoch() < end_epoch:
                reading = min(self.rng.uniform(5.0, 40.0), max(0.0, end_epoch - self.sim_epoch()))
                await self._advance(by=reading, why="noticing_proactive")
                last_message = self._last_user_message_epoch
                answered = await self._converse(
                    session,
                    planned_turns=self.rng.randint(1, MAX_PROACTIVE_REPLY_TURNS),
                    first_trigger="proactive",
                    hard_cap=MAX_PROACTIVE_REPLY_TURNS + 1,
                )
                if not answered and not self.front.connected:
                    # The page went and would not come back: nothing is left to linger in.
                    self._event("page_lost_during_linger", session_id=session.session_id, closed=self.front.closed_by_server)
                    return
                if self._last_user_message_epoch != last_message:
                    # Only a message she really sent resets the page's timer.
                    timer.reset()
        if self.sim_epoch() < end_epoch:
            await self._advance(to=dt.datetime.fromtimestamp(end_epoch), why=f"linger_{session.ending}")

    async def _run_session(self, session: PlannedSession) -> bool:
        assert self.front is not None and self.stack is not None
        await self._reach(session.start, why="until_session")
        if not self.stack_up:
            # The plan never puts a session inside a closure; one that ran late can.
            await self._start_stack(self.sim_now(), why=f"reopened for {session.session_id}")
        await self._control_point(f"before {session.session_id}")
        self._current_session = session.session_id
        self.log(
            f"[nekobox] {self.sim_now().strftime('%m-%d %H:%M')} session {session.session_id} "
            f"(~{session.planned_turns} turns, ends by {session.ending})"
        )
        self._event("session_start", session=session.to_dict())
        was_open = self.front.connected
        self._page_session = session
        self._page_opening = True
        try:
            await self._open_page(session)
            self._page_opening = False
        except (FrontendError, httpx.HTTPError, OSError) as exc:
            self._event("open_failed", session_id=session.session_id, error=f"{type(exc).__name__}: {exc}"[:300])
            # Opening can fail after the socket is up (the wait for the greeting
            # goes through the control channel). Left open, the next session
            # would take this page for its own: no greeting, no "just opened".
            # What it had pushed by then is the greeting that was asked for.
            await self._close_page(session, ok=False, ending="open_failed", unsolicited_kind="greeting")
            return False
        crash = next(
            (item for item in self.downtimes if item.kind == "crash" and item.session_id == session.session_id), None
        )
        ok = await self._converse(
            session,
            planned_turns=session.planned_turns,
            first_trigger="chat" if was_open else "open",
            hard_cap=session.planned_turns + MAX_EXTRA_TURNS,
            crash=crash,
        )
        if ok:
            await self._linger(session)
        await self._close_page(session, ok=ok, ending=session.ending)
        self._current_session = ""
        return ok

    async def _after_session(self, session: PlannedSession) -> None:
        """Close the application if the plan says it is closed after this session."""
        for downtime in self.downtimes:
            if downtime.kind == "crash" or downtime.session_id != session.session_id or not self.stack_up:
                continue
            stop_at = self.sim_now() + dt.timedelta(seconds=downtime.stop_delay_seconds)
            if downtime.until is not None and stop_at >= downtime.until:
                self._event("app_closed_skipped", downtime=downtime.to_dict(), why="the session ran past the reopening")
                continue
            # The way to the stop can cross the end of a day, and that day's
            # checkpoint already has this session behind it. It has to say
            # that the stop is still to come, or a run resumed from it would
            # leave the application running through the whole closure.
            self._pending_closure = {
                "downtime_id": downtime.downtime_id, "stop_at": stop_at.isoformat(timespec="seconds"),
            }
            await self._reach(stop_at, why="until_app_closed")
            await self._stop_stack(kind=downtime.kind, killed=downtime.killed, until=downtime.until)
            self._pending_closure = None

    async def _finish_pending_closure(self) -> None:
        """After a resume: carry out the closure that was on its way when the checkpoint was taken."""
        pending, self._pending_closure = self._pending_closure, None
        if pending is None:
            return
        downtime = next((item for item in self.downtimes if item.downtime_id == pending.get("downtime_id")), None)
        if downtime is None or not self.stack_up:
            self._event("app_closure_not_resumed", pending=pending, why="no such closure in the plan, or already closed")
            return
        stop_at = dt.datetime.fromisoformat(str(pending["stop_at"]))
        self._event("app_closure_resumed", downtime=downtime.to_dict(), stop_at=pending["stop_at"])
        if stop_at > self.sim_now():
            await self._reach(stop_at, why="until_app_closed")
        await self._stop_stack(kind=downtime.kind, killed=downtime.killed, until=downtime.until)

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
        if was_open:
            self._event(
                "page_closed", session_id=session.session_id, ending=ending, ok=ok,
                closed_by="server" if server_close else "client", server_close=server_close,
            )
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

    async def _wind_down(self) -> tuple[int | None, dict[str, Any]]:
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
                    await self._close_page(stopped_in, ok=False, ending="run_stopped", unsolicited_kind=stopped_kind)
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
                exit_code, token_usage = await self._wind_down()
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
                for key in ("prompt_tokens", "completion_tokens", "cached_tokens", "reasoning_tokens", "total_tokens")
            },
            "model": self.simuser.model.model if self.simuser else "",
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


__all__ = ["Engine", "EngineError", "StopRequested", "TurnOutcome", "plan_fingerprint", "preflight", "title_is_from"]
