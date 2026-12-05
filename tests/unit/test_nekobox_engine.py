"""The nekobox orchestrator's session logic, driven with stand-ins for stack, page and user.

No stack, no network, no model: the stand-ins keep a fake simulated clock and
script what each side answers, so the tests can look at what the orchestrator
does between them -- the order of a session, the proactive timer while the
window lingers, and what a walked-away user does not do.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import time
from types import SimpleNamespace

import httpx
import pytest

from tests.nekobox import runctl
from tests.nekobox.config import load_run_config
from tests.nekobox.engine import Engine, EngineError
from tests.nekobox.frontend.headless import FrontendError, Turn
from tests.nekobox.recorder import RunRecorder
from tests.nekobox.schedule import PlannedSession
from tests.nekobox.simuser.ledger import Ledger
from tests.nekobox.simuser.simulated_user import SimUserMessage

START = dt.datetime(2027, 3, 1, 7, 30)


class FakeStack:
    """Keeps simulated time: it only moves when the orchestrator asks."""

    main_url = "http://127.0.0.1:1"

    def __init__(self) -> None:
        self.sim_epoch = START.timestamp()
        self.advances: list[float] = []
        self.boot = 1
        self.ports = {"control": 1}
        self.call_seq_base = 0
        self.running = True
        self.desktops: list[dict] = []
        self.lifecycle: list[str] = []
        self.rate_limited = 0
        self.real_app_hits = 0

    def _clock(self) -> dict:
        return {
            "sim_epoch": self.sim_epoch,
            "real_epoch": time.time(),
            "sim_now": dt.datetime.fromtimestamp(self.sim_epoch).isoformat(timespec="seconds"),
        }

    async def advance(self, *, to_epoch=None, by_seconds=None, max_real_seconds=0.0) -> dict:
        target = to_epoch if to_epoch is not None else self.sim_epoch + by_seconds
        jumped = max(0.0, target - self.sim_epoch)
        self.sim_epoch = max(self.sim_epoch, target)
        self.advances.append(jumped)
        return {"stats": {"reached": True, "steps": 1, "jumped_seconds": jumped, "real_seconds": 0.0}, "clock": self._clock()}

    async def wait_quiet(self, max_real_seconds=30.0) -> dict:
        return {"quiet": True, "clock": self._clock()}

    async def calls(self, since=0) -> dict:
        return {"next": since, "calls": [], "totals": {}}

    async def wakes(self, since=0) -> dict:
        return {"next": since, "origins": [], "wakes": []}

    def alive(self) -> bool:
        return self.running

    async def net(self) -> dict:
        return {
            "resolved": {"example.test:443": 2},
            "connected": {"127.0.0.1:47912": 5, "203.0.113.7:443": 2, "127.0.0.1:48911": self.real_app_hits},
        }

    async def state(self) -> dict:
        return {"totals": {"calls": 3, "rate_limited": self.rate_limited}, "clock": self._clock(), "shims": []}

    async def desktop(self, **fields) -> dict:
        self.desktops.append(fields)
        return fields

    async def start(self, *, start_iso: str | None = None) -> dict:
        """Come up at ``start_iso``: a new boot, simulated time where the orchestrator says."""
        if start_iso is not None:
            self.sim_epoch = dt.datetime.fromisoformat(start_iso).timestamp()
        self.boot += 1
        self.running = True
        self.lifecycle.append(f"start:{start_iso}")
        return await self.state()

    async def kill(self) -> int:
        self.running = False
        self.lifecycle.append("kill")
        return 1

    async def stop(self, *, reason: str = "orchestrator") -> int:
        self.stopped = getattr(self, "stopped", 0) + 1
        self.running = False
        self.lifecycle.append(f"stop:{reason}")
        return 0

    async def aclose(self) -> None:
        self.lifecycle.append("aclose")


class FakePage:
    def __init__(self, *, greeting: str = "", fail_first_send: bool = False) -> None:
        self.connected = False
        self.turn_in_progress = False
        self.closed_by_server = ""
        self.greeting = greeting
        self.fail_first_send = fail_first_send
        self.sent: list[str] = []
        self.images: list[list[bytes]] = []
        self.screens: list[bytes | None] = []
        self.vision_enabled = False
        self.log: list[str] = []
        self._pushed: list[Turn] = []

    async def open(self) -> None:
        self.connected = True
        self.log.append("open")

    @property
    def window_open(self) -> bool:
        return self.connected

    async def close(self) -> list[Turn]:
        self.connected = False
        self.log.append("close")
        leftover, self._pushed = self._pushed, []
        return leftover

    async def aclose(self) -> list[Turn]:
        return await self.close()

    async def greeting_check(self) -> None:
        self.log.append("greeting_check")
        if self.greeting:
            self._pushed.append(Turn(kind="unsolicited", text=self.greeting, end_marker="turn end agent_callback"))

    async def begin_text(self, text: str, *, images: list[bytes] | None = None) -> str:
        """Send a message. A failure here means it never went out."""
        self.log.append("send")
        if self.fail_first_send:
            self.fail_first_send = False
            raise FrontendError("session_failed")
        self.sent.append(text)
        self.images.append(list(images or []))
        return text

    def set_screen(self, jpeg: bytes | None) -> None:
        self.screens.append(jpeg)

    async def wait_reply(self, pending: str, *, timeout: float = 0.0) -> Turn:
        return await self.reply_to(pending, timeout=timeout)

    async def reply_to(self, text: str, *, timeout: float = 0.0) -> Turn:
        """What comes back for a message that was sent; the scripted part of a stand-in."""
        return Turn(kind="reply", request_id=f"r{len(self.sent)}", text=f"reply to {text}", real_seconds=1.0)

    def take_unsolicited(self) -> list[Turn]:
        turns, self._pushed = self._pushed, []
        return turns

    async def analyze_emotion(self, text: str) -> dict:
        self.log.append("emotion")
        return {"status": 200, "body": {"emotion": "neutral"}}

    async def proactive_chat(self, *, enabled_modes, base_interval_seconds, now=None) -> dict:
        self.log.append("proactive")
        self._pushed.append(Turn(kind="unsolicited", text="are you there?", end_marker="turn end"))
        return {"status": 200, "body": {"action": "chat", "reason_code": "CHAT_DELIVERED", "source_mode": "chat"}}


class FakeUser:
    """Says ``m1``, ``m2`` ... and leaves when the planned number of turns is reached."""

    def __init__(self) -> None:
        self.contexts = []

    async def next_message(self, context, dialogue, *, pictures=None) -> SimUserMessage:
        self.contexts.append((context.trigger, context.turn_index, context.planned_turns, len(dialogue)))
        self.pictures_offered = getattr(self, "pictures_offered", []) + [dict(pictures or {})]
        return SimUserMessage(text=f"m{len(self.contexts)}", end_session=context.turn_index >= context.planned_turns)

    def record(self, message, context) -> int:
        self.recorded = getattr(self, "recorded", []) + [message.text]
        return 0


def _engine(tmp_path, *, page: FakePage, reply_probability: float = 0.0, max_requests: int | None = 3) -> Engine:
    """An orchestrator on stand-ins. ``max_requests``: the proactive cap; None turns proactive chat off."""
    config = load_run_config("one_day")
    config.proactive.reply_probability = reply_probability
    config.proactive.enabled = max_requests is not None
    config.proactive.max_requests_per_linger = max_requests or 0
    # One wait of no real time, so a second failure in a row ends the session at once.
    config.resilience.no_reply_waits = (0.0,)
    config.resilience.rate_limit_waits = (0.0,)
    engine = Engine(config, run_dir=tmp_path / "run", log=lambda _line: None)
    engine.recorder = RunRecorder(tmp_path / "record")
    engine.ledger = Ledger(engine.persona)
    engine.stack = FakeStack()
    engine.front = page
    engine.simuser = FakeUser()
    engine._note_clock(engine.stack._clock())
    return engine


def _session(ending: str, *, turns: int = 2, linger: float = 600.0) -> PlannedSession:
    return PlannedSession(
        session_id="d01-morning", day=1, kind="morning", start=START + dt.timedelta(minutes=30),
        planned_turns=turns, ending=ending, linger_seconds=linger,
    )


def _conversation(engine: Engine) -> list[tuple[str, str, str]]:
    return [(row["role"], row["kind"], row["text"]) for row in engine.recorder.read_stream("conversation")]


async def test_a_session_runs_in_page_order_and_spends_simulated_time(tmp_path):
    page = FakePage(greeting="morning!")
    engine = _engine(tmp_path, page=page, max_requests=None)
    session = _session("close")
    assert await engine._run_session(session) is True
    # Fast-forward to the session, open the page, greet, then the turns, then close.
    assert engine.stack.advances[0] == pytest.approx(1800.0, abs=2.0)
    assert page.log[:2] == ["open", "greeting_check"]
    assert page.log[-1] == "close" and page.connected is False
    assert _conversation(engine) == [
        ("assistant", "greeting", "morning!"),
        ("user", "message", "m1"),
        ("assistant", "reply", "reply to m1"),
        ("user", "message", "m2"),
        ("assistant", "reply", "reply to m2"),
    ]
    # The page asks for an expression after each reply.
    assert page.log.count("emotion") == 2
    # The first turn knows the window was just opened; reading, typing and lingering all took simulated time.
    assert engine.simuser.contexts[0][0] == "open" and engine.simuser.contexts[1][0] == "chat"
    elapsed = engine.stack.sim_epoch - session.start.timestamp()
    assert elapsed >= session.linger_seconds
    rows = engine.recorder.read_stream("conversation")
    assert rows[1]["sim_time"] > rows[0]["sim_time"] and rows[-1]["sim_day"] == 1


async def test_proactive_requests_stop_at_the_cap_and_a_walked_away_user_stays_silent(tmp_path):
    page = FakePage()
    engine = _engine(tmp_path, page=page, reply_probability=1.0, max_requests=3)
    assert await engine._run_session(_session("walk_away", linger=3000.0)) is True
    assert page.log.count("proactive") == 3
    assert page.sent == ["m1", "m2"]  # nothing after the session's own turns
    kinds = [kind for _role, kind, _text in _conversation(engine)]
    assert kinds.count("proactive") == 3 and kinds[-3:] == ["proactive"] * 3
    events = [event for event in engine.recorder.read_stream("events") if event["event"] == "proactive_request"]
    assert [event["action"] for event in events] == ["chat"] * 3
    assert all("real_seconds" in event for event in events)
    # No request within 20 simulated seconds of her last message.
    last_message = engine._last_user_message_epoch
    first_request = dt.datetime.fromisoformat(events[0]["sim_time"]).timestamp()
    assert first_request - last_message >= 20.0


async def test_a_user_still_at_the_screen_may_answer_a_proactive_message(tmp_path):
    page = FakePage()
    engine = _engine(tmp_path, page=page, reply_probability=1.0, max_requests=1)
    assert await engine._run_session(_session("close", linger=900.0)) is True
    assert page.log.count("proactive") == 1
    assert len(page.sent) > 2  # she answered after the proactive message
    triggers = [trigger for trigger, *_rest in engine.simuser.contexts]
    assert "proactive" in triggers


async def test_proactive_disabled_means_no_request_but_the_linger_still_passes(tmp_path):
    page = FakePage()
    engine = _engine(tmp_path, page=page)
    engine.config.proactive.enabled = False
    session = _session("close", linger=300.0)
    assert await engine._run_session(session) is True
    assert "proactive" not in page.log
    assert engine.stack.sim_epoch - session.start.timestamp() >= 300.0


async def test_one_failed_exchange_is_retried_and_two_in_a_row_end_the_session(tmp_path):
    page = FakePage(fail_first_send=True)
    engine = _engine(tmp_path, page=page, max_requests=None)
    assert await engine._run_session(_session("close")) is True
    assert engine._counts["turn_failures"] == 1 and len(page.sent) >= 1

    class AlwaysFailing(FakePage):
        async def begin_text(self, text: str) -> str:
            raise FrontendError("session_failed")

    broken = AlwaysFailing()
    engine = _engine(tmp_path / "second", page=broken, max_requests=None)
    assert await engine._run_session(_session("close")) is False
    assert engine._counts["turn_failures"] == 2
    assert broken.connected is False  # the page is closed even after a broken session
    assert "proactive" not in broken.log


async def test_a_reply_without_text_counts_as_a_failed_turn(tmp_path):
    class Mute(FakePage):
        async def reply_to(self, text: str, *, timeout: float = 0.0) -> Turn:
            return Turn(kind="reply", request_id="r", text="", statuses=["LLM_CONNECTION_EXHAUSTED"])

    engine = _engine(tmp_path, page=Mute(), max_requests=None)
    assert await engine._run_session(_session("close")) is False
    # Her messages were sent and are on record; there is no reply to record.
    assert [kind for _role, kind, _text in _conversation(engine)] == ["message", "message"]
    failed = [event for event in engine.recorder.read_stream("events") if event["event"] == "reply_failed"]
    assert failed and failed[0]["turn"]["statuses"] == ["LLM_CONNECTION_EXHAUSTED"]


async def test_every_message_of_a_proactive_burst_is_recorded(tmp_path):
    # One proactive request can come back as two messages. Both are on the
    # screen and in NEKO's history; the record used to stop at the first.
    class TwoMessagePage(FakePage):
        async def proactive_chat(self, *, enabled_modes, base_interval_seconds, now=None) -> dict:
            result = await super().proactive_chat(enabled_modes=enabled_modes, base_interval_seconds=base_interval_seconds)
            self._pushed.append(Turn(kind="unsolicited", text="look at this", end_marker="turn end"))
            return result

    engine = _engine(tmp_path, page=TwoMessagePage(), max_requests=1)
    assert await engine._run_session(_session("walk_away", linger=900.0)) is True
    proactive = [text for _role, kind, text in _conversation(engine) if kind == "proactive"]
    assert proactive == ["are you there?", "look at this"]
    assert [item["text"] for item in engine.dialogue[-2:]] == ["are you there?", "look at this"]


async def test_a_late_answer_to_an_earlier_message_is_not_recorded_as_proactive(tmp_path):
    # The wait for r1 timed out; its answer arrives while the next message is
    # being answered. It keeps its request id, and that is how it is told from
    # a message NEKO sent on its own.
    class LatePage(FakePage):
        async def reply_to(self, text: str, *, timeout: float = 0.0) -> Turn:
            if len(self.sent) == 1:
                return Turn(kind="reply", request_id="r1", error="timeout", real_seconds=timeout)
            if len(self.sent) == 2:
                self._pushed.append(Turn(kind="reply", request_id="r1", text="sorry, here is the answer to m1"))
            return Turn(kind="reply", request_id=f"r{len(self.sent)}", text=f"reply to {text}", real_seconds=1.0)

    engine = _engine(tmp_path, page=LatePage(), max_requests=None)
    assert await engine._run_session(_session("close", turns=2)) is True
    rows = engine.recorder.read_stream("conversation")
    late = [row for row in rows if row["kind"] == "late_reply"]
    assert [(row["text"], row["request_id"]) for row in late] == [("sorry, here is the answer to m1", "r1")]
    assert not [row for row in rows if row["kind"] == "proactive"]
    assert engine._counts["assistant:late_reply"] == 1 and engine._counts["assistant:proactive"] == 0
    # She did see it, so it is part of what the next message is written against.
    assert "sorry, here is the answer to m1" in [item["text"] for item in engine.dialogue]


async def test_what_arrives_as_the_window_closes_is_not_the_next_sessions_greeting(tmp_path):
    # A proactive message lands between the last look and the close, and one
    # more is still streaming. Both belong to the session that is ending. Left
    # in the page object they came out hours later as the next one's greeting.
    class LateArrivalPage(FakePage):
        async def close(self) -> list[Turn]:
            if self.log.count("close") == 0:
                self._pushed.append(Turn(kind="unsolicited", text="one more thing", end_marker="turn end"))
                self._pushed.append(Turn(kind="unsolicited", text="and anoth", error="connection closed mid-turn"))
            return await super().close()

    page = LateArrivalPage(greeting="morning!")
    engine = _engine(tmp_path, page=page, max_requests=None)
    first = _session("close", turns=1)
    second = PlannedSession(
        session_id="d01-noon", day=1, kind="noon", start=START + dt.timedelta(hours=5),
        planned_turns=1, ending="close", linger_seconds=600.0,
    )
    assert await engine._run_session(first) is True
    assert await engine._run_session(second) is True
    rows = engine.recorder.read_stream("conversation")
    late = [row for row in rows if row["text"] == "one more thing"]
    assert [(row["session_id"], row["kind"], row["taken_at"]) for row in late] == [("d01-morning", "proactive", "close")]
    greetings = [(row["session_id"], row["text"]) for row in rows if row["kind"] == "greeting"]
    assert greetings == [("d01-morning", "morning!"), ("d01-noon", "morning!")]
    # The half message is on record as cut off, and is in nobody's conversation.
    cut = [event for event in engine.recorder.read_stream("events") if event["event"] == "turn_cut_by_close"]
    assert [(event["session_id"], event["turn"]["text"]) for event in cut] == [("d01-morning", "and anoth")]
    assert [(event["kind"], event["taken_at"]) for event in cut] == [("proactive", "close")]
    assert "and anoth" not in [row["text"] for row in rows]
    assert engine._counts["turns_cut_by_close"] == 1


async def test_a_page_that_failed_while_opening_is_closed_again(tmp_path):
    # The socket is up and the greeting requested; then the control channel
    # times out. The session fails -- and the window must not stay open for the
    # next session to walk into as if it had been there all along.
    page = FakePage(greeting="morning!")
    engine = _engine(tmp_path, page=page, max_requests=None)
    real_wait_quiet = engine.stack.wait_quiet
    failures = []

    async def wait_quiet(max_real_seconds=30.0) -> dict:
        if not failures:
            failures.append(1)
            raise httpx.ReadTimeout("control channel timed out")
        return await real_wait_quiet(max_real_seconds)

    engine.stack.wait_quiet = wait_quiet
    assert await engine._run_session(_session("close", turns=1)) is False
    assert page.connected is False and page.log == ["open", "greeting_check", "close"]
    events = [event["event"] for event in engine.recorder.read_stream("events")]
    assert events[-2:] == ["open_failed", "page_closed"]
    # The greeting that was requested for the failed page is filed under it, not carried over.
    second = PlannedSession(
        session_id="d01-noon", day=1, kind="noon", start=START + dt.timedelta(hours=5),
        planned_turns=1, ending="close", linger_seconds=600.0,
    )
    assert await engine._run_session(second) is True
    assert page.log[3:5] == ["open", "greeting_check"]
    assert engine.simuser.contexts[0][0] == "open"  # the first message of a freshly opened window
    greetings = [
        (row["session_id"], row.get("taken_at")) for row in engine.recorder.read_stream("conversation") if row["kind"] == "greeting"
    ]
    assert greetings == [("d01-morning", "close"), ("d01-noon", None)]


async def test_bookkeeping_that_cannot_be_fetched_does_not_fail_the_session(tmp_path):
    page = FakePage()
    engine = _engine(tmp_path, page=page, max_requests=None)

    async def calls(since=0) -> dict:
        raise httpx.ConnectError("control channel is gone")

    engine.stack.calls = calls
    assert await engine._run_session(_session("close", turns=1)) is True
    assert [event["event"] for event in engine.recorder.read_stream("events")][-2:] == ["page_closed", "collect_failed"]


async def test_the_stack_is_stopped_whatever_the_wind_down_trips_over(tmp_path):
    # An answer from the child that is not JSON: the figures are lost, and the
    # page is still closed and the stack still stopped.
    page = FakePage()
    engine = _engine(tmp_path, page=page)
    await page.open()

    async def net() -> dict:
        raise ValueError("Expecting value: line 1 column 1 (char 0)")

    engine.stack.net = net
    exit_code, token_usage = await engine._wind_down()
    assert (exit_code, token_usage) == (0, {})
    assert engine._net_resolved() == {} and engine._child_totals() == {}
    assert engine.stack.stopped == 1 and page.connected is False

    # An answer with a key missing, and a page that will not close: neither
    # leaves the child running, and neither keeps the run from being summed up.
    class StuckPage(FakePage):
        async def aclose(self) -> list[Turn]:
            raise RuntimeError("the page will not close")

    engine = _engine(tmp_path / "second", page=StuckPage())

    async def calls(since=0) -> dict:
        return {"next": since}  # no "calls"

    engine.stack.calls = calls
    assert await engine._wind_down() == (0, {})
    assert engine.stack.stopped == 1
    problems = [(event["step"], event["error"]) for event in engine.recorder.read_stream("events") if event["event"] == "wind_down_failed"]
    assert [step for step, _error in problems] == ["collecting from the child", "closing the page"]
    assert problems[0][1].startswith("KeyError") and "will not close" in problems[1][1]
    # Recorded like any other event, with the simulated time it happened at.
    assert all(event["sim_time"].startswith("2027-03-01T") for event in engine.recorder.read_stream("events") if event["event"] == "wind_down_failed")


async def test_a_socket_the_server_dropped_is_recorded_as_the_servers_doing(tmp_path):
    # The server went away mid-message. The window is still "open" as far as the
    # session goes, so its closing is on record -- and the half message was cut
    # by the server, not by the user closing the window.
    class DroppedPage(FakePage):
        @property
        def window_open(self) -> bool:
            return "open" in self.log and self.log[-1] != "close"

        async def reply_to(self, text: str, *, timeout: float = 0.0) -> Turn:
            reply = await super().reply_to(text, timeout=timeout)
            self.connected = False
            self.closed_by_server = "1006"
            self._pushed.append(Turn(kind="unsolicited", text="I was just say", error="connection closed mid-turn"))
            return reply

    engine = _engine(tmp_path, page=DroppedPage(), max_requests=None)
    await engine._run_session(_session("close", turns=1))
    events = engine.recorder.read_stream("events")
    closed = [event for event in events if event["event"] == "page_closed"]
    assert [(event["closed_by"], event["server_close"]) for event in closed] == [("server", "1006")]
    cut = [event for event in events if event["event"].startswith("turn_cut")]
    # What was cut and where it was picked up is on the event: here a
    # proactive message, taken while the conversation was still going.
    assert [(event["event"], event["kind"], event.get("taken_at")) for event in cut] == [("turn_cut_by_server", "proactive", None)]
    assert engine._counts["turns_cut_by_server"] == 1 and engine._counts["turns_cut_by_close"] == 0


async def test_a_run_that_stops_mid_session_still_files_what_the_window_held(tmp_path):
    # Fast-forward gives up while the window lingers. The run is over, but a
    # message that had arrived by then, and one cut off by the closing, are
    # part of what happened: they are filed under the session like at any close.
    page = FakePage()
    engine = _engine(tmp_path, page=page, max_requests=None)
    session = _session("close", turns=1)

    async def linger(_session) -> None:
        page._pushed.append(Turn(kind="unsolicited", text="still there?", end_marker="turn end"))
        page._pushed.append(Turn(kind="unsolicited", text="I was go", error="connection closed mid-turn"))
        raise EngineError("fast-forward made no progress")

    engine._linger = linger
    with pytest.raises(EngineError):
        await engine._run_session(session)
    assert page.connected is True and engine._page_session is session

    assert (await engine._wind_down())[0] == 0
    assert page.connected is False and engine._page_session is None and engine.stack.stopped == 1
    rows = engine.recorder.read_stream("conversation")
    assert [(row["session_id"], row["kind"], row["taken_at"]) for row in rows if row["text"] == "still there?"] == [
        ("d01-morning", "proactive", "close")
    ]
    events = engine.recorder.read_stream("events")
    assert [(event["event"], event["turn"]["text"]) for event in events if event["event"].startswith("turn_cut")] == [
        ("turn_cut_by_close", "I was go")
    ]
    assert [(event["ending"], event["ok"]) for event in events if event["event"] == "page_closed"] == [("run_stopped", False)]
    # (The stand-in stack has no server behind it, so the last figures cannot
    # be fetched; closing the page itself went without a hitch.)
    assert "closing the page" not in [event.get("step") for event in events if event["event"] == "wind_down_failed"]


async def test_winding_down_after_a_session_closed_normally_records_nothing_twice(tmp_path):
    page = FakePage()
    engine = _engine(tmp_path, page=page, max_requests=None)
    assert await engine._run_session(_session("close", turns=1)) is True
    assert engine._page_session is None
    conversation_before = len(engine.recorder.read_stream("conversation"))
    await engine._wind_down()
    events = engine.recorder.read_stream("events")
    assert len([event for event in events if event["event"] == "page_closed"]) == 1
    assert len(engine.recorder.read_stream("conversation")) == conversation_before


async def test_a_run_that_stops_while_the_window_loads_files_the_greeting_as_a_greeting(tmp_path):
    # The greeting has been asked for and is arriving when the run stops (here:
    # the wait for it fails in a way opening a page does not expect). What the
    # window holds at that point is the greeting, not proactive chat.
    page = FakePage(greeting="morning!")
    engine = _engine(tmp_path, page=page, max_requests=None)

    async def wait_quiet(max_real_seconds=30.0) -> dict:
        raise EngineError("the stack stopped answering")

    engine.stack.wait_quiet = wait_quiet
    session = _session("close", turns=1)
    with pytest.raises(EngineError):
        await engine._run_session(session)
    assert page.connected is True and engine._page_session is session and engine._page_opening is True

    await engine._wind_down()
    rows = engine.recorder.read_stream("conversation")
    assert [(row["session_id"], row["kind"], row["text"], row["taken_at"]) for row in rows] == [
        ("d01-morning", "greeting", "morning!", "close")
    ]
    assert engine._page_session is None and engine._page_opening is False


async def test_winding_down_closes_the_window_before_it_takes_the_last_figures(tmp_path):
    # Closing the window can make the product end the session and call a model
    # once more; the figures taken afterwards include that.
    page = FakePage()
    engine = _engine(tmp_path, page=page, max_requests=None)
    session = _session("close", turns=1)
    real_net = engine.stack.net

    async def net() -> dict:
        page.log.append("figures")
        return await real_net()

    engine.stack.net = net

    async def linger(_session) -> None:
        raise EngineError("fast-forward made no progress")

    engine._linger = linger
    with pytest.raises(EngineError):
        await engine._run_session(session)
    await engine._wind_down()
    assert page.log.index("close") < page.log.index("figures")


async def test_winding_down_asks_nothing_of_a_child_that_is_gone(tmp_path):
    page = FakePage()
    engine = _engine(tmp_path, page=page, max_requests=None)
    session = _session("close", turns=1)
    asked: list[str] = []

    async def calls(since=0) -> dict:
        asked.append("calls")
        raise httpx.ConnectError("the child is gone")

    async def linger(_session) -> None:
        page._pushed.append(Turn(kind="unsolicited", text="still there?", end_marker="turn end"))
        engine.stack.alive = lambda: False  # the child dies while the window lingers
        engine.stack.calls = calls
        raise EngineError("the stack exited")

    engine._linger = linger
    with pytest.raises(EngineError):
        await engine._run_session(session)
    await engine._wind_down()
    events = [event["event"] for event in engine.recorder.read_stream("events")]
    assert asked == [] and "collect_failed" not in events and "wind_down_failed" not in events
    # ... and the record says that nothing could be fetched, instead of saying nothing.
    assert "collect_skipped" in events
    # The window is still closed and what it held is still filed.
    assert "page_closed" in events and page.connected is False and engine.stack.stopped == 1
    assert "still there?" in [row["text"] for row in engine.recorder.read_stream("conversation")]


async def test_a_window_that_will_not_close_still_gets_its_client_closed_and_the_stack_stopped(tmp_path):
    class StuckWindowPage(FakePage):
        async def close(self) -> list[Turn]:
            if "aclose" not in self.log:
                raise RuntimeError("the window will not close")
            return await super().close()

        async def aclose(self) -> list[Turn]:
            self.log.append("aclose")
            return await self.close()

    page = StuckWindowPage()
    engine = _engine(tmp_path, page=page, max_requests=None)
    await page.open()
    page._pushed.append(Turn(kind="unsolicited", text="still there?", end_marker="turn end"))
    engine._page_session = _session("close", turns=1)
    assert (await engine._wind_down())[0] == 0
    assert "aclose" in page.log and page.connected is False and engine.stack.stopped == 1
    # What the window held is not lost with the failed close: it comes out when the page is closed for good.
    rows = engine.recorder.read_stream("conversation")
    assert [(row["session_id"], row["kind"], row["text"], row["taken_at"]) for row in rows] == [
        ("d01-morning", "proactive", "still there?", "close")
    ]
    problems = [event["step"] for event in engine.recorder.read_stream("events") if event["event"] == "wind_down_failed"]
    assert "closing the window" in problems and "closing the page" not in problems


async def test_a_message_that_was_sent_is_on_record_before_its_reply_is_awaited(tmp_path):
    # The run is cut off while NEKO is still answering. The message had gone
    # out, so the product knows it; the conversation and the ledger must too.
    class Interrupted(Exception):
        pass

    class CutOffPage(FakePage):
        async def reply_to(self, text: str, *, timeout: float = 0.0) -> Turn:
            raise Interrupted("stopped while waiting for the reply")

    page = CutOffPage()
    engine = _engine(tmp_path, page=page, max_requests=None)
    with pytest.raises(Interrupted):
        await engine._run_session(_session("close", turns=2))
    assert page.sent == ["m1"]
    assert _conversation(engine) == [("user", "message", "m1")]
    assert engine.simuser.recorded == ["m1"]
    assert [item["text"] for item in engine.dialogue] == ["m1"]

    # A message that could not be sent is in neither: nothing was said.
    engine = _engine(tmp_path / "second", page=FakePage(fail_first_send=True), max_requests=None)
    await engine._user_turn(_session("close"), turn_index=1, planned_turns=2, trigger="open")
    assert _conversation(engine) == [] and getattr(engine.simuser, "recorded", []) == []


async def test_a_run_that_stops_mid_session_lets_the_stack_settle_before_the_last_figures(tmp_path):
    # Closing the window makes the product end the session, which can take a
    # model call. Taken straight away, the figures would miss it.
    page = FakePage()
    engine = _engine(tmp_path, page=page, max_requests=None)
    order: list[str] = []
    real_close, real_net, real_wait_quiet = page.close, engine.stack.net, engine.stack.wait_quiet

    async def close():
        order.append("close")
        return await real_close()

    async def wait_quiet(max_real_seconds=30.0) -> dict:
        order.append(f"settle {max_real_seconds:.0f}s")
        return await real_wait_quiet(max_real_seconds)

    async def net() -> dict:
        order.append("figures")
        return await real_net()

    async def linger(_session) -> None:
        raise EngineError("fast-forward made no progress")

    engine._linger = linger
    with pytest.raises(EngineError):
        await engine._run_session(_session("close", turns=1))
    page.close, engine.stack.wait_quiet, engine.stack.net = close, wait_quiet, net
    await engine._wind_down()
    assert order[:3] == ["close", "settle 30s", "figures"]

    # A run that ended between sessions has no window to close and nothing to wait for.
    order.clear()
    await engine._wind_down()
    assert "settle 30s" not in order


async def test_a_batch_from_the_child_is_recorded_whole_or_not_at_all(tmp_path):
    engine = _engine(tmp_path, page=FakePage(), max_requests=None)
    good = {"sim_time": START.timestamp(), "host": "a", "status": 200}

    async def calls(since=0) -> dict:
        if since == 0:
            return {"next": 2, "calls": [dict(good), {"host": "b", "status": 200}]}  # the second has no time
        return {"next": since, "calls": []}

    engine.stack.calls = calls
    with pytest.raises(KeyError):
        await engine._collect_from_child()
    # Nothing of the batch was written and the cursor stayed: no half batch to be written again.
    assert engine.recorder.read_stream("neko_calls") == [] and engine._neko_call_cursor == 0

    async def calls_fixed(since=0) -> dict:
        return {"next": 2, "calls": [dict(good), {**good, "host": "b"}]} if since == 0 else {"next": since, "calls": []}

    engine.stack.calls = calls_fixed
    await engine._collect_from_child()
    await engine._collect_from_child()
    assert [row["host"] for row in engine.recorder.read_stream("neko_calls")] == ["a", "b"]
    assert engine._neko_call_cursor == 2


async def test_an_interrupted_run_is_still_wound_down_and_summed_up(tmp_path, monkeypatch):
    # Ctrl-C reaches the run as a cancellation. It ends the run, but the stack
    # is stopped and the summary written before the interruption is passed on.
    from tests.nekobox import engine as engine_module

    def harness(where, failing_with):
        engine = _engine(where, page=FakePage(), max_requests=None)
        stack, page = engine.stack, engine.front

        async def start(*, start_iso=None) -> dict:
            return {"clock": stack._clock()}

        stack.start = start
        guard = SimpleNamespace(roots=lambda: [], take_recorded=lambda: [])
        monkeypatch.setattr(engine_module.stack_process, "arm_write_guard", lambda: guard)
        monkeypatch.setattr(
            engine_module.stack_process, "reserve_ports", lambda plan, base: ({}, SimpleNamespace(release=lambda: None))
        )
        monkeypatch.setattr(engine_module.stack_process, "StackProcess", lambda *args, **kwargs: stack)
        monkeypatch.setattr(engine_module, "HeadlessFrontend", lambda *args, **kwargs: page)
        engine.prepare = lambda: None
        engine.layout = SimpleNamespace(root=where / "root", record=where / "record")
        engine.config.snapshots.enabled = False
        engine.plan = [_session("close", turns=1)]
        engine._summarize = lambda **fields: {"failure": fields["failure"], "exit_code": fields["exit_code"]}

        async def run_session(session) -> bool:
            if failing_with is None:
                return True
            raise failing_with

        engine._run_session = run_session
        return engine

    engine = harness(tmp_path / "interrupted", asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await engine.run()
    summary = json.loads((tmp_path / "interrupted" / "record" / "summary.json").read_text(encoding="utf-8"))
    assert summary == {"failure": "interrupted", "exit_code": 0} and engine.stack.stopped == 1
    assert (tmp_path / "interrupted" / "record" / "wakes.json").is_file()
    interruptions = [event for event in engine.recorder.read_stream("events") if event["event"] == "run_interrupted"]
    assert [event["during"] for event in interruptions] == ["run"]

    # The sessions are all done and the first Ctrl-C arrives while the last
    # figures are being fetched: the page and the stack are still closed, and
    # the summary is still written before the interruption goes on.
    engine = harness(tmp_path / "late", None)
    asked = []

    async def net() -> dict:
        # The end of the day reads the audit too; the Ctrl-C is for the wind-down's read.
        asked.append(1)
        if len(asked) == 1:
            return {"resolved": {}}
        raise asyncio.CancelledError()

    engine.stack.net = net
    with pytest.raises(asyncio.CancelledError):
        await engine.run()
    summary = json.loads((tmp_path / "late" / "record" / "summary.json").read_text(encoding="utf-8"))
    assert summary == {"failure": "interrupted while winding down", "exit_code": 0}
    assert engine.stack.stopped == 1 and engine.front.connected is False
    interruptions = [event for event in engine.recorder.read_stream("events") if event["event"] == "run_interrupted"]
    assert [event["during"] for event in interruptions] == ["wind_down"]

    # Even when it lands on stopping the stack, and again on the stop that
    # follows: stopping is done over until it has been done, and the summary
    # is written after it.
    engine = harness(tmp_path / "stopping", None)
    real_stop, attempts = engine.stack.stop, []

    async def stop(*, reason: str = "orchestrator") -> int:
        attempts.append(reason)
        if len(attempts) <= 2:
            raise asyncio.CancelledError()
        return await real_stop(reason=reason)

    engine.stack.stop = stop
    with pytest.raises(asyncio.CancelledError):
        await engine.run()
    assert len(attempts) == 3 and engine.stack.stopped == 1
    summary = json.loads((tmp_path / "stopping" / "record" / "summary.json").read_text(encoding="utf-8"))
    assert summary == {"failure": "interrupted while winding down", "exit_code": 0}
    interruptions = [event for event in engine.recorder.read_stream("events") if event["event"] == "run_interrupted"]
    assert [event["during"] for event in interruptions] == ["wind_down"]

    # An ordinary failure is summed up the same way, and returned, not raised.
    engine = harness(tmp_path / "failed", EngineError("two sessions in a row failed"))
    summary = await engine.run()
    assert summary["failure"].startswith("EngineError") and engine.stack.stopped == 1

    # A run that ends in the ordinary way says of itself that the application is no longer running.
    engine = harness(tmp_path / "finished", None)
    assert (await engine.run()) == {"failure": "", "exit_code": 0}
    progress = runctl.read_progress(engine.run_dir)
    assert progress["state"] == "finished" and progress["application_running"] is False
    assert not engine.stack_up and engine.stack.stopped == 1


# ------------------------------------------------------------------- probe turns


class AskingUser(FakeUser):
    """Like :class:`FakeUser`, and remembers which turns were probe turns."""

    async def next_message(self, context, dialogue, *, pictures=None) -> SimUserMessage:
        self.probes = getattr(self, "probes", []) + [context.probe["fact_id"] if context.probe else None]
        return await super().next_message(context, dialogue, pictures=pictures)


def _told(engine: Engine, *fact_ids: str) -> None:
    for fact_id in fact_ids:
        engine.ledger.record_fact(
            fact_id, sim_time=START, sim_day=1, session_id="earlier", turn_index=1, message=f"said {fact_id}",
        )


async def test_on_a_probe_day_she_asks_about_what_she_told_on_top_of_her_own_turns(tmp_path):
    engine = _engine(tmp_path, page=FakePage(), max_requests=None)
    engine.simuser = AskingUser()
    engine._probe_days = {1}
    engine.config.probes.per_day = 2
    engine.config.probes.min_age_days = 0
    _told(engine, "p-cold", "p-spicy", "p-hamster")
    assert await engine._run_session(_session("close", turns=2)) is True
    asked = [fact_id for fact_id in engine.simuser.probes if fact_id]
    # Her first message is her own; then the two questions; then the turn she had left.
    assert [bool(fact_id) for fact_id in engine.simuser.probes] == [False, True, True, False]
    assert len(set(asked)) == 2 and set(asked) <= {"p-cold", "p-spicy", "p-hamster"}
    rows = [row for row in engine.recorder.read_stream("conversation") if row["role"] == "user"]
    assert [row["probe"]["fact_id"] if row.get("probe") else None for row in rows] == engine.simuser.probes
    probe = rows[1]["probe"]
    assert probe["for_day"] == 1 and probe["said_on_day"] == 1 and probe["expected"] == engine.persona.facts_by_id[probe["fact_id"]].text
    # A question does not use up one of the turns she meant to have, and is not a goodbye.
    assert [planned for _trigger, _turn, planned, _seen in engine.simuser.contexts] == [2, 2, 3, 4]
    assert engine._counts["probes_asked"] == 2 and engine._probe_backlog == [] and engine._probes_asked == set(asked)
    chosen = [event for event in engine.recorder.read_stream("events") if event["event"] == "probes_chosen"]
    assert len(chosen) == 1 and chosen[0]["facts"] == asked


async def test_nothing_is_asked_twice_and_nothing_on_a_day_without_probes(tmp_path):
    engine = _engine(tmp_path, page=FakePage(), max_requests=None)
    engine.simuser = AskingUser()
    _told(engine, "p-cold")
    assert await engine._run_session(_session("close", turns=2)) is True
    assert engine.simuser.probes == [None, None], "the shipped configurations ask nothing"
    engine._probe_days = {1}
    engine.config.probes.min_age_days = 0
    assert await engine._run_session(_session("close", turns=2)) is True
    assert [fact_id for fact_id in engine.simuser.probes if fact_id] == ["p-cold"]
    # The day's questions were chosen once; a later session of the day finds nothing left to ask.
    assert await engine._run_session(_session("close", turns=2)) is True
    assert [fact_id for fact_id in engine.simuser.probes if fact_id] == ["p-cold"]


async def test_a_question_whose_day_is_over_is_dropped(tmp_path):
    engine = _engine(tmp_path, page=FakePage(), max_requests=None)
    engine._probe_backlog = [{"fact_id": "p-cold", "expected": "x", "said_on_day": 1, "replaces": "", "for_day": 0}]
    assert engine._next_probe(_session("close"), exchanges=5) is None and engine._probe_backlog == []
    dropped = [event for event in engine.recorder.read_stream("events") if event["event"] == "probes_dropped"]
    assert dropped[0]["facts"] == ["p-cold"]


async def test_a_question_about_what_she_has_since_taken_back_is_dropped(tmp_path):
    engine = _engine(tmp_path, page=FakePage(), max_requests=None)
    correction = engine.persona.corrections()[0]
    _told(engine, correction.supersedes, "p-cold")
    engine._probe_days = {1}
    engine._probe_days_chosen = {1}
    engine._probe_backlog = [
        {"fact_id": correction.supersedes, "expected": "what she said first", "said_on_day": 1, "replaces": "", "for_day": 1},
        {"fact_id": "p-cold", "expected": "x", "said_on_day": 1, "replaces": "", "for_day": 1},
    ]
    session = _session("close")
    assert engine._next_probe(session, exchanges=5)["fact_id"] == correction.supersedes, "it still stands: it is asked about"
    # In the talk since, she corrected it.
    _told(engine, correction.id)
    assert engine._next_probe(session, exchanges=5)["fact_id"] == "p-cold"
    assert [item["fact_id"] for item in engine._probe_backlog] == ["p-cold"]
    dropped = [event for event in engine.recorder.read_stream("events") if event["event"] == "probes_dropped"]
    assert [(event["facts"], event["why"]) for event in dropped] == [([correction.supersedes], "taken back since they were chosen")]
    engine._probe_backlog = [{"fact_id": correction.supersedes, "expected": "x", "said_on_day": 1, "replaces": "", "for_day": 1}]
    assert engine._next_probe(session, exchanges=5) is None and engine._probe_backlog == []


class TellingUser(AskingUser):
    """Lists a fact as told in every message, a question included, against what it was asked to do."""

    async def next_message(self, context, dialogue, *, pictures=None) -> SimUserMessage:
        message = await super().next_message(context, dialogue, pictures=pictures)
        message.revealed = ["p-spicy"]
        message.improvised = ["小满今晚吃了麻辣烫"]
        return message

    def record(self, message, context) -> int:
        self.recorded_facts = getattr(self, "recorded_facts", []) + [(list(message.revealed), list(message.improvised))]
        return len(message.revealed)


async def test_a_question_tells_nothing_whatever_the_model_listed(tmp_path):
    engine = _engine(tmp_path, page=FakePage(), max_requests=None)
    engine.simuser = TellingUser()
    engine._probe_days = {1}
    engine.config.probes.min_age_days = 0
    _told(engine, "p-cold")
    assert await engine._run_session(_session("close", turns=2)) is True
    assert [bool(fact_id) for fact_id in engine.simuser.probes] == [False, True, False]
    # Her own messages go into the ledger with what they told; the question goes in with nothing.
    assert engine.simuser.recorded_facts == [(["p-spicy"], ["小满今晚吃了麻辣烫"]), ([], []), (["p-spicy"], ["小满今晚吃了麻辣烫"])]
    rows = [row for row in engine.recorder.read_stream("conversation") if row["role"] == "user"]
    assert [(row["revealed"], row["improvised"]) for row in rows][1] == ([], [])


async def test_a_question_that_got_no_answer_is_made_up_for_once(tmp_path):
    class DeafToQuestions(FakePage):
        async def reply_to(self, text: str, *, timeout: float = 0.0) -> Turn:
            if len(self.sent) == 2:  # the second message is the question
                return Turn(kind="reply", request_id="r2", error="timeout", real_seconds=timeout)
            return await super().reply_to(text, timeout=timeout)

    engine = _engine(tmp_path, page=DeafToQuestions(), max_requests=None)
    engine.simuser = AskingUser()
    engine._probe_days = {1}
    engine.config.probes.min_age_days = 0
    _told(engine, "p-cold")
    assert await engine._run_session(_session("close", turns=2)) is True
    assert [bool(fact_id) for fact_id in engine.simuser.probes] == [False, True, False]
    # Her first turn of two, the question on top of it, then the one turn she had left: the question
    # that came to nothing adds one to what she is told she planned, not two.
    assert [planned for _trigger, _turn, planned, _seen in engine.simuser.contexts] == [2, 2, 3]
    assert [trigger for trigger, _turn, _planned, _seen in engine.simuser.contexts][2] == "no_reply"


def test_what_was_counted_before_a_resume_keeps_the_names_of_the_ports_of_then(tmp_path):
    engine = _engine(tmp_path, page=FakePage())
    engine._ports = {"main": 47911, "monitor": 47913}
    engine.layout = SimpleNamespace()
    names = engine._port_names()
    assert names == {47911: "main", 47913: "monitor"}
    # Taken up again, the run got another block of ports.
    second = _engine(tmp_path / "second", page=FakePage())
    second._earlier_port_names = {int(port): name for port, name in {str(port): name for port, name in names.items()}.items()}
    second._ports = {"main": 48911, "monitor": 48913}
    second._totals_done.update({"local_calls:47913": 3, "local_failed:47913": 3})
    second._totals_current = {"local_calls:48913": 5, "local_failed:48913": 5}
    assert second._local_calls_by_port() == [
        {"port": 47913, "service": "monitor", "calls": 3, "failed": 3, "started_by_sandbox": False},
        {"port": 48913, "service": "monitor", "calls": 5, "failed": 5, "started_by_sandbox": False},
    ]
    assert second._port_names() == {47911: "main", 47913: "monitor", 48911: "main", 48913: "monitor"}


def test_calls_to_this_machine_are_summed_per_port_under_the_service_each_port_was_planned_for(tmp_path):
    engine = _engine(tmp_path, page=FakePage())
    engine._ports = {"main": 47911, "monitor": 47913}
    engine._totals_done.update({"local_calls:47913": 3, "local_failed:47913": 3})
    engine._totals_current = {
        "loopback_calls": 12, "loopback_failed": 9, "local_calls:47911": 2, "local_calls:47913": 5, "local_failed:47913": 5,
        "local_calls:9": 1, "local_failed:9": 1, "local_calls:5555": 1,
    }
    assert engine._local_calls_by_port() == [
        {"port": 9, "service": "community (pointed at a dead address)", "calls": 1, "failed": 1, "started_by_sandbox": False},
        {"port": 5555, "service": "not in the port plan", "calls": 1, "failed": 0, "started_by_sandbox": False},
        {"port": 47911, "service": "main", "calls": 2, "failed": 0, "started_by_sandbox": True},
        {"port": 47913, "service": "monitor", "calls": 8, "failed": 8, "started_by_sandbox": False},
    ]


async def test_proactive_chat_stops_after_eight_unanswered_messages_like_the_page(tmp_path):
    class SpeakingPage(FakePage):
        async def proactive_chat(self, *, enabled_modes, base_interval_seconds, now=None) -> dict:
            result = await super().proactive_chat(enabled_modes=enabled_modes, base_interval_seconds=base_interval_seconds)
            result["body"]["success"] = True
            return result

    page = SpeakingPage()
    engine = _engine(tmp_path, page=page, max_requests=0)  # no sandbox cap: the page's own rule
    session = _session("walk_away", linger=3 * 3600.0)
    assert await engine._run_session(session) is True
    assert page.log.count("proactive") == 8
    events = engine.recorder.read_stream("events")
    requests = [event for event in events if event["event"] == "proactive_request"]
    assert [event["unanswered"] for event in requests] == list(range(1, 9))
    stopped = [event for event in events if event["event"] == "proactive_stopped"]
    assert len(stopped) == 1 and stopped[0]["unanswered"] == 8
    # The window stays open to the end of the linger; nothing more is asked.
    assert engine.stack.sim_epoch - session.start.timestamp() >= session.linger_seconds


async def test_requests_the_backend_did_not_speak_on_never_stop_the_timer(tmp_path):
    class PassingPage(FakePage):
        async def proactive_chat(self, *, enabled_modes, base_interval_seconds, now=None) -> dict:
            self.log.append("proactive")
            return {"status": 200, "body": {"success": True, "action": "pass", "reason_code": "PASS_MODEL_PASS"}}

    page = PassingPage()
    engine = _engine(tmp_path, page=page, max_requests=0)
    assert await engine._run_session(_session("walk_away", linger=3600.0)) is True
    assert page.log.count("proactive") > 8
    assert not [event for event in engine.recorder.read_stream("events") if event["event"] == "proactive_stopped"]


async def test_proactive_chat_stops_when_the_next_request_would_be_thirty_minutes_after_the_first(tmp_path):
    class SpeakingPage(FakePage):
        async def proactive_chat(self, *, enabled_modes, base_interval_seconds, now=None) -> dict:
            result = await super().proactive_chat(enabled_modes=enabled_modes, base_interval_seconds=base_interval_seconds)
            result["body"]["success"] = True
            return result

    page = SpeakingPage()
    engine = _engine(tmp_path, page=page, max_requests=0)
    engine.config.proactive.base_interval_seconds = 300.0  # every wait 300 s (jitter aside) until the doubling
    assert await engine._run_session(_session("walk_away", linger=3 * 3600.0)) is True
    events = engine.recorder.read_stream("events")
    requests = [event for event in events if event["event"] == "proactive_request"]
    stopped = [event for event in events if event["event"] == "proactive_stopped"]
    assert len(stopped) == 1 and stopped[0]["unanswered"] < 8
    first = dt.datetime.fromisoformat(requests[0]["sim_time"]).timestamp()
    last = dt.datetime.fromisoformat(requests[-1]["sim_time"]).timestamp()
    assert last - first < 30 * 60
    assert len(requests) == stopped[0]["unanswered"]


class _SpeakingPage(FakePage):
    """The backend speaks on every proactive request (``success`` and ``action == "chat"``)."""

    async def proactive_chat(self, *, enabled_modes, base_interval_seconds, now=None) -> dict:
        result = await super().proactive_chat(enabled_modes=enabled_modes, base_interval_seconds=base_interval_seconds)
        result["body"]["success"] = True
        return result


def _stops(engine: Engine) -> list[dict]:
    return [event for event in engine.recorder.read_stream("events") if event["event"] == "proactive_stopped"]


async def test_a_stop_is_recorded_even_when_the_sandbox_cap_is_reached_at_the_same_time(tmp_path):
    page = _SpeakingPage()
    engine = _engine(tmp_path, page=page, max_requests=8)
    assert await engine._run_session(_session("walk_away", linger=3 * 3600.0)) is True
    assert page.log.count("proactive") == 8
    assert [event["unanswered"] for event in _stops(engine)] == [8]


async def test_a_pause_that_runs_past_the_thirty_minutes_stops_before_sending(tmp_path):
    page = _SpeakingPage()
    engine = _engine(tmp_path, page=page, max_requests=0)
    calls = {"n": 0}
    original = engine._control_point

    async def pausing(where: str) -> None:
        await original(where)
        if where.startswith("lingering"):
            calls["n"] += 1
            if calls["n"] == 3:
                # The run was paused before the third request; simulated time went on by 31 minutes.
                await engine._advance(by=31 * 60.0, why="paused")

    engine._control_point = pausing
    assert await engine._run_session(_session("walk_away", linger=3 * 3600.0)) is True
    assert calls["n"] == 3
    requests = [event for event in engine.recorder.read_stream("events") if event["event"] == "proactive_request"]
    assert len(requests) == 2
    first = dt.datetime.fromisoformat(requests[0]["sim_time"]).timestamp()
    assert all(dt.datetime.fromisoformat(event["sim_time"]).timestamp() - first < 30 * 60 for event in requests)
    assert len(_stops(engine)) == 1


async def test_only_a_message_she_really_sent_resets_the_unanswered_count(tmp_path):
    from tests.nekobox.llm import LlmError

    class SilentUser(FakeUser):
        async def next_message(self, context, dialogue, *, pictures=None) -> SimUserMessage:
            if context.trigger == "proactive":
                raise LlmError("the simulated user's model failed")
            return await super().next_message(context, dialogue, pictures=pictures)

    page = _SpeakingPage()
    engine = _engine(tmp_path, page=page, reply_probability=1.0, max_requests=0)
    engine.simuser = SilentUser()
    assert await engine._run_session(_session("close", linger=3 * 3600.0)) is True
    # She meant to answer every time but nothing went out: the page keeps counting and stops.
    assert page.log.count("proactive") == 8
    assert [event["unanswered"] for event in _stops(engine)] == [8]


async def test_with_the_rule_turned_off_the_sandbox_asks_like_the_page(tmp_path):
    page = _SpeakingPage()
    engine = _engine(tmp_path, page=page, max_requests=0)
    engine.config.proactive.stop_when_unanswered = False
    assert await engine._run_session(_session("walk_away", linger=3600.0)) is True
    assert page.log.count("proactive") > 8
    assert _stops(engine) == []


async def test_time_spent_setting_up_the_screen_counts_toward_the_thirty_minutes(tmp_path):
    page = _SpeakingPage()
    engine = _engine(tmp_path, page=page, max_requests=0)
    slowed = {"done": False}
    original = engine._show_screen

    async def slow_screen(session, *, attended, touch=False):
        await original(session, attended=attended, touch=touch)
        if page.log.count("proactive") == 2 and not slowed["done"]:
            # Setting up the screen before the third request takes 31 simulated minutes.
            slowed["done"] = True
            await engine._advance(by=31 * 60.0, why="slow desktop")

    engine._show_screen = slow_screen
    assert await engine._run_session(_session("walk_away", linger=3 * 3600.0)) is True
    requests = [event for event in engine.recorder.read_stream("events") if event["event"] == "proactive_request"]
    assert slowed["done"] is True
    assert len(requests) == 2
    assert len(_stops(engine)) == 1
