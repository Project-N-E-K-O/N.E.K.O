"""The nekobox orchestrator's session logic, driven with stand-ins for stack, page and her model.

No stack, no network, no model: the stand-ins keep a fake simulated clock and
script what each side answers. Her side is the real :class:`SimulatedUser`
on a scripted model (:class:`ScriptedModel`): it hands out the tool calls of
a script, and everything around them -- her context and its file, what the
engine shows her, what it does with each call -- is what a run does. So the
tests can look at what the orchestrator does between the three: the order of
a moment, the proactive timer while she waits or has walked away, what her
safety net decides, and that every request she sends begins with the one
before it.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import time
from types import SimpleNamespace

import httpx2 as httpx
import pytest

from tests.nekobox import engine as engine_module
from tests.nekobox import runctl
from tests.nekobox.config import load_run_config
from tests.nekobox.engine import Engine, EngineError, StopRequested
from tests.nekobox.frontend.headless import FrontendError, Turn
from tests.nekobox.llm import LlmCallRecord, LlmError, ResponsesReply
from tests.nekobox.model_config import ModelGroupConfig
from tests.nekobox.recorder import RunRecorder
from tests.nekobox.schedule import PlannedSession
from tests.nekobox.simuser.context import CONTEXT_FILE, SimUserContext
from tests.nekobox.simuser.ledger import Ledger
from tests.nekobox.simuser.persona import load_persona
from tests.nekobox.simuser.simulated_user import NO_TOOL_TEXT, SimulatedUser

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

    async def advance(self, *, to_epoch=None, by_seconds=None, max_real_seconds=0.0, at_once=False) -> dict:
        target = to_epoch if to_epoch is not None else self.sim_epoch + by_seconds
        jumped = max(0.0, target - self.sim_epoch)
        self.sim_epoch = max(self.sim_epoch, target)
        self.advances.append(jumped)
        if at_once:
            self.lifecycle.append(f"lid_jump:{round(jumped)}")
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


class ScriptedModel:
    """Her model, scripted: every call hands out the next step, a list of (tool, arguments).

    It stands where ``llm.responses_call`` stands, so the real
    :class:`SimulatedUser` around it builds her context, keeps its file and
    reads the calls exactly as in a run. ``then`` gives the step when the
    script has run out (by default she leaves); a step that is an exception
    is raised instead, as a model call that failed.
    """

    def __init__(self, steps=None, *, then=None) -> None:
        self.steps = list(steps or [])
        self.then = then
        self.requests: list[list[dict]] = []
        self.tools: list[list[dict]] = []
        self.calls = 0

    async def __call__(self, cfg, items, *, role, tools, extra_body=None, on_call=None, **_ignored) -> ResponsesReply:
        self.requests.append(items)
        self.tools.append(tools)
        if self.steps:
            step = self.steps.pop(0)
        elif self.then is not None:
            step = self.then(items)
        else:
            step = [("leave", {"how": "close_window", "want_to_come_back": 3})]
        if isinstance(step, BaseException):
            raise step
        output = []
        for name, args in step:
            self.calls += 1
            output.append({
                "arguments": json.dumps(args, ensure_ascii=False), "call_id": f"call_{self.calls}",
                "id": f"fc_{self.calls}", "name": name, "status": "completed", "type": "function_call",
            })
        sent = len(json.dumps(items, ensure_ascii=False))
        before = len(json.dumps(items[:-1], ensure_ascii=False)) if len(items) > 1 else 0
        record = LlmCallRecord(
            role=role, model="gpt-6.2-sol", ok=True, attempts=1, duration_ms=3, prompt_tokens=sent,
            cached_tokens=before, cache_write_tokens=sent - before, completion_tokens=20,
        )
        if on_call is not None:
            on_call(record)
        return ResponsesReply(output=output, record=record, raw={})


def say(text: str, *, about=(), made_up=(), checking=None) -> list:
    return [("say", {"text": text, "about": list(about), "made_up": list(made_up), "checking": checking})]


def leave(how: str = "close_window", want: int = 3) -> list:
    return [("leave", {"how": how, "want_to_come_back": want})]


def wait(minutes: float, *, at_screen: bool = True, doing: str = "刷手机") -> list:
    return [("wait", {"minutes": minutes, "doing": doing, "at_screen": at_screen})]


OPEN = [("open_app", {})]
NOTHING = [("say_nothing", {"why": "没意思"})]


def talk(*texts: str, how: str = "close_window") -> list:
    """Her script for a plain moment: open the window, say each text, leave."""
    return [OPEN] + [say(text) for text in texts] + [leave(how)]


def her(engine: Engine, steps=None, *, then=None, begin: bool = True) -> ScriptedModel:
    """Give the engine a simulated user of the real kind, on a scripted model. Returns the model.

    ``begin``: start her context (write the system prompt); not for one that is to be read back.
    """
    model = ScriptedModel(steps, then=then)
    user = SimulatedUser(
        engine.persona, engine.ledger, ModelGroupConfig(base_url="http://model.test/v1", model="gpt-6.2-sol"),
        character_name=engine.config.neko.character_name, context_path=engine.recorder.path(CONTEXT_FILE),
        on_call=engine._on_simuser_call, call=model,
    )
    if begin:
        user.begin()
    engine.simuser = user
    return model


def _engine(tmp_path, *, page: FakePage, max_requests: int | None = 3, steps=None, then=None) -> Engine:
    """An orchestrator on stand-ins. ``max_requests``: the proactive cap; None turns proactive chat off."""
    config = load_run_config("one_day")
    config.proactive.enabled = max_requests is not None
    config.proactive.max_requests_per_linger = max_requests or 0
    # One wait of no real time, so a second failure in a row ends the session at once.
    config.resilience.no_reply_waits = (0.0,)
    config.resilience.rate_limit_waits = (0.0,)
    # Off unless a test is about it: with a plan of one day, every moment would be the day's last.
    config.simuser.floor_opens_per_day = config.simuser.floor_messages_per_day = 0
    engine = Engine(config, run_dir=tmp_path / "run", log=lambda _line: None)
    engine.recorder = RunRecorder(tmp_path / "record")
    engine.ledger = Ledger(engine.persona)
    engine.stack = FakeStack()
    engine.front = page
    her(engine, steps if steps is not None else talk("m1", "m2"), then=then)
    engine._note_clock(engine.stack._clock())
    return engine


def _session(*, session_id: str = "d01-morning", hours: float = 0.5, kind: str = "morning", day: int = 1) -> PlannedSession:
    return PlannedSession(session_id=session_id, day=day, kind=kind, start=START + dt.timedelta(hours=hours))


def _conversation(engine: Engine) -> list[tuple[str, str, str]]:
    return [(row["role"], row["kind"], row["text"]) for row in engine.recorder.read_stream("conversation")]


def results(engine: Engine) -> list[str]:
    """What she saw of each of her calls, in order."""
    return [item["output"] for item in engine.simuser.context.items if item.get("type") == "function_call_output"]


def blocks(engine: Engine) -> list[str]:
    """What the engine told her outside her calls (the block of each moment, its notes), in order."""
    return [item["content"] for item in engine.simuser.context.items if item.get("role") == "user"]


def _events(engine: Engine, *names: str) -> list[dict]:
    return [event for event in engine.recorder.read_stream("events") if event["event"] in names]


# --------------------------------------------------------------------- a moment of hers


async def test_a_moment_is_hers_from_opening_the_window_to_leaving_it(tmp_path):
    page = FakePage(greeting="morning!")
    engine = _engine(tmp_path, page=page, max_requests=None)
    session = _session()
    assert await engine._run_session(session) is True
    # Fast-forward to the session; she opens the window, it greets, she says two things, she closes it.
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
    assert page.log.count("emotion") == 2
    rows = engine.recorder.read_stream("conversation")
    assert [row["trigger"] for row in rows if row["role"] == "user"] == ["open", "chat"]
    assert [row["turn_index"] for row in rows if row["role"] == "user"] == [1, 2]
    assert rows[1]["sim_time"] > rows[0]["sim_time"] and rows[-1]["sim_day"] == 1
    # What she saw of each call: the window with its greeting, each answer with its time and number.
    seen = results(engine)
    assert seen[0].startswith("[08:00] 聊天窗口打开了。") and "[08:00 #1] 奈奈：morning!" in seen[0]
    assert "#3] 奈奈：reply to m1" in seen[1] and "#5] 奈奈：reply to m2" in seen[2]
    assert seen[3].endswith("你关了聊天窗口。")
    # The moment's block came first and says where things stand.
    first_block = blocks(engine)[0]
    assert first_block.startswith("———— 第1天 周一 08:00") and "聊天窗口现在是关着的" in first_block
    moment = engine.recorder.read_stream("simuser_moments")[0]
    assert (moment["how"], moment["messages"], moment["answered"], moment["calls"], moment["want_to_come_back"]) == (
        "close_window", 2, 2, 4, 3,
    )


async def test_every_request_she_sends_begins_with_the_one_before_it_word_for_word(tmp_path):
    # The provider's cache reads back the longest beginning a request shares with one it has seen.
    # Nothing in her context is ever changed, so each request is the one before with more at its end.
    page = FakePage(greeting="morning!")
    engine = _engine(
        tmp_path, page=page, max_requests=2,
        steps=[OPEN, say("m1"), wait(5), NOTHING, say("m2"), [("note", {"item": "R6", "verdict": "fail", "message": 1,
                                                                        "fact_id": None, "why": "太早了"})] + leave("walk_away"),
               OPEN, say("m3"), leave()],
    )
    model = engine.simuser._call
    assert await engine._run_session(_session()) is True
    # Between the two the window she walked away from receives what NEKO says; she sees it when she is back.
    assert await engine._run_session(_session(session_id="d01-evening", hours=12.5, kind="evening")) is True
    requests = [json.dumps(items, ensure_ascii=False) for items in model.requests]
    assert len(requests) == 9
    for before, after in zip(model.requests, model.requests[1:]):
        assert after[: len(before)] == before
        assert json.dumps(after, ensure_ascii=False).startswith(json.dumps(before, ensure_ascii=False)[:-1])
    # The system prompt leads every request, and the tools are the same every time.
    assert all(items[0] == {"role": "system", "content": engine.simuser.system_prompt} for items in model.requests)
    assert all(tools == model.tools[0] for tools in model.tools)
    # The file holds what the next request would send, item for item.
    on_disk = SimUserContext.load(engine.recorder.path(CONTEXT_FILE))
    assert on_disk.items == engine.simuser.context.items
    assert on_disk.items[: len(model.requests[-1])] == model.requests[-1]


async def test_what_she_left_behind_when_she_walked_away_is_what_she_sees_when_she_is_back(tmp_path):
    page = FakePage()
    engine = _engine(tmp_path, page=page, max_requests=3, steps=talk("m1", "m2", how="walk_away") + talk("m3"))
    assert await engine._run_session(_session()) is True
    # She walked away: the window stays open, nobody closes it for her.
    assert page.connected and page.log.count("close") == 0 and _events(engine, "window_left_open")
    # Until she is back the timer runs, nobody at the window, to the cap of the stay; nothing is answered.
    # She is back after less than half an hour, before the window would have been closed for her.
    assert await engine._run_session(_session(session_id="d01-late_morning", hours=1.0, kind="late_morning")) is True
    assert page.log.count("proactive") == 3 and page.sent == ["m1", "m2", "m3"]
    events = _events(engine, "proactive_request")
    assert [event["attended"] for event in events] == [False] * 3
    first_request = dt.datetime.fromisoformat(events[0]["sim_time"]).timestamp()
    sent_m2 = next(dt.datetime.fromisoformat(row["sim_time"]).timestamp() for row in engine.recorder.read_stream("conversation") if row["text"] == "m2")
    assert first_request - sent_m2 >= 20.0
    assert [event["requests"] for event in _events(engine, "proactive_cap_reached")] == [3]
    # When she sits down she is told how she left, what came after and when it stopped, and that it is the same window.
    block = blocks(engine)[1]
    assert "你没关窗口就走开了" in block and "你走开之后它发来 3 条（你现在才看到），最后一条是" in block
    assert "之后它没有再发" in block and "聊天窗口一直开着，还是你走开时那个" in block
    assert block.count("奈奈：are you there?") == 3
    # She comes back to the window she left: no new window, no new greeting.
    assert page.log.count("open") == 1 and results(engine)[4].startswith("[08:3")
    assert "聊天窗口本来就开着" in results(engine)[4]
    moments = engine.recorder.read_stream("simuser_moments")
    assert moments[0]["window_left_open"] is True and moments[1]["found"] == "open"


async def test_she_sees_what_it_said_while_she_waited_and_decides_whether_to_answer(tmp_path):
    page = FakePage()
    engine = _engine(tmp_path, page=page, max_requests=1, steps=[OPEN, say("m1"), wait(10), say("m2"), leave()])
    assert await engine._run_session(_session()) is True
    assert page.log.count("proactive") == 1 and page.sent == ["m1", "m2"]
    waited = results(engine)[2]
    assert waited.startswith("现在 ") and "这期间它发来：" in waited and "奈奈：are you there?" in waited
    rows = [row for row in engine.recorder.read_stream("conversation") if row["role"] == "user"]
    assert [row["trigger"] for row in rows] == ["open", "proactive"]
    wait_event = _events(engine, "her_wait")[0]
    assert (wait_event["minutes"], wait_event["at_screen"], wait_event["seconds_given"]) == (10.0, True, 600)


async def test_saying_nothing_lets_a_little_time_go_by(tmp_path):
    page = FakePage()
    engine = _engine(tmp_path, page=page, max_requests=None, steps=[OPEN, say("m1"), NOTHING, leave()])
    assert await engine._run_session(_session()) is True
    before = dt.datetime.fromisoformat(engine.recorder.read_stream("conversation")[-1]["sim_time"]).timestamp()
    assert "它没有再说什么" in results(engine)[2]
    assert 80.0 <= engine.stack.sim_epoch - before <= 120.0
    assert engine.recorder.read_stream("simuser_moments")[0]["said_nothing"] == 1


async def test_proactive_disabled_means_no_request_but_her_wait_still_passes(tmp_path):
    page = FakePage()
    engine = _engine(tmp_path, page=page, max_requests=None, steps=[OPEN, say("m1"), wait(5), leave()])
    assert await engine._run_session(_session()) is True
    assert "proactive" not in page.log
    assert "这期间它没有发消息" in results(engine)[2]


async def test_one_failed_send_is_hers_to_try_again_and_two_in_a_row_end_the_session(tmp_path):
    page = FakePage(fail_first_send=True)
    engine = _engine(tmp_path, page=page, max_requests=None, steps=[OPEN, say("m1"), say("m1 again"), leave()])
    assert await engine._run_session(_session()) is True
    assert engine._counts["turn_failures"] == 1 and page.sent == ["m1 again"]
    assert "这条没发出去" in results(engine)[1]

    class AlwaysFailing(FakePage):
        async def begin_text(self, text: str, *, images=None) -> str:
            raise FrontendError("session_failed")

    broken = AlwaysFailing()
    engine = _engine(tmp_path / "second", page=broken, max_requests=None, steps=[OPEN, say("a"), say("b"), leave()])
    assert await engine._run_session(_session()) is False
    assert engine._counts["turn_failures"] == 2
    assert broken.connected is False  # the page is closed even after a broken session
    assert "proactive" not in broken.log
    moment = engine.recorder.read_stream("simuser_moments")[0]
    assert (moment["how"], moment["ok"]) == ("gave_up", False)


async def test_a_reply_without_text_counts_as_a_failed_turn(tmp_path):
    class Mute(FakePage):
        async def reply_to(self, text: str, *, timeout: float = 0.0) -> Turn:
            return Turn(kind="reply", request_id="r", text="", statuses=["LLM_CONNECTION_EXHAUSTED"])

    engine = _engine(tmp_path, page=Mute(), max_requests=None)
    assert await engine._run_session(_session()) is False
    # Her messages were sent and are on record; there is no reply to record.
    assert [kind for _role, kind, _text in _conversation(engine)] == ["message", "message"]
    rows = engine.recorder.read_stream("conversation")
    assert [row["trigger"] for row in rows] == ["open", "no_reply"]
    failed = _events(engine, "reply_failed")
    assert failed and failed[0]["turn"]["statuses"] == ["LLM_CONNECTION_EXHAUSTED"]
    assert "它没有回复" in results(engine)[1]


async def test_every_message_of_a_proactive_burst_is_recorded(tmp_path):
    # One proactive request can come back as two messages. Both are on the
    # screen and in NEKO's history; the record used to stop at the first.
    class TwoMessagePage(FakePage):
        async def proactive_chat(self, *, enabled_modes, base_interval_seconds, now=None) -> dict:
            result = await super().proactive_chat(enabled_modes=enabled_modes, base_interval_seconds=base_interval_seconds)
            self._pushed.append(Turn(kind="unsolicited", text="look at this", end_marker="turn end"))
            return result

    engine = _engine(tmp_path, page=TwoMessagePage(), max_requests=1, steps=[OPEN, say("m1"), wait(15), leave()])
    assert await engine._run_session(_session()) is True
    proactive = [text for _role, kind, text in _conversation(engine) if kind == "proactive"]
    assert proactive == ["are you there?", "look at this"]
    assert "奈奈：are you there?" in results(engine)[2] and "奈奈：look at this" in results(engine)[2]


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
    assert await engine._run_session(_session()) is True
    rows = engine.recorder.read_stream("conversation")
    late = [row for row in rows if row["kind"] == "late_reply"]
    assert [(row["text"], row["request_id"]) for row in late] == [("sorry, here is the answer to m1", "r1")]
    assert not [row for row in rows if row["kind"] == "proactive"]
    assert engine._counts["assistant:late_reply"] == 1 and engine._counts["assistant:proactive"] == 0
    # She did see it: it came with the answer to her next message.
    assert "sorry, here is the answer to m1" in results(engine)[2]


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
    engine = _engine(tmp_path, page=page, max_requests=None, steps=talk("m1") + talk("m2"))
    first = _session()
    second = _session(session_id="d01-noon", hours=5, kind="noon")
    assert await engine._run_session(first) is True
    assert await engine._run_session(second) is True
    rows = engine.recorder.read_stream("conversation")
    late = [row for row in rows if row["text"] == "one more thing"]
    assert [(row["session_id"], row["kind"], row["taken_at"]) for row in late] == [("d01-morning", "proactive", "close")]
    greetings = [(row["session_id"], row["text"]) for row in rows if row["kind"] == "greeting"]
    assert greetings == [("d01-morning", "morning!"), ("d01-noon", "morning!")]
    # The half message is on record as cut off, and is in nobody's conversation.
    cut = _events(engine, "turn_cut_by_close")
    assert [(event["session_id"], event["turn"]["text"]) for event in cut] == [("d01-morning", "and anoth")]
    assert [(event["kind"], event["taken_at"]) for event in cut] == [("proactive", "close")]
    assert "and anoth" not in [row["text"] for row in rows]
    assert engine._counts["turns_cut_by_close"] == 1
    # She had closed the window: what came as it closed is not shown to her as missed.
    assert "one more thing" not in blocks(engine)[1]


async def test_a_page_that_failed_while_opening_is_closed_again(tmp_path):
    # The socket is up and the greeting requested; then the control channel
    # times out. The session fails -- and the window must not stay open for the
    # next session to walk into as if it had been there all along.
    page = FakePage(greeting="morning!")
    engine = _engine(tmp_path, page=page, max_requests=None, steps=[OPEN, OPEN, say("m1"), leave()])
    real_wait_quiet = engine.stack.wait_quiet
    failures = []

    async def wait_quiet(max_real_seconds=30.0) -> dict:
        if not failures:
            failures.append(1)
            raise httpx.ReadTimeout("control channel timed out")
        return await real_wait_quiet(max_real_seconds)

    engine.stack.wait_quiet = wait_quiet
    assert await engine._run_session(_session()) is False
    assert page.connected is False and page.log == ["open", "greeting_check", "close"]
    assert [event["event"] for event in engine.recorder.read_stream("events")][-2:] == ["open_failed", "page_closed"]
    assert "聊天窗口打不开" in results(engine)[0]
    # The greeting that was requested for the failed page is filed under it, not carried over.
    second = _session(session_id="d01-noon", hours=5, kind="noon")
    assert await engine._run_session(second) is True
    assert page.log[3:5] == ["open", "greeting_check"]
    rows = engine.recorder.read_stream("conversation")
    assert [row["trigger"] for row in rows if row["role"] == "user"] == ["open"]
    greetings = [(row["session_id"], row.get("taken_at")) for row in rows if row["kind"] == "greeting"]
    assert greetings == [("d01-morning", "close"), ("d01-noon", None)]
    assert "那次它一直没反应" in blocks(engine)[1]


async def test_bookkeeping_that_cannot_be_fetched_does_not_fail_the_session(tmp_path):
    page = FakePage()
    engine = _engine(tmp_path, page=page, max_requests=None)

    async def calls(since=0) -> dict:
        raise httpx.ConnectError("control channel is gone")

    engine.stack.calls = calls
    assert await engine._run_session(_session()) is True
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
    problems = [(event["step"], event["error"]) for event in _events(engine, "wind_down_failed")]
    assert [step for step, _error in problems] == ["collecting from the child", "closing the page"]
    assert problems[0][1].startswith("KeyError") and "will not close" in problems[1][1]
    # Recorded like any other event, with the simulated time it happened at.
    assert all(event["sim_time"].startswith("2027-03-01T") for event in _events(engine, "wind_down_failed"))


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

    engine = _engine(tmp_path, page=DroppedPage(), max_requests=None, steps=talk("m1"))
    await engine._run_session(_session())
    events = engine.recorder.read_stream("events")
    closed = [event for event in events if event["event"] == "page_closed"]
    assert [(event["closed_by"], event["server_close"]) for event in closed] == [("server", "1006")]
    cut = [event for event in events if event["event"].startswith("turn_cut")]
    # What was cut and where it was picked up is on the event: here a
    # proactive message, taken while the conversation was still going.
    assert [(event["event"], event["kind"], event.get("taken_at")) for event in cut] == [("turn_cut_by_server", "proactive", None)]
    assert engine._counts["turns_cut_by_server"] == 1 and engine._counts["turns_cut_by_close"] == 0


def _breaks_while_she_waits(engine: Engine, page: FakePage, *, then=None):
    """Make her ``wait`` end the run: what the window holds is pushed first, then fast-forward gives up."""

    async def idle(_session, _seconds, **_kwargs) -> int:
        if then is not None:
            then()
        raise EngineError("fast-forward made no progress")

    engine._idle = idle


async def test_a_run_that_stops_mid_session_still_files_what_the_window_held(tmp_path):
    # Fast-forward gives up while she waits. The run is over, but a message
    # that had arrived by then, and one cut off by the closing, are part of
    # what happened: they are filed under the session like at any close.
    page = FakePage()
    engine = _engine(tmp_path, page=page, max_requests=None, steps=[OPEN, say("m1"), wait(10)])
    session = _session()

    def pushed() -> None:
        page._pushed.append(Turn(kind="unsolicited", text="still there?", end_marker="turn end"))
        page._pushed.append(Turn(kind="unsolicited", text="I was go", error="connection closed mid-turn"))

    _breaks_while_she_waits(engine, page, then=pushed)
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
    assert "closing the page" not in [event.get("step") for event in events if event["event"] == "wind_down_failed"]


async def test_winding_down_after_a_session_closed_normally_records_nothing_twice(tmp_path):
    page = FakePage()
    engine = _engine(tmp_path, page=page, max_requests=None)
    assert await engine._run_session(_session()) is True
    assert engine._page_session is None
    conversation_before = len(engine.recorder.read_stream("conversation"))
    await engine._wind_down()
    assert len(_events(engine, "page_closed")) == 1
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
    session = _session()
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
    engine = _engine(tmp_path, page=page, max_requests=None, steps=[OPEN, say("m1"), wait(10)])
    real_net = engine.stack.net

    async def net() -> dict:
        page.log.append("figures")
        return await real_net()

    engine.stack.net = net
    _breaks_while_she_waits(engine, page)
    with pytest.raises(EngineError):
        await engine._run_session(_session())
    await engine._wind_down()
    assert page.log.index("close") < page.log.index("figures")


async def test_winding_down_asks_nothing_of_a_child_that_is_gone(tmp_path):
    page = FakePage()
    engine = _engine(tmp_path, page=page, max_requests=None, steps=[OPEN, say("m1"), wait(10)])
    asked: list[str] = []

    async def calls(since=0) -> dict:
        asked.append("calls")
        raise httpx.ConnectError("the child is gone")

    def gone() -> None:
        page._pushed.append(Turn(kind="unsolicited", text="still there?", end_marker="turn end"))
        engine.stack.alive = lambda: False  # the child dies while she waits
        engine.stack.calls = calls

    _breaks_while_she_waits(engine, page, then=gone)
    with pytest.raises(EngineError):
        await engine._run_session(_session())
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
    engine._page_session = _session()
    assert (await engine._wind_down())[0] == 0
    assert "aclose" in page.log and page.connected is False and engine.stack.stopped == 1
    # What the window held is not lost with the failed close: it comes out when the page is closed for good.
    rows = engine.recorder.read_stream("conversation")
    assert [(row["session_id"], row["kind"], row["text"], row["taken_at"]) for row in rows] == [
        ("d01-morning", "proactive", "still there?", "close")
    ]
    problems = [event["step"] for event in _events(engine, "wind_down_failed")]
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
    engine = _engine(tmp_path, page=page, max_requests=None, steps=[OPEN, say("m1", made_up=["小满今天穿了新鞋"]), leave()])
    with pytest.raises(Interrupted):
        await engine._run_session(_session())
    assert page.sent == ["m1"]
    assert _conversation(engine) == [("user", "message", "m1")]
    assert [entry.message for entry in engine.ledger.entries] == ["m1"]

    # A message that could not be sent is in neither: nothing was said.
    engine = _engine(
        tmp_path / "second", page=FakePage(fail_first_send=True), max_requests=None,
        steps=[OPEN, say("m1", made_up=["小满今天穿了新鞋"]), leave()],
    )
    assert await engine._run_session(_session()) is True
    assert _conversation(engine) == [] and engine.ledger.entries == []


async def test_a_run_that_stops_mid_session_lets_the_stack_settle_before_the_last_figures(tmp_path):
    # Closing the window makes the product end the session, which can take a
    # model call. Taken straight away, the figures would miss it.
    page = FakePage()
    engine = _engine(tmp_path, page=page, max_requests=None, steps=[OPEN, say("m1"), wait(10)])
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

    _breaks_while_she_waits(engine, page)
    with pytest.raises(EngineError):
        await engine._run_session(_session())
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
        engine.plan = [_session()]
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
    assert [event["during"] for event in _events(engine, "run_interrupted")] == ["run"]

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
    assert [event["during"] for event in _events(engine, "run_interrupted")] == ["wind_down"]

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
    assert [event["during"] for event in _events(engine, "run_interrupted")] == ["wind_down"]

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


# ------------------------------------------------------------- her own memory tests


def _told(engine: Engine, *fact_ids: str, day: int = 1) -> None:
    for fact_id in fact_ids:
        engine.ledger.record_fact(
            fact_id, sim_time=START, sim_day=day, session_id="earlier", turn_index=1, message=f"said {fact_id}",
        )


def _check(fact_id: str, text: str = "汤圆还好吗") -> list:
    return say(text, about=[fact_id], checking={"fact_id": fact_id, "expect": "她想听到的"})


async def test_her_test_of_its_memory_counts_like_a_probe_when_the_fact_was_told_long_enough_ago(tmp_path):
    engine = _engine(tmp_path, page=FakePage(), max_requests=None, steps=[OPEN, _check("p-cold"), leave()])
    engine.config.probes.min_age_days = 0
    _told(engine, "p-cold")
    assert await engine._run_session(_session()) is True
    row = next(row for row in engine.recorder.read_stream("conversation") if row["role"] == "user")
    probe = row["probe"]
    assert probe["fact_id"] == "p-cold" and probe["by"] == "simuser" and probe["for_day"] == 1 and probe["said_on_day"] == 1
    # The standard answer is what the ledger holds, not what she hoped to hear.
    assert probe["expected"] == engine.persona.facts_by_id["p-cold"].text and probe["her_expectation"] == "她想听到的"
    # A test tells nothing: the fact it asks about is not recorded as told again.
    assert row["revealed"] == [] and len(engine.ledger.entries) == 1
    assert engine._counts["probes_asked"] == 1 and engine._her_checks["d1"] == 1


@pytest.mark.parametrize(
    ("setup", "why"),
    [
        ("never told", "not_in_ledger"),
        ("told today", "too_recent"),
        ("taken back", "taken_back"),
    ],
)
async def test_her_test_of_its_memory_is_sent_and_not_scored_when_it_could_not_be_a_fair_one(tmp_path, setup, why):
    corrected = load_persona("xiaoman").corrections()[0]
    fact = corrected.supersedes if setup == "taken back" else "p-cold"
    engine = _engine(tmp_path, page=FakePage(), max_requests=None, steps=[OPEN, _check(fact), leave()])
    if setup == "told today":
        _told(engine, fact)
    elif setup == "taken back":
        # Told, and taken back since: the check of what was taken back comes before the check of age.
        _told(engine, fact, corrected.id)
    assert await engine._run_session(_session()) is True
    row = next(row for row in engine.recorder.read_stream("conversation") if row["role"] == "user")
    assert "probe" not in row and row["probe_not_scored"]["why"] == why
    assert engine._counts["probes_asked"] == 0 and engine._counts["simuser_checks_not_scored"] == 1


async def test_more_tests_in_a_day_than_the_cap_are_sent_and_not_scored(tmp_path, monkeypatch):
    monkeypatch.setattr(engine_module, "MAX_CHECKS_PER_DAY", 2)
    engine = _engine(tmp_path, page=FakePage(), max_requests=None, steps=[OPEN, _check("p-cold"), _check("p-cold"), _check("p-cold"), leave()])
    engine.config.probes.min_age_days = 0
    _told(engine, "p-cold")
    assert await engine._run_session(_session()) is True
    rows = [row for row in engine.recorder.read_stream("conversation") if row["role"] == "user"]
    assert [bool(row.get("probe")) for row in rows] == [True, True, False]
    assert rows[2]["probe_not_scored"]["why"] == "daily_cap"


# ---------------------------------------------------------------------- the safety net


async def test_a_message_too_long_is_not_sent_and_she_is_told_to_write_it_again(tmp_path):
    page = FakePage()
    engine = _engine(tmp_path, page=page, max_requests=None, steps=[OPEN, say("长" * 201), say("短的"), leave()])
    assert await engine._run_session(_session()) is True
    assert page.sent == ["短的"]
    assert "超过 200 字" in results(engine)[1] and engine._counts["simuser_too_long"] == 1


async def test_ids_she_cannot_know_of_are_not_recorded_and_what_she_made_up_gets_its_id_back(tmp_path):
    engine = _engine(
        tmp_path, page=FakePage(), max_requests=None,
        steps=[OPEN, say("今天加班", about=["p-cold", "d09-nonsense"], made_up=["小满今晚加班到十点"]), leave()],
    )
    assert await engine._run_session(_session()) is True
    seen = results(engine)[1]
    assert "d09-nonsense 不是你知道的事的 id" in seen
    assert "[improvised-1] 小满今晚加班到十点" in seen
    assert sorted(entry.fact_id for entry in engine.ledger.entries) == ["improvised-1", "p-cold"]
    row = next(row for row in engine.recorder.read_stream("conversation") if row["role"] == "user")
    assert row["unknown_fact_ids"] == ["d09-nonsense"] and row["revealed"] == ["p-cold"]


async def test_a_response_without_a_tool_call_gets_a_word_and_calls_after_leaving_get_a_result(tmp_path):
    engine = _engine(tmp_path, page=FakePage(), max_requests=None, steps=[[], OPEN, leave() + say("one more")])
    assert await engine._run_session(_session()) is True
    assert NO_TOOL_TEXT in blocks(engine)
    # Every call has its result, or the next request would be refused; the one after leaving was not carried out.
    assert results(engine)[-1] == "（没有做：你已经走了。）" and engine.front.sent == []
    calls = [item["call_id"] for item in engine.simuser.context.items if item.get("type") == "function_call"]
    answered = [item["call_id"] for item in engine.simuser.context.items if item.get("type") == "function_call_output"]
    assert calls == answered


async def test_at_the_cap_of_calls_she_is_told_she_has_to_go_and_the_window_is_closed_for_her(tmp_path, monkeypatch):
    monkeypatch.setattr(engine_module, "MAX_CALLS_PER_MOMENT", 4)
    note = [("note", {"item": "R4", "verdict": "fail", "message": None, "fact_id": None, "why": "又来了"})]
    page = FakePage()
    engine = _engine(tmp_path, page=page, max_requests=None, steps=[OPEN], then=lambda _items: note)
    assert await engine._run_session(_session()) is True
    assert blocks(engine)[-1].endswith("你有别的事了，不能再待了，聊天窗口关了。")
    assert page.connected is False and len(engine.recorder.read_stream("simuser_notes")) == 3
    moment = engine.recorder.read_stream("simuser_moments")[0]
    assert (moment["how"], moment["why"], moment["calls"]) == ("capped", "calls", 4)
    assert _events(engine, "moment_capped")[0]["why"] == "calls"


async def test_when_her_time_is_up_the_moment_ends_whatever_she_asked_for(tmp_path):
    # A morning moment lasts an hour at most; she asks to wait four.
    engine = _engine(tmp_path, page=FakePage(), max_requests=None, steps=[OPEN, wait(240), say("still here")])
    session = _session()
    assert await engine._run_session(session) is True
    assert engine.front.sent == []
    assert blocks(engine)[-1].endswith("你该出门了，不能再待了，聊天窗口关了。")
    assert _events(engine, "her_wait")[0]["seconds_given"] <= 3600
    assert engine.sim_now() - session.start <= dt.timedelta(minutes=61)


async def test_a_wait_in_the_same_response_as_other_calls_leaves_them_undone_once_her_time_is_up(tmp_path):
    # One response: a wait that uses up the rest of a morning, then a message. The message is not sent
    # after her time is up; it gets a result like every call, and she is told once all have theirs.
    engine = _engine(tmp_path, page=FakePage(), max_requests=None, steps=[OPEN, wait(240) + say("late")])
    assert await engine._run_session(_session()) is True
    assert engine.front.sent == []
    assert results(engine)[-1] == "（没有做：你得走了。）"
    tail = engine.simuser.context.items[-5:]
    assert [item.get("type") or item.get("role") for item in tail] == [
        "function_call", "function_call", "function_call_output", "function_call_output", "user",
    ]
    assert tail[-1]["content"].endswith("你该出门了，不能再待了，聊天窗口关了。")
    assert engine.recorder.read_stream("simuser_moments")[0]["how"] == "capped"


async def test_short_waits_one_after_another_do_not_keep_the_proactive_timer_from_firing(tmp_path):
    # The page's countdown goes on while she does one short thing after another: twelve waits of half
    # a minute see the requests one six-minute wait would, not none because each started the countdown over.
    page = FakePage()
    engine = _engine(tmp_path, page=page, max_requests=0, steps=[OPEN, say("m1")] + [wait(0.5)] * 12 + [leave()])
    engine.config.proactive.base_interval_seconds = 60.0
    assert await engine._run_session(_session()) is True
    assert page.log.count("proactive") >= 3
    # And no request comes within twenty seconds of her message, as on the page.
    first = _events(engine, "proactive_request")[0]
    assert dt.datetime.fromisoformat(first["sim_time"]).timestamp() - engine._last_user_message_epoch >= 20.0


async def test_a_moment_never_runs_into_the_next_session(tmp_path):
    engine = _engine(tmp_path, page=FakePage(), max_requests=None, steps=[OPEN, wait(240)])
    first = _session(kind="evening")
    nxt = _session(session_id="d01-noon", hours=1.0, kind="noon")
    engine.plan = [first, nxt]
    assert await engine._run_session(first) is True
    # The next session starts half an hour after this one; ten minutes are kept between them.
    assert engine.sim_now() <= nxt.start - dt.timedelta(minutes=10) + dt.timedelta(seconds=5)


async def test_a_failed_model_call_ends_her_moment_and_she_is_told_next_time(tmp_path):
    engine = _engine(
        tmp_path, page=FakePage(), max_requests=None,
        steps=[OPEN, say("m1"), LlmError("HTTP 500: boom")] + talk("m2"),
    )
    assert await engine._run_session(_session()) is False
    assert _events(engine, "simuser_failed") and engine._counts["simuser_failures"] == 1
    assert engine.front.connected is False
    assert await engine._run_session(_session(session_id="d01-evening", hours=12.5, kind="evening")) is True
    assert "你那次是被打断走开的" in blocks(engine)[1]


async def test_her_spending_stops_the_run_at_its_budget(tmp_path):
    engine = _engine(tmp_path, page=FakePage(), max_requests=None)
    engine._simuser_budget_usd = 0.000001
    with pytest.raises(StopRequested, match="budget"):
        await engine._run_session(_session())
    assert _events(engine, "simuser_budget_reached") and engine._stop_requested is True
    assert len(engine.simuser._call.requests) == 1


def test_the_budget_is_twenty_dollars_for_eighteen_days_and_in_proportion_otherwise():
    config = load_run_config("one_day")
    for days, expected in ((18, 20.0), (9, 10.0), (3, 3.33), (1, 1.11)):
        config.days = days
        assert engine_module.simuser_budget_usd(config) == pytest.approx(expected, abs=0.01)
    config.simuser.budget_usd = 7.5
    assert engine_module.simuser_budget_usd(config) == 7.5


async def test_her_calls_are_costed_with_the_cache_and_a_miss_is_counted(tmp_path):
    engine = _engine(tmp_path, page=FakePage(), max_requests=None)
    assert await engine._run_session(_session()) is True
    rows = engine.recorder.read_stream("simuser_calls")
    assert len(rows) == 4 and all(row["cache_write_tokens"] > 0 for row in rows)
    assert all(row["extra"]["context_items"] >= 2 for row in rows) and not any(row["cache_missed"] for row in rows)
    assert engine._simuser_usd == pytest.approx(sum(row["cost_usd"] for row in rows), abs=1e-5)
    # A call that reads back far less than the call before sent missed the cache.
    engine._on_simuser_call(LlmCallRecord(
        role="simuser", model="gpt-6.2-sol", ok=True, attempts=1, duration_ms=1, prompt_tokens=5000, cached_tokens=100,
        extra={"previous_prompt_tokens": 4800},
    ))
    assert engine._counts["simuser_cache_misses"] == 1 and _events(engine, "simuser_cache_miss")
    summary = engine_module.her_side_summary(
        engine.recorder.read_stream("simuser_calls"), engine.recorder.read_stream("simuser_moments"),
        engine.recorder.read_stream("conversation"),
    )
    assert summary["cache_misses"] == 1 and summary["messages"] == 2 and summary["messages_by_session"] == {"d01-morning": 2}
    assert summary["moments_by_how"] == {"close_window": 1} and summary["want_to_come_back"] == [[1, "morning", 3]]


# --------------------------------------------------------------------------- the floor


def _with_floor(engine: Engine, *, opens: int = 1, messages: int = 3, refusals: int = 3, plan=None) -> None:
    engine.config.simuser.floor_opens_per_day = opens
    engine.config.simuser.floor_messages_per_day = messages
    engine.config.simuser.floor_refusals = refusals
    engine.plan = plan if plan is not None else [_session()]


async def test_the_floor_has_her_open_the_window_on_a_day_she_has_not_and_marks_what_it_drew_out(tmp_path):
    engine = _engine(tmp_path, page=FakePage(), max_requests=None, steps=[say("hi"), OPEN, say("m1"), say("m2"), say("m3"), leave()])
    _with_floor(engine)
    assert await engine._run_session(_session()) is True
    assert blocks(engine)[0].endswith("你今天还没看过它，这会儿还是打开看一眼。")
    # Anything but opening the window is refused while it is closed.
    assert results(engine)[0] == "（你今天还没看过它，先打开看看。）" and engine.front.sent == ["m1", "m2", "m3"]
    rows = [row for row in engine.recorder.read_stream("conversation") if row["role"] == "user"]
    assert [row.get("floor") for row in rows] == ["opened"] * 3
    assert _events(engine, "floor_open") and not _events(engine, "floor_short")
    assert engine._her_days == {"1": {"opened": 1, "messages": 3}}


async def test_the_floor_keeps_her_until_the_day_has_its_messages_and_only_marks_what_came_after(tmp_path):
    engine = _engine(tmp_path, page=FakePage(), max_requests=None, steps=[OPEN, say("m1"), leave(), say("m2"), say("m3"), leave()])
    _with_floor(engine)
    engine._her_days = {"1": {"opened": 1, "messages": 0}}  # she had the window open earlier today
    assert await engine._run_session(_session()) is True
    assert "你今天还没看过它" not in blocks(engine)[0]
    assert results(engine)[2] == "（你还想再说几句。）" and results(engine)[-1].endswith("你关了聊天窗口。")
    rows = [row for row in engine.recorder.read_stream("conversation") if row["role"] == "user"]
    assert [row.get("floor") for row in rows] == [None, "kept", "kept"]
    kept = _events(engine, "floor_kept")
    assert [(event["said_today"], event["wanted"]) for event in kept] == [(1, 3)]
    moment = engine.recorder.read_stream("simuser_moments")[0]
    assert moment["floor"]["leave_refusals"] == 1 and moment["floor"]["short"] is False


async def test_the_floor_lets_her_go_after_its_refusals_and_says_it_fell_short(tmp_path):
    engine = _engine(tmp_path, page=FakePage(), max_requests=None, steps=[OPEN, say("m1"), leave(), leave(), leave()])
    _with_floor(engine, messages=10, refusals=2)
    assert await engine._run_session(_session()) is True
    assert results(engine)[2:] == ["（你还想再说几句。）", "（你还想再说几句。）", results(engine)[-1]]
    assert results(engine)[-1].endswith("你关了聊天窗口。")
    short = _events(engine, "floor_short")
    assert len(short) == 1 and short[0]["why"] == "she kept leaving" and short[0]["said_today"] == 1
    assert engine.recorder.read_stream("simuser_moments")[0]["floor"]["short"] is True


async def test_the_floor_is_only_in_the_last_moment_of_a_day_she_is_not_away_and_can_be_turned_off(tmp_path):
    first, last = _session(), _session(session_id="d01-evening", hours=12.5, kind="evening")
    engine = _engine(tmp_path, page=FakePage(), max_requests=None)
    _with_floor(engine, plan=[first, last])
    assert engine._floor_for(first) is None and engine._floor_for(last) is not None
    engine.config.app_closed.away_days = (1,)
    assert engine._floor_for(last) is None
    engine.config.app_closed.away_days = ()
    engine.config.simuser.floor_opens_per_day = engine.config.simuser.floor_messages_per_day = 0
    assert engine._floor_for(last) is None
    # What the floor goes by is kept by the checkpoint.
    engine._her_days = {"1": {"opened": 2, "messages": 7}}
    assert engine._her_checkpoint()["days"] == {"1": {"opened": 2, "messages": 7}}


async def test_each_part_of_the_floor_lets_go_on_its_own(tmp_path):
    # She will not open the window: the opening part gives up after its refusals; the messages part still
    # refuses her first leave with its own.
    engine = _engine(
        tmp_path, page=FakePage(), max_requests=None,
        steps=[wait(1), wait(1), wait(1), wait(1), leave(), leave(), leave(), leave()],
    )
    _with_floor(engine, messages=3, refusals=2)
    assert await engine._run_session(_session()) is True
    seen = results(engine)
    assert seen[:2] == ["（你今天还没看过它，先打开看看。）"] * 2 and seen[2].startswith("现在 ")
    assert seen[4:6] == ["（你还想再说几句。）"] * 2 and seen[-1].endswith("聊天窗口本来就没开着。")
    floor = engine.recorder.read_stream("simuser_moments")[0]["floor"]
    assert (floor["open_refusals"], floor["leave_refusals"], floor["short"]) == (2, 2, True)
    assert floor["gave_up"] == "she would not open the window; she kept leaving"


async def test_the_daily_count_of_openings_is_what_the_floor_goes_by(tmp_path):
    # Two openings a day are asked for; she opened once this moment and none before: not enough.
    engine = _engine(tmp_path, page=FakePage(), max_requests=None, steps=[OPEN, say("m1"), leave()])
    _with_floor(engine, opens=2, messages=0)
    assert await engine._run_session(_session()) is True
    assert engine.recorder.read_stream("simuser_moments")[0]["floor"]["short"] is True and _events(engine, "floor_short")


async def test_walking_away_from_a_window_that_is_not_open_is_just_leaving(tmp_path):
    engine = _engine(tmp_path, page=FakePage(), max_requests=3, steps=[leave("walk_away")] + talk("m1"))
    assert await engine._run_session(_session()) is True
    assert results(engine)[0].endswith("你走开了，聊天窗口没开着。") and "proactive" not in engine.front.log
    assert await engine._run_session(_session(session_id="d01-evening", hours=12.5, kind="evening")) is True
    assert "你走开了，聊天窗口没开着" in blocks(engine)[1] and "没关窗口" not in blocks(engine)[1]


async def test_the_time_she_left_is_when_she_walked_away_not_when_she_came_back(tmp_path):
    engine = _engine(tmp_path, page=FakePage(), max_requests=None, steps=talk("m1", how="walk_away") + talk("m2"))
    session = _session()
    await _away(engine, session, hours=1.0)
    left = dt.datetime.fromisoformat(next(e for e in engine.recorder.read_stream("events") if e["event"] == "her_leave")["sim_time"])
    assert dt.datetime.fromisoformat(engine._her["last_left"]) == left
    assert engine.sim_now() - left >= dt.timedelta(seconds=2900)


async def test_a_late_answer_that_comes_while_she_waits_is_what_she_sees_when_she_is_back(tmp_path):
    class LateWhileWaiting(FakePage):
        async def reply_to(self, text: str, *, timeout: float = 0.0) -> Turn:
            if len(self.sent) == 1:
                self.late = Turn(kind="reply", request_id="r1", text="the answer to m1, late")
                return Turn(kind="reply", request_id="r1", error="timeout", real_seconds=timeout)
            return await super().reply_to(text, timeout=timeout)

        def take_unsolicited(self) -> list[Turn]:
            # Nothing yet when the window opens or the message is given up on; it is there when she looks again.
            self.looks = getattr(self, "looks", 0) + 1
            late = getattr(self, "late", None)
            if late is not None and self.looks > 2:  # the greeting, the message given up on, then her wait
                self._pushed.append(late)
                self.late = None
            return super().take_unsolicited()

    page = LateWhileWaiting()
    page.late = None
    engine = _engine(tmp_path, page=page, max_requests=None, steps=[OPEN, say("m1"), wait(5), say("m2"), leave()])
    assert await engine._run_session(_session()) is True
    assert "the answer to m1, late" in results(engine)[2]
    rows = [row for row in engine.recorder.read_stream("conversation") if row["kind"] == "late_reply"]
    assert [row["request_id"] for row in rows] == ["r1"]
    # It answers her; it is not NEKO speaking first, and what she says next is not an answer to that.
    assert [row["trigger"] for row in engine.recorder.read_stream("conversation") if row["role"] == "user"] == ["open", "no_reply"]


async def test_a_window_the_server_dropped_is_wound_down_before_she_opens_it_again(tmp_path):
    class DroppedWhileIdle(FakePage):
        @property
        def window_open(self) -> bool:
            return "open" in self.log and self.log[-1] != "close"

    page = DroppedWhileIdle(greeting="hi again")
    engine = _engine(tmp_path, page=page, max_requests=None, steps=[OPEN, say("m1"), OPEN, say("m2"), leave()])
    real_reply = page.reply_to

    async def dropping(text, *, timeout=0.0):
        turn = await real_reply(text, timeout=timeout)
        if text == "m1":
            page.connected = False  # the socket went; the page object still holds the window
            page._pushed.append(Turn(kind="unsolicited", text="left behind", end_marker="turn end"))
        return turn

    page.reply_to = dropping
    assert await engine._run_session(_session()) is True
    assert page.log.count("open") == 2 and page.log.index("close") < len(page.log) - 1
    assert "重新打开了" in results(engine)[2] and page.sent == ["m1", "m2"]
    assert _events(engine, "page_reconnecting")
    assert [row["text"] for row in engine.recorder.read_stream("conversation")].count("left behind") == 1


def test_what_she_cost_before_a_resume_still_counts_against_the_budget(tmp_path):
    engine = _engine(tmp_path, page=FakePage())
    row = {"model": "gpt-6.2-sol", "prompt_tokens": 1_000_000, "cached_tokens": 0, "completion_tokens": 0, "cache_write_tokens": 0}
    engine.recorder.append("simuser_calls", row)
    cut = engine.recorder.dir / "discarded" / "01"
    cut.mkdir(parents=True)
    (cut / "simuser_calls.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    engine._resume_simuser = engine._her_checkpoint()
    engine._take_up_her_side()
    assert engine._simuser_usd == pytest.approx(4.0)


def test_the_summary_says_what_the_floor_did_and_when_there_is_too_little_to_compare():
    moments = [
        {"session_id": "a", "day": 1, "how": "close_window", "messages": 2, "opened": 1, "floor": {"need_open": True, "leave_refusals": 0, "short": False}},
        {"session_id": "b", "day": 2, "how": "close_window", "messages": 1, "opened": 1, "floor": {"need_open": False, "leave_refusals": 2, "short": True}},
        {"session_id": "c", "day": 3, "how": "left", "messages": 0, "opened": 0, "floor": {"need_open": True, "leave_refusals": 0, "short": True}},
    ]
    conversation = [
        {"role": "user", "kind": "message", "session_id": "a", "floor": "opened"},
        {"role": "user", "kind": "message", "session_id": "a"},
        {"role": "user", "kind": "message", "session_id": "b", "floor": "kept"},
        {"role": "assistant", "kind": "reply", "session_id": "b"},
    ]
    summary = engine_module.her_side_summary([], moments, conversation, planned_turns=7)
    # A moment the floor asked to open and she never did is not counted as opened; it is counted short.
    assert summary["floor"] == {
        "days": 3, "moments": 3, "opened": 1, "held": 1, "messages": 2, "messages_by_kind": {"opened": 1, "kept": 1}, "short": 2,
    }
    assert summary["messages"] == 3 and summary["material_short"] is True
    # A session she said nothing in is one of hers too.
    assert summary["messages_by_session"] == {"a": 2, "b": 1, "c": 0}
    assert engine_module.her_side_summary([], moments, conversation, planned_turns=6)["material_short"] is False


# ------------------------------------------------------------------- her side at a resume


async def test_what_the_checkpoint_keeps_of_her_takes_her_up_exactly_where_she_was(tmp_path):
    first = _engine(tmp_path, page=FakePage(), max_requests=3, steps=talk("m1", how="walk_away"))
    await _away(first, _session(), hours=2.0)
    kept = first._her_checkpoint()
    assert kept["context_items"] == len(first.simuser.context) and kept["between"]["last_how"] == "walk_away"
    assert len(kept["between"]["unseen"]) == 3

    # Taken up by another orchestrator on the same record: the same context, the same state between moments.
    second = Engine(first.config, run_dir=tmp_path / "run2", log=lambda _line: None)
    second.recorder, second.ledger, second.stack, second.front = first.recorder, first.ledger, FakeStack(), FakePage()
    her(second, talk("m2"), begin=False)
    second._resume_simuser = kept
    second._take_up_her_side()
    assert second.simuser.context.items == first.simuser.context.items
    assert second._her == first._her and second.simuser.shown_fact_ids == first.simuser.shown_fact_ids
    assert _events(second, "simuser_context_restored")[0]["matches_checkpoint"] is True
    # A context that is not the one the checkpoint kept is refused.
    second._resume_simuser = {**kept, "context_sha256": "0" * 64}
    with pytest.raises(EngineError, match="is not the one the checkpoint kept"):
        second._take_up_her_side()


def test_a_resume_is_refused_when_she_is_written_otherwise_than_the_run_began(tmp_path, monkeypatch):
    engine = _engine(tmp_path, page=FakePage())
    checkpoint = {"version": engine_module.CHECKPOINT_VERSION, "simuser": engine._her_checkpoint()}
    monkeypatch.setattr(engine_module.snapshots, "latest_resumable", lambda run_dir: (1, checkpoint))
    monkeypatch.setattr(engine_module, "plan_fingerprint", lambda plan, downtimes: "same")
    checkpoint["plan_fingerprint"], checkpoint["stream_offsets"] = "same", {}
    monkeypatch.setattr(engine_module.snapshots, "check_streams", lambda *args, **kwargs: None)
    engine._resumable_checkpoint()
    checkpoint["simuser"] = {**checkpoint["simuser"], "prompt_digest": "another"}
    with pytest.raises(EngineError, match="written as version"):
        engine._resumable_checkpoint()


# ------------------------------------------------------------- the ports and the child


def test_what_was_counted_before_a_resume_keeps_the_names_of_the_ports_of_then(tmp_path):
    engine = _engine(tmp_path, page=FakePage())
    engine._ports = {"main": 47911, "user_plugin": 47916}
    engine.layout = SimpleNamespace()
    names = engine._port_names()
    assert names == {47911: "main", 47916: "user_plugin"}
    # Taken up again, the run got another block of ports.
    second = _engine(tmp_path / "second", page=FakePage())
    second._earlier_port_names = {int(port): name for port, name in {str(port): name for port, name in names.items()}.items()}
    second._ports = {"main": 48911, "user_plugin": 48916}
    second._totals_done.update({"local_calls:47916": 3, "local_failed:47916": 3})
    second._totals_current = {"local_calls:48916": 5, "local_failed:48916": 5}
    assert second._local_calls_by_port() == [
        {"port": 47916, "service": "user_plugin", "calls": 3, "failed": 3, "started_by_sandbox": False},
        {"port": 48916, "service": "user_plugin", "calls": 5, "failed": 5, "started_by_sandbox": False},
    ]
    assert second._port_names() == {47911: "main", 47916: "user_plugin", 48911: "main", 48916: "user_plugin"}


def test_calls_to_this_machine_are_summed_per_port_under_the_service_each_port_was_planned_for(tmp_path):
    engine = _engine(tmp_path, page=FakePage())
    engine._ports = {"main": 47911, "user_plugin": 47916}
    engine._totals_done.update({"local_calls:47916": 3, "local_failed:47916": 3})
    engine._totals_current = {
        "loopback_calls": 12, "loopback_failed": 9, "local_calls:47911": 2, "local_calls:47916": 5, "local_failed:47916": 5,
        "local_calls:9": 1, "local_failed:9": 1, "local_calls:5555": 1,
    }
    assert engine._local_calls_by_port() == [
        {"port": 9, "service": "community (pointed at a dead address)", "calls": 1, "failed": 1, "started_by_sandbox": False},
        {"port": 5555, "service": "not in the port plan", "calls": 1, "failed": 0, "started_by_sandbox": False},
        {"port": 47911, "service": "main", "calls": 2, "failed": 0, "started_by_sandbox": True},
        {"port": 47916, "service": "user_plugin", "calls": 8, "failed": 8, "started_by_sandbox": False},
    ]


# ------------------------------------------------- the proactive timer while she is not writing


class _SpeakingPage(FakePage):
    """The backend speaks on every proactive request (``success`` and ``action == "chat"``)."""

    async def proactive_chat(self, *, enabled_modes, base_interval_seconds, now=None) -> dict:
        result = await super().proactive_chat(enabled_modes=enabled_modes, base_interval_seconds=base_interval_seconds)
        result["body"]["success"] = True
        return result


def _stops(engine: Engine) -> list[dict]:
    return _events(engine, "proactive_stopped")


def _walked_away(**kwargs) -> PlannedSession:
    return _session(**kwargs)


async def _away(engine: Engine, session: PlannedSession, *, hours: float = 3.0) -> None:
    """Her moment, and then ``hours`` from its start with nobody at the machine: the window stays as she left it.

    These are about the proactive timer over a long stretch: the window she
    walked away from is not closed for her meanwhile (that has tests of its own).
    """
    engine.config.routine.walk_away_linger_seconds = (24 * 3600.0, 24 * 3600.0)
    assert await engine._run_session(session) is True
    await engine._reach(session.start + dt.timedelta(hours=hours), why="test")


async def test_proactive_chat_stops_after_eight_unanswered_messages_like_the_page(tmp_path):
    page = _SpeakingPage()
    engine = _engine(tmp_path, page=page, max_requests=0, steps=talk("m1", how="walk_away"))  # no sandbox cap
    session = _walked_away()
    await _away(engine, session)
    assert page.log.count("proactive") == 8
    requests = _events(engine, "proactive_request")
    assert [event["unanswered"] for event in requests] == list(range(1, 9))
    stopped = _stops(engine)
    assert len(stopped) == 1 and stopped[0]["unanswered"] == 8
    # The window stays open; nothing more is asked.
    assert page.connected and engine.stack.sim_epoch - session.start.timestamp() >= 3 * 3600.0 - 1.0


async def test_requests_the_backend_did_not_speak_on_never_stop_the_timer(tmp_path):
    class PassingPage(FakePage):
        async def proactive_chat(self, *, enabled_modes, base_interval_seconds, now=None) -> dict:
            self.log.append("proactive")
            return {"status": 200, "body": {"success": True, "action": "pass", "reason_code": "PASS_MODEL_PASS"}}

    page = PassingPage()
    engine = _engine(tmp_path, page=page, max_requests=0, steps=talk("m1", how="walk_away"))
    await _away(engine, _session())
    assert page.log.count("proactive") > 8
    assert not _stops(engine)


async def test_proactive_chat_stops_when_the_next_request_would_be_thirty_minutes_after_the_first(tmp_path):
    page = _SpeakingPage()
    engine = _engine(tmp_path, page=page, max_requests=0, steps=talk("m1", how="walk_away"))
    engine.config.proactive.base_interval_seconds = 300.0  # every wait 300 s (jitter aside) until the doubling
    await _away(engine, _walked_away())
    requests = _events(engine, "proactive_request")
    stopped = _stops(engine)
    assert len(stopped) == 1 and stopped[0]["unanswered"] < 8
    first = dt.datetime.fromisoformat(requests[0]["sim_time"]).timestamp()
    last = dt.datetime.fromisoformat(requests[-1]["sim_time"]).timestamp()
    assert last - first < 30 * 60
    # It is on record when the request it held back would have come: thirty minutes or more after the first.
    assert dt.datetime.fromisoformat(stopped[0]["sim_time"]).timestamp() - first >= 30 * 60 - 1
    assert len(requests) == stopped[0]["unanswered"]


async def test_a_stop_is_recorded_even_when_the_sandbox_cap_is_reached_at_the_same_time(tmp_path):
    page = _SpeakingPage()
    engine = _engine(tmp_path, page=page, max_requests=8, steps=talk("m1", how="walk_away"))
    await _away(engine, _walked_away())
    assert page.log.count("proactive") == 8
    assert [event["unanswered"] for event in _stops(engine)] == [8]


async def test_a_pause_that_runs_past_the_thirty_minutes_stops_before_sending(tmp_path):
    page = _SpeakingPage()
    engine = _engine(tmp_path, page=page, max_requests=0, steps=talk("m1", how="walk_away"))
    calls = {"n": 0}
    original = engine._control_point

    async def pausing(where: str) -> None:
        await original(where)
        if where.startswith("idle in"):
            calls["n"] += 1
            if calls["n"] == 3:
                # The run was paused before the third request; simulated time went on by 31 minutes.
                await engine._advance(by=31 * 60.0, why="paused")

    engine._control_point = pausing
    await _away(engine, _walked_away())
    assert calls["n"] == 3
    requests = _events(engine, "proactive_request")
    assert len(requests) == 2
    first = dt.datetime.fromisoformat(requests[0]["sim_time"]).timestamp()
    assert all(dt.datetime.fromisoformat(event["sim_time"]).timestamp() - first < 30 * 60 for event in requests)
    assert len(_stops(engine)) == 1


async def test_only_a_message_she_really_sends_resets_the_unanswered_count(tmp_path):
    page = _SpeakingPage()
    # She waits at the screen and answers nothing: the count goes on over her waits and stops at eight.
    engine = _engine(
        tmp_path, page=page, max_requests=0,
        steps=[OPEN, say("m1"), wait(10), NOTHING, wait(15), wait(30), say("ok ok"), wait(1), leave()],
    )
    engine.plan = []
    assert await engine._run_session(_session(kind="evening")) is True
    unanswered = [event["unanswered"] for event in _events(engine, "proactive_request")]
    assert max(unanswered) == 8 and [event["unanswered"] for event in _stops(engine)] == [8]
    # Her message started the count over: the request after it is the first unanswered one again.
    sent_at = next(
        dt.datetime.fromisoformat(row["sim_time"]).timestamp() for row in engine.recorder.read_stream("conversation")
        if row["text"] == "ok ok"
    )
    after = [event for event in _events(engine, "proactive_request") if dt.datetime.fromisoformat(event["sim_time"]).timestamp() > sent_at]
    assert after and after[0]["unanswered"] == 1


async def test_with_the_rule_turned_off_the_sandbox_asks_like_the_page(tmp_path):
    page = _SpeakingPage()
    engine = _engine(tmp_path, page=page, max_requests=0, steps=talk("m1", how="walk_away"))
    engine.config.proactive.stop_when_unanswered = False
    await _away(engine, _session())
    assert page.log.count("proactive") > 8
    assert _stops(engine) == []


async def test_time_spent_setting_up_the_screen_counts_toward_the_thirty_minutes(tmp_path):
    page = _SpeakingPage()
    engine = _engine(tmp_path, page=page, max_requests=0, steps=talk("m1", how="walk_away"))
    slowed = {"done": False}
    original = engine._show_screen

    async def slow_screen(session, *, attended, touch=False):
        await original(session, attended=attended, touch=touch)
        if page.log.count("proactive") == 2 and not slowed["done"]:
            # Setting up the screen before the third request takes 31 simulated minutes.
            slowed["done"] = True
            await engine._advance(by=31 * 60.0, why="slow desktop")

    engine._show_screen = slow_screen
    await _away(engine, _walked_away())
    requests = _events(engine, "proactive_request")
    assert slowed["done"] is True
    assert len(requests) == 2
    assert len(_stops(engine)) == 1


# ------------------------------------------------------ the time a message takes her, and the world between


async def test_each_message_takes_her_a_drawn_time_on_the_simulated_clock_and_no_proactive_request_comes_into_it(tmp_path):
    started = time.monotonic()  # Before the engine first reads the stack's clock.
    page = FakePage()
    engine = _engine(tmp_path, page=page, max_requests=5, steps=[OPEN, say("m1"), say("m2" * 60), leave()])
    session = _session()
    assert await engine._run_session(session) is True
    # The engine's simulated clock runs at real speed between reads of the stack's clock, while
    # FakeStack's stands still, so each jump can be off by up to the real seconds the session took.
    real_seconds = time.monotonic() - started
    first, long = engine.turn_seconds(session, 1, "m1"), engine.turn_seconds(session, 2, "m2" * 60)
    # Drawn for that message of that moment: the same each time, from the bands, never less than typing it takes.
    assert first == engine.turn_seconds(session, 1, "m1") != engine.turn_seconds(session, 2, "m1")
    assert 20.0 <= first <= 480.0 and long >= 54.0
    typed = [row["jumped_seconds"] for row in engine.recorder.read_stream("advances") if row["why"] == "typing"]
    tolerance = 1.0 + real_seconds
    assert typed == [pytest.approx(first, abs=tolerance), pytest.approx(long, abs=tolerance)]
    # She was typing: the page asks nothing meanwhile, however long it took.
    assert page.log.count("proactive") == 0
    # Over many messages the bands come out as configured.
    drawn = [engine.turn_seconds(_session(session_id=f"d01-s{number}"), 1, "好") for number in range(400)]
    assert sum(1 for seconds in drawn if seconds <= 90.0) / len(drawn) == pytest.approx(0.65, abs=0.07)
    assert sum(1 for seconds in drawn if seconds > 240.0) / len(drawn) == pytest.approx(0.08, abs=0.04)


async def test_the_cap_of_a_stay_is_an_insurance_recorded_when_reached_and_her_message_begins_a_new_stay(tmp_path):
    page = FakePage()
    engine = _engine(
        tmp_path, page=page, max_requests=2,
        steps=[OPEN, say("m1"), wait(30, at_screen=False), say("m2"), wait(30, at_screen=False), leave()],
    )
    assert await engine._run_session(_session(kind="evening")) is True
    # Two requests in each stay, then the insurance holds the rest; each stay records it once.
    assert page.log.count("proactive") == 4
    reached = _events(engine, "proactive_cap_reached")
    assert [event["requests"] for event in reached] == [2, 2] and engine._counts["proactive_cap_reached"] == 2


async def test_a_resumed_run_puts_back_the_window_she_left_open_without_a_greeting_and_a_closed_lid(tmp_path):
    page = FakePage(greeting="hello")
    engine = _engine(tmp_path, page=page, max_requests=None, steps=talk("m1", how="walk_away"))
    session = _session()
    assert await engine._run_session(session) is True
    engine.layout = SimpleNamespace(record=engine.recorder.dir, root=tmp_path / "root")
    (tmp_path / "root" / "logs").mkdir(parents=True)
    checkpoint = engine._checkpoint(1)
    assert checkpoint["window_session"] == session.session_id and checkpoint["lid_closed"] is False
    # Taken up again: a new stack, the window opened again with no greeting asked for.
    second = _engine(tmp_path / "second", page=FakePage(greeting="hello again"), max_requests=None)
    second.plan = [session]
    second._resume_window, second._resume_lid = checkpoint["window_session"], True
    await second._put_back_what_was_open()
    assert second.front.connected and second.front.log == ["open"] and second._page_session == session
    assert _events(second, "window_put_back") and not second.awake and second.stack_up
    assert _events(second, "lid_put_back")


async def test_the_hours_the_stack_was_awake_leave_out_the_hours_it_was_off_or_asleep(tmp_path):
    engine = _engine(tmp_path, page=FakePage(), max_requests=None, steps=talk("m1", how="close_lid") + talk("m2", how="shutdown"))
    engine._awake_from = engine.sim_epoch()
    first, second = _session(), _session(session_id="d01-evening", hours=12.5, kind="evening")
    assert await engine._run_session(first) is True
    assert await engine._run_session(second) is True
    lid_at = dt.datetime.fromisoformat(_events(engine, "lid_closed")[0]["sim_time"]).timestamp()
    stopped_at = dt.datetime.fromisoformat(_events(engine, "app_stopped")[0]["sim_time"]).timestamp()
    awake = (lid_at - START.timestamp()) + (stopped_at - second.start.timestamp())
    assert engine._counts["awake_sim_seconds"] == pytest.approx(awake, abs=3)
    assert engine._awake_from is None and not engine.stack_up


async def test_a_window_the_server_drops_while_nobody_is_there_does_not_stop_time_short(tmp_path):
    class DropsAfterTheFirstRequest(FakePage):
        async def proactive_chat(self, *, enabled_modes, base_interval_seconds, now=None) -> dict:
            result = await super().proactive_chat(enabled_modes=enabled_modes, base_interval_seconds=base_interval_seconds)
            self.connected = False
            return result

    page = DropsAfterTheFirstRequest()
    engine = _engine(tmp_path, page=page, max_requests=0, steps=talk("m1", how="walk_away"))
    session = _session()
    await _away(engine, session, hours=3.0)
    # The timer stopped with the window; the rest of the way time went on all the same.
    assert page.log.count("proactive") == 1 and _events(engine, "page_lost_during_linger")
    assert engine.sim_epoch() >= (session.start + dt.timedelta(hours=3)).timestamp() - 1.0


async def test_a_window_put_back_after_a_resume_goes_on_with_its_timer_a_stopped_one_stays_stopped(tmp_path):
    page = _SpeakingPage()
    engine = _engine(tmp_path, page=page, max_requests=0, steps=talk("m1", how="walk_away"))
    session = _session()
    await _away(engine, session, hours=2.0)
    assert engine._timer.stopped and page.log.count("proactive") == 8
    engine.layout = SimpleNamespace(record=engine.recorder.dir, root=tmp_path / "root")
    (tmp_path / "root" / "logs").mkdir(parents=True)
    checkpoint = engine._checkpoint(1)
    assert checkpoint["window_timer"]["timer"]["stopped"] is True and checkpoint["window_timer"]["timer"]["unanswered"] == 8
    # Taken up again: the same window, still waiting for her, asks nothing more until she writes.
    second = _engine(tmp_path / "second", page=_SpeakingPage(), max_requests=0)
    second.plan = [session]
    second._resume_window, second._resume_timer = checkpoint["window_session"], checkpoint["window_timer"]
    second.stack.sim_epoch = engine.stack.sim_epoch
    second._note_clock(second.stack._clock())
    await second._put_back_what_was_open()
    assert second._timer.stopped and second._timer.unanswered == 8
    await second._reach(session.start + dt.timedelta(hours=4), why="test")
    assert second.front.log.count("proactive") == 0


async def test_whether_nekos_next_message_is_held_back_is_decided_when_its_time_comes_not_before(tmp_path):
    page = _SpeakingPage()
    engine = _engine(tmp_path, page=page, max_requests=0, steps=talk("m1", how="walk_away"))
    engine.config.proactive.base_interval_seconds = 300.0
    session = _walked_away()
    # She is back after 18 minutes: the thirty minutes are not up, the next request is not due yet.
    await _away(engine, session, hours=0.3)
    assert not engine._timer.stopped and _stops(engine) == []
    # Left longer, the stop comes when it comes.
    await engine._reach(session.start + dt.timedelta(hours=3), why="test")
    assert engine._timer.stopped and len(_stops(engine)) == 1


async def test_a_message_she_cannot_finish_typing_before_her_time_is_up_is_not_sent(tmp_path):
    page = FakePage()
    engine = _engine(tmp_path, page=page, max_requests=None, steps=[OPEN, say("m1"), leave()])
    session = _session()
    engine.plan = [session, _session(session_id="d01-noon", hours=0.5 + 15 / 60.0 + 10 / 60.0, kind="noon")]
    # Her time ends ten minutes before the next moment: fifteen minutes after she sat down; the message takes longer.
    engine.turn_seconds = lambda *_args: 1200.0
    assert await engine._run_session(session) is True
    assert page.sent == [] and results(engine)[1] == "（没发出去：还没打完你就得走了。）"
    assert _events(engine, "moment_capped")[0]["why"] == "time"



async def test_a_moment_the_calendar_cuts_short_ends_when_she_has_to_go(tmp_path):
    engine = _engine(tmp_path, page=FakePage(), max_requests=None)
    session = PlannedSession(session_id="d01-afternoon", day=1, kind="afternoon", start=START + dt.timedelta(hours=7),
                             busy_from=START + dt.timedelta(hours=7, minutes=20))
    engine.plan = [session]
    assert engine._moment_deadline(session, session.start) == session.busy_from.timestamp()


async def test_a_run_that_went_to_its_end_closes_the_window_she_left_open_as_its_end(tmp_path):
    engine = _engine(tmp_path, page=FakePage(), max_requests=None, steps=talk("m1", how="walk_away"))
    session = _session()
    assert await engine._run_session(session) is True
    await engine._wind_down(ended=True)
    closed = _events(engine, "page_closed")[-1]
    assert (closed["ending"], closed["ok"]) == ("run_end", True)


async def test_a_window_the_server_had_dropped_is_put_back_after_a_resume(tmp_path):
    page = FakePage()
    engine = _engine(tmp_path, page=page, max_requests=None, steps=talk("m1", how="walk_away"))
    session = _session()
    assert await engine._run_session(session) is True

    class Dropped(FakePage):
        @property
        def window_open(self) -> bool:
            return True

    dropped = Dropped()
    engine.front = dropped
    engine.layout = SimpleNamespace(record=engine.recorder.dir, root=tmp_path / "root")
    (tmp_path / "root" / "logs").mkdir(parents=True)
    checkpoint = engine._checkpoint(1)
    # Open but cut off: still the window she left, kept; it comes back connected, as the page reconnects after a restart.
    assert checkpoint["window_session"] == session.session_id and checkpoint["window_timer"] is not None
    second = _engine(tmp_path / "second", page=FakePage(), max_requests=None)
    second.plan, second._resume_window = [session], checkpoint["window_session"]
    await second._put_back_what_was_open()
    assert second.front.connected and second._page_session == session


async def test_a_dropped_window_keeps_its_timer_at_a_checkpoint_too(tmp_path):
    page = _SpeakingPage()
    engine = _engine(tmp_path, page=page, max_requests=0, steps=talk("m1", how="walk_away"))
    await _away(engine, _session(), hours=2.0)
    page.connected = False

    class Dropped(type(page)):
        @property
        def window_open(self) -> bool:
            return True

    page.__class__ = Dropped
    engine.layout = SimpleNamespace(record=engine.recorder.dir, root=tmp_path / "root")
    (tmp_path / "root" / "logs").mkdir(parents=True)
    kept = engine._checkpoint(1)["window_timer"]
    assert kept is not None and kept["timer"]["stopped"] is True
