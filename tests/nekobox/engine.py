"""The orchestrator: runs one nekobox run from its configuration to its summary.

One process, the parent. It never imports a product module; everything it
knows about the stack under test comes through the websocket and HTTP
surface of the real main server and through the control channel of the child.

The life of a run:

1. Arm the real-data write guard and list the real data directories.
2. Load the persona, resolve the simulated user's model, build the session
   plan, lay out the run directory.
3. Start the stack; simulated time begins at the configured start.
4. For each planned session: fast-forward to its start, open the page,
   exchange turns (the simulated user writes each message with one model
   call; reading and typing time are spent by moving the simulated clock),
   linger with the proactive timer running, close the page.
5. Fast-forward to the end of the last simulated day, collect what the child
   observed, stop the stack, check the real data directories again, and write
   ``record/summary.json``.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import importlib.util
import json
import random
import re
import time
from collections import Counter
from pathlib import Path
from typing import Any

import httpx

from tests.nekobox import keys, loops, paths, realroot
from tests.nekobox.config import RunConfig
from tests.nekobox.frontend.headless import FrontendError, HeadlessFrontend, Turn
from tests.nekobox.frontend.proactive import MIN_SECONDS_AFTER_USER_INPUT, ProactiveTimer
from tests.nekobox.llm import LlmCallRecord, LlmError
from tests.nekobox.recorder import RunRecorder
from tests.nekobox.schedule import PlannedSession, build_schedule, summarize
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
from tests.nekobox.stack import process as stack_process
from tests.nekobox.stack import provision

SESSION_KIND_LABEL = {"morning": "早上", "noon": "中午", "evening": "晚上", "late_night": "深夜"}
MAX_EXTRA_TURNS = 4
MAX_PROACTIVE_REPLY_TURNS = 3
MAX_CONSECUTIVE_SESSION_FAILURES = 2
#: How long (real seconds) a run that stopped inside a session lets the stack
#: settle after its window is closed, before the last figures are taken.
WIND_DOWN_QUIET_SECONDS = 30.0
EMBEDDING_MODEL_FILE = Path("data") / "embedding_models" / "local-text-retrieval-v1" / "onnx" / "model_quantized.onnx"

_PROMPT_NOW = re.compile(r"现在时间是[^。\\\"]{0,80}")
_PROMPT_GAP = re.compile(r"距离上次[^。\\\"]{0,80}")


class EngineError(RuntimeError):
    """The run cannot continue."""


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


class Engine:
    def __init__(self, config: RunConfig, *, run_dir: Path | None = None, log=print) -> None:
        self.config = config
        self.log = log
        self.persona = load_persona(config.persona)
        self.rng = random.Random(config.seed)
        self.run_dir = run_dir or provision.new_run_dir(config.name)
        self.layout: provision.RunPaths | None = None
        self.recorder: RunRecorder | None = None
        self.stack: stack_process.StackProcess | None = None
        self.front: HeadlessFrontend | None = None
        self.ledger: Ledger | None = None
        self.simuser: SimulatedUser | None = None
        self.plan: list[PlannedSession] = []
        self.dialogue: list[dict[str, Any]] = []
        self._shift = 0.0
        self._conversation_seq = 0
        #: The session whose window is open right now, if any, and whether that
        #: window is still loading (what it pushes then is the greeting).
        self._page_session: PlannedSession | None = None
        self._page_opening = False
        #: The Ctrl-C that ended this run, if one did; raised again once the summary is written.
        self._interrupted: BaseException | None = None
        self._neko_call_cursor = 0
        self._wake_cursor = 0
        self._wake_log: dict[str, Any] = {"origins": [], "wakes": []}
        self._simuser_calls: list[LlmCallRecord] = []
        self._advance_totals: Counter[str] = Counter()
        self._counts: Counter[str] = Counter()
        self._last_user_message_epoch = 0.0
        self._warnings: list[str] = []
        self._started_real = 0.0

    # ------------------------------------------------------------------- clock

    def sim_epoch(self) -> float:
        return time.time() + self._shift

    def sim_now(self) -> dt.datetime:
        return dt.datetime.fromtimestamp(self.sim_epoch())

    def _note_clock(self, clock: dict[str, Any]) -> None:
        self._shift = float(clock["sim_epoch"]) - float(clock["real_epoch"])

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
        self.recorder.append(
            "conversation",
            {
                "seq": self._conversation_seq,
                "sim_time": moment.isoformat(timespec="seconds"),
                "sim_day": logical_day(moment, self.config.start),
                "session_id": session.session_id,
                "role": role,
                "kind": kind,
                "text": text,
                **extra,
            },
        )
        self.dialogue.append(
            {"role": role, "text": text, "session_id": session.session_id, "sim_label": self._label(moment, session)}
        )

    def _on_simuser_call(self, record: LlmCallRecord) -> None:
        assert self.recorder is not None
        self._simuser_calls.append(record)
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
        for call in calls:
            self.recorder.append("neko_calls", call)
        self._neko_call_cursor = next_call_cursor
        wakes = await self.stack.wakes(self._wake_cursor)
        origins, new_wakes, next_wake_cursor = wakes["origins"], list(wakes["wakes"]), wakes["next"]
        self._wake_log["origins"] = origins
        self._wake_log["wakes"].extend(new_wakes)
        self._wake_cursor = next_wake_cursor

    # ------------------------------------------------------------------- set-up

    def prepare(self) -> None:
        """Everything before the stack starts: checks, keys, plan, run directory."""
        config = self.config
        self._warnings = preflight(config, self.persona)
        for warning in self._warnings:
            self.log(f"[nekobox] warning: {warning}")
        model = keys.resolve_model_config(
            provider=config.simuser.provider,
            model=config.simuser.model,
            key_source=config.simuser.key_source,
            max_tokens=config.simuser.max_tokens,
            timeout=config.simuser.timeout,
        )
        self.plan = build_schedule(
            config.routine,
            run_start=config.start,
            days=config.days,
            seed=config.seed,
            close_linger_seconds=config.proactive.linger_seconds,
            walk_away_linger_seconds=config.routine.walk_away_linger_seconds,
        )
        paths.ensure_data_dirs()
        self.layout = provision.provision(
            self.run_dir,
            core_api=config.neko.core_api,
            assist_api=config.neko.assist_api,
            character_name=config.neko.character_name,
            language=config.neko.language,
            user_profile=self.persona.profile,
            core_config_overrides=config.neko.core_config_overrides,
        )
        self.recorder = RunRecorder(self.layout.record)
        self.ledger = Ledger(self.persona, path=self.recorder.path("ledger.jsonl"))
        self.simuser = SimulatedUser(
            self.persona, self.ledger, model, extra_body=config.simuser.extra_body, on_call=self._on_simuser_call
        )
        self.recorder.write_json("run_config.json", {**config.to_record(), "simuser_model": model.summary()})
        self.recorder.write_json(
            "plan.json",
            {"summary": summarize(self.plan, days=config.days), "sessions": [session.to_dict() for session in self.plan]},
        )

    # ------------------------------------------------------------------ sessions

    async def _open_page(self, session: PlannedSession) -> None:
        assert self.front is not None and self.stack is not None
        if self.front.connected:
            return
        await self.front.open()
        self._event("page_opened", session_id=session.session_id)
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

    async def _user_turn(self, session: PlannedSession, *, turn_index: int, planned_turns: int, trigger: str) -> SimUserMessage | None:
        """One exchange: the simulated user writes, NEKO answers. None when the exchange failed."""
        assert self.front is not None and self.simuser is not None and self.stack is not None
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
        )
        generation_started = time.monotonic()
        try:
            message = await self.simuser.next_message(context, self.dialogue)
        except LlmError as exc:
            self._event("simuser_failed", session_id=session.session_id, error=str(exc)[:300])
            self._counts["simuser_failures"] += 1
            return None
        # Typing takes simulated time; the real seconds the model took are part of it.
        typing = min(max(len(message.text) * speed.type_seconds_per_char, speed.type_seconds_bounds[0]), speed.type_seconds_bounds[1])
        await self._advance(by=typing - (time.monotonic() - generation_started), why="typing")
        sent_at = self.sim_now()
        context.sim_now = sent_at
        context.sim_day = logical_day(sent_at, self.config.start)
        try:
            pending = await self.front.begin_text(message.text)
        except FrontendError as exc:
            self._event("send_failed", session_id=session.session_id, error=str(exc)[:300])
            self._counts["turn_failures"] += 1
            return None
        # The message is with NEKO now. It goes into the conversation and the
        # ledger before the wait for the answer: a run cut off during that wait
        # would otherwise leave the product knowing what the record does not.
        self._last_user_message_epoch = sent_at.timestamp()
        written = self.simuser.record(message, context)
        self._say(
            role="user", kind="message", text=message.text, session=session, moment=sent_at,
            turn_index=turn_index, revealed=message.revealed, improvised=message.improvised,
            ledger_entries=written, end_session=message.end_session, parse_error=message.parse_error,
            unknown_fact_ids=message.unknown_fact_ids,
        )
        reply = await self.front.wait_reply(pending, timeout=speed.turn_timeout_real_seconds)
        for turn in self.front.take_unsolicited():
            self._record_unsolicited(turn, session, kind="proactive")
        if reply.error or not reply.text:
            self._event("reply_failed", session_id=session.session_id, turn=reply.to_dict())
            self._counts["turn_failures"] += 1
            return None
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
        return message

    async def _converse(self, session: PlannedSession, *, planned_turns: int, first_trigger: str, hard_cap: int) -> bool:
        """Exchange turns until the simulated user leaves. Returns False when it broke down."""
        trigger = first_trigger
        failures = 0
        turn_index = 0
        while turn_index < hard_cap:
            turn_index += 1
            message = await self._user_turn(session, turn_index=turn_index, planned_turns=planned_turns, trigger=trigger)
            if message is None:
                failures += 1
                if failures >= 2:
                    return False
                continue
            failures = 0
            trigger = "chat"
            if message.end_session:
                break
        return True

    async def _linger(self, session: PlannedSession) -> None:
        """The window stays open with the user idle; the proactive timer runs."""
        assert self.front is not None and self.stack is not None
        proactive = self.config.proactive
        end_epoch = self.sim_epoch() + session.linger_seconds
        timer = ProactiveTimer(proactive.base_interval_seconds, self.rng)
        requests = 0
        while True:
            delay = timer.next_delay()
            earliest = self._last_user_message_epoch + MIN_SECONDS_AFTER_USER_INPUT
            fire_at = max(self.sim_epoch() + delay, earliest)
            if not proactive.enabled or requests >= proactive.max_requests_per_linger or fire_at >= end_epoch:
                break
            await self._advance(to=dt.datetime.fromtimestamp(fire_at), why="proactive_timer")
            if not self.front.connected:
                self._event("page_lost_during_linger", session_id=session.session_id, closed=self.front.closed_by_server)
                return
            request_started = time.monotonic()
            result = await self.front.proactive_chat(
                enabled_modes=list(proactive.enabled_modes), base_interval_seconds=proactive.base_interval_seconds
            )
            request_seconds = time.monotonic() - request_started
            self._counts["proactive_real_ms"] += int(request_seconds * 1000)
            requests += 1
            body = result.get("body") if isinstance(result.get("body"), dict) else {}
            action = str(body.get("action") or "")
            reason = str(body.get("reason_code") or "")
            timer.request_sent(status=result.get("status"), reason_code=reason)
            self._counts[f"proactive:{action or result.get('status')}"] += 1
            self._event(
                "proactive_request", session_id=session.session_id, status=result.get("status"), action=action,
                reason_code=reason, level=timer.level, source_mode=body.get("source_mode"), error=result.get("error"),
                real_seconds=round(request_seconds, 2),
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
            recorded = [self._record_unsolicited(turn, session, kind="proactive") for turn in turns]
            delivered = any(recorded)
            # Someone who walked away is not looking at the screen: nothing is answered.
            answers = session.ending != "walk_away" and self.rng.random() < proactive.reply_probability
            if delivered and answers and self.sim_epoch() < end_epoch:
                reading = min(self.rng.uniform(5.0, 40.0), max(0.0, end_epoch - self.sim_epoch()))
                await self._advance(by=reading, why="noticing_proactive")
                await self._converse(
                    session,
                    planned_turns=self.rng.randint(1, MAX_PROACTIVE_REPLY_TURNS),
                    first_trigger="proactive",
                    hard_cap=MAX_PROACTIVE_REPLY_TURNS + 1,
                )
                timer.reset()
        if self.sim_epoch() < end_epoch:
            await self._advance(to=dt.datetime.fromtimestamp(end_epoch), why=f"linger_{session.ending}")

    async def _run_session(self, session: PlannedSession) -> bool:
        assert self.front is not None and self.stack is not None
        if session.start > self.sim_now():
            await self._advance(to=session.start, why="until_session")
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
        ok = await self._converse(
            session,
            planned_turns=session.planned_turns,
            first_trigger="chat" if was_open else "open",
            hard_cap=session.planned_turns + MAX_EXTRA_TURNS,
        )
        if ok:
            await self._linger(session)
        await self._close_page(session, ok=ok, ending=session.ending)
        return ok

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
            await self._collect_from_child()
        except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError) as exc:
            # A transport error or an answer of the wrong shape. Bookkeeping
            # only, and the cursors have not moved: the next close, or the end
            # of the run, picks up what this one could not fetch.
            self._event("collect_failed", session_id=session.session_id, error=f"{type(exc).__name__}: {exc}"[:300])

    # ----------------------------------------------------------------------- run

    async def _wind_down(self) -> tuple[int | None, dict[str, Any], dict[str, Any], dict[str, Any]]:
        """The end of a run: close a window still open, last figures from the child, stop the stack.

        The window comes first: closing it can make the product end the
        session and call a model once more, and that belongs in the figures
        collected after it. The page's HTTP client is closed and the stack is
        stopped whatever the steps before them do. A child left running would
        keep its ports and go on calling models with nobody recording it.
        """
        assert self.stack is not None and self.front is not None
        token_usage: dict[str, Any] = {}
        net: dict[str, Any] = {}
        child_totals: dict[str, Any] = {}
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
                    net = await self.stack.net()
                    child_totals = (await self.stack.state()).get("totals", {})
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
                        break
                    except (asyncio.CancelledError, KeyboardInterrupt) as exc:
                        self._note_interruption(exc, during="wind_down")
        return exit_code, token_usage, net, child_totals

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

    async def run(self) -> dict[str, Any]:
        guard = stack_process.arm_write_guard()
        roots = guard.roots()
        before = realroot.snapshot(roots)
        ports_before = realroot.real_app_ports_in_use()
        self.prepare()
        assert self.layout is not None and self.recorder is not None
        config = self.config
        ports = stack_process.pick_ports(config.ports.plan, config.ports.base)
        self.stack = stack_process.StackProcess(
            self.layout,
            ports,
            start_iso=config.start.isoformat(timespec="seconds"),
            language=config.neko.language,
            wake_min_delay=config.speed.wake_min_delay,
            coalesce_seconds=config.speed.coalesce_seconds,
            record_prompts=config.record.prompts,
        )
        self.front = HeadlessFrontend(
            self.stack.main_url, config.neko.character_name, language=config.neko.language, rng=self.rng
        )
        _quiet_closed_socket_noise(asyncio.get_running_loop())
        self._started_real = time.monotonic()
        failure = ""
        self._interrupted = None
        token_usage: dict[str, Any] = {}
        net: dict[str, Any] = {}
        child_totals: dict[str, Any] = {}
        try:
            self.log(f"[nekobox] run directory: {self.run_dir}")
            state = await self.stack.start()
            self._note_clock(state["clock"])
            self.log(f"[nekobox] stack ready, simulated time {state['clock']['sim_now']}, {len(self.plan)} sessions planned")
            consecutive_failures = 0
            for session in self.plan:
                ok = await self._run_session(session)
                self._counts["sessions_ok" if ok else "sessions_failed"] += 1
                consecutive_failures = 0 if ok else consecutive_failures + 1
                if consecutive_failures >= MAX_CONSECUTIVE_SESSION_FAILURES:
                    raise EngineError(f"{consecutive_failures} sessions in a row failed; stopping the run")
            run_end = config.start.replace(hour=0, minute=0, second=0, microsecond=0) + dt.timedelta(
                days=config.days, hours=DAY_ROLLOVER_HOUR
            )
            if run_end > self.sim_now():
                await self._advance(to=run_end, why="until_run_end")
            await self.stack.wait_quiet(120.0)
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
            exit_code, token_usage, net, child_totals = await self._wind_down()
        if self._interrupted is not None and not failure:
            # The sessions were all done; the Ctrl-C came while winding down.
            failure = "interrupted while winding down"
        after = realroot.snapshot(roots)
        summary = self._summarize(
            failure=failure,
            exit_code=exit_code,
            token_usage=token_usage,
            wake_log=self._wake_log,
            net=net,
            child_totals=child_totals,
            real_data=realroot.report(
                roots=roots,
                before=before,
                after=after,
                refused=guard.take_recorded(),
                real_app_ports_before=ports_before,
                real_app_ports_after=realroot.real_app_ports_in_use(),
            ),
        )
        self.recorder.write_json("wakes.json", self._wake_log)
        self.recorder.write_json("summary.json", summary)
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
        assert self.layout is not None
        path = self.layout.record / "neko_llm_requests.jsonl"
        now_lines: list[str] = []
        gap_lines: list[str] = []
        requests = 0
        if path.exists():
            with path.open(encoding="utf-8") as handle:
                for line in handle:
                    requests += 1
                    for match in _PROMPT_NOW.findall(line):
                        if match not in now_lines:
                            now_lines.append(match)
                    for match in _PROMPT_GAP.findall(line):
                        if match not in gap_lines:
                            gap_lines.append(match)
        return {
            "requests_recorded": requests,
            "current_time_lines": now_lines[:3] + now_lines[-3:] if len(now_lines) > 6 else now_lines,
            "distinct_current_time_lines": len(now_lines),
            "chat_gap_lines": gap_lines[:12],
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
        }

    def _summarize(self, **parts: Any) -> dict[str, Any]:
        assert self.layout is not None and self.ledger is not None
        config = self.config
        simuser = {
            "calls": len(self._simuser_calls),
            "failed_calls": sum(1 for record in self._simuser_calls if not record.ok),
            "prompt_tokens": sum(record.prompt_tokens for record in self._simuser_calls),
            "completion_tokens": sum(record.completion_tokens for record in self._simuser_calls),
            "cached_tokens": sum(record.cached_tokens for record in self._simuser_calls),
            "reasoning_tokens": sum(record.reasoning_tokens for record in self._simuser_calls),
            "total_tokens": sum(record.total_tokens for record in self._simuser_calls),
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
        resolved = sorted((parts["net"] or {}).get("resolved", {}).items())
        return {
            "name": config.name,
            "run_dir": str(self.run_dir),
            "failure": parts["failure"],
            "child_exit_code": parts["exit_code"],
            "warnings": self._warnings,
            "sim_start": config.start.isoformat(timespec="seconds"),
            "sim_end": self.sim_now().isoformat(timespec="seconds"),
            "days": config.days,
            "real_seconds": round(time.monotonic() - self._started_real, 1),
            "plan": summarize(self.plan, days=config.days),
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
            "child_totals": parts["child_totals"],
            "ledger": self.ledger.summary(),
            "loops": loops.loop_report(parts["wake_log"] or {}, self.layout.root / "logs"),
            "wake_origins": loops.summarize_wakes(parts["wake_log"] or {}),
            "prompt_evidence": self._prompt_evidence(),
            "memory_evidence": self._memory_evidence(),
            "speech": {
                "tts_models_in_token_usage": sorted(name for name in neko_tokens["by_model"] if name.startswith("tts:")),
                "log_lines": {name: len(stamps) for name, stamps in loops.scan_logs(self.layout.root / "logs", {"tts": loops.TTS_PATTERNS}).items()},
            },
            "hosts_resolved": [f"{host} x{count}" for host, count in resolved],
            "real_data": parts["real_data"],
        }


__all__ = ["Engine", "EngineError", "preflight"]
