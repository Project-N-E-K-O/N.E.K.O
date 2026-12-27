"""A program of another maker that uses the model the user set up with the host (design ``02``, section 7).

Its requests go by the host's forwarder: which of them are sent on, with what,
what is counted of them, and what of the user's own the program gets to see.
Against the fake agent of ``fake_acp.py``, which really asks the address it is
given, and a made up model service on the loopback.
"""

from __future__ import annotations

import asyncio
import dataclasses
import http.server
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from config import nekopower_settings
from nekopower.acp.account_book import AccountBook
from nekopower.acp.accounts import HOST, OWN, AccountWays, Forwarded, HostModelWay
from nekopower.acp.catalog import Detect, Found, Kind
from nekopower.acp.connection import AcpError
from nekopower.acp.driver import AcpLaunch, AcpRuntime
from nekopower.runtime.host import HostCallbacks
from nekopower.runtime.protocol import ModelConfig
from tests.unit.nekopower.fakes import Recorder
from tests.unit.nekopower.test_acp_driver import FAKE, make_spec

pytestmark = pytest.mark.integration_serial

KEY = "the-users-real-key"
KIND = Kind(id="fake", display="Fake", detect=Detect(names=("fake-acp",)), usage="context")


def _points(to: Forwarded) -> tuple[dict[str, str], dict[str, Any]]:
    return {"FAKE_ACP_MODEL_URL": to.url, "FAKE_ACP_MODEL_TOKEN": to.token, "FAKE_ACP_MODEL_INTERFACE": to.interface}, {}


WAYS = AccountWays(
    home={"FAKE_ACP_ACCOUNT": ""}, overrides=("FAKE_ACP_SEEN_KEY",),
    host_model=HostModelWay(interfaces=("chat", "messages"), points=_points, overrides=("FAKE_ACP_ELSEWHERE",)),
)


class Service:
    """A model service: what it was asked, how many at once, and what it says a request used."""

    def __init__(self) -> None:
        self.asked: list[dict[str, Any]] = []
        self.at_once = self.most = 0
        self.seconds = 0.0
        self.status = 200
        # Whether it says what a request used.
        self.tells = True
        self.words = "written"
        # Held before the last of an answer, which then never comes: it broke off, or was given up.
        self.holds: threading.Event | None = None
        self._lock = threading.Lock()
        service = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args: object) -> None:
                pass

            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                with service._lock:
                    service.asked.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body})
                    service.at_once += 1
                    service.most = max(service.most, service.at_once)
                time.sleep(service.seconds)
                data = service.answer(self.path.endswith("/messages"))
                with service._lock:
                    service.at_once -= 1
                self.send_response(service.status)
                self.send_header("content-type", "text/event-stream")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                if service.holds is not None:
                    # As far as the first words.
                    end = data.index(service.words.encode()) + len(service.words)
                    self.wfile.write(data[: data.index(b"\n\n", end) + 2])
                    self.wfile.flush()
                    service.holds.wait(20)
                    self.close_connection = True
                    return
                self.wfile.write(data)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def answer(self, messages: bool) -> bytes:
        """A whole answer, as both interfaces stream one."""
        if messages:
            usage = {"input_tokens": 10, "cache_read_input_tokens": 90, "cache_creation_input_tokens": 5, "output_tokens": 1}
            message = {
                "id": "msg_1", "type": "message", "role": "assistant", "model": "the-model", "content": [], "stop_reason": None,
                "stop_sequence": None, "usage": usage,
            }
            events: list[dict[str, Any]] = [
                {"type": "message_start", "message": message},
                {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
                {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": self.words}},
                {"type": "content_block_stop", "index": 0},
                {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 7}},
                {"type": "message_stop"},
            ]
            if not self.tells:
                events = [{name: value for name, value in event.items() if name != "usage"} for event in events]
                events[0] = {**events[0], "message": {**message, "usage": {"input_tokens": 0, "output_tokens": 0}}}
            return "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events).encode()
        usage = {"prompt_tokens": 100, "completion_tokens": 7, "total_tokens": 107, "prompt_tokens_details": {"cached_tokens": 90}}
        chunk = {"id": "chatcmpl-1", "object": "chat.completion.chunk", "created": 1, "model": "the-model"}
        chunks = [
            {**chunk, "choices": [{"index": 0, "delta": {"role": "assistant", "content": self.words}, "finish_reason": None}]},
            {**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            *([{**chunk, "choices": [], "usage": usage}] if self.tells else []),
        ]
        return ("".join(f"data: {json.dumps(each)}\n\n" for each in chunks) + "data: [DONE]\n\n").encode()


@pytest.fixture
def service() -> Iterator[Service]:
    made = Service()
    yield made
    made.server.shutdown()
    made.server.server_close()


class Desk:
    def __init__(self, tmp_path: Path, service: Service, host: Any = None, *, interface: str = "chat", kind: Kind = KIND) -> None:
        self.home = tmp_path / "agent-home"
        self.events = Recorder()
        self.model = ModelConfig(
            model="the-model", base_url=service.url if interface == "messages" else f"{service.url}/v1", api_key=KEY,
            provider_type="anthropic" if interface == "messages" else None,
        )
        everything = {
            **os.environ, "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost",
            "FAKE_ACP_HOME": str(self.home), "FAKE_ACP_SEEN_KEY": "the user's own", "FAKE_ACP_ELSEWHERE": "their settings",
        }
        self.root = tmp_path / "accounts"
        self.book = AccountBook(
            self.root, find=lambda _name: Found(command=(sys.executable, str(FAKE)), path=str(FAKE)),
            kinds={kind.id: kind}, ways={kind.id: WAYS}.get, environment=lambda: everything, window=lambda *_args: None,
        )
        self.runtime = AcpRuntime(
            self.events, host, name=kind.display, kind=kind, accounts=self.book, environment=everything,
            launch=lambda: AcpLaunch(argv=(sys.executable, str(FAKE)), env={}),
        )

    def spec(self, tmp_path: Path, session_id: str = "s1", **more: Any) -> Any:
        return make_spec(tmp_path, session_id, model=self.model, account=HOST, **more)

    def record(self, kind: str) -> list[dict[str, Any]]:
        try:
            lines = (self.home / "fake-record.jsonl").read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        return [row for row in map(json.loads, lines) if row["kind"] == kind]

    def statuses(self) -> list[int]:
        return [row["status"] for row in self.record("model-answer")]

    async def started(self, spec: Any) -> dict[str, Any]:
        position = len(self.events.events)
        await self.runtime.start(spec)
        return await self.events.wait_for(
            lambda event: event["type"] in ("started", "error") and event["session_id"] == spec.session_id, start=position
        )

    async def run(self, text: str, session_id: str = "s1", timeout: float = 30.0) -> dict[str, Any]:
        position = len(self.events.events)
        await self.runtime.prompt(session_id, text)
        return await self.events.wait_ended(session_id, timeout, start=position)


@pytest.fixture
async def desk(tmp_path: Path, service: Service):
    made: list[Desk] = []

    def make(host: Any = None, **options: Any) -> Desk:
        made.append(Desk(tmp_path, service, host, **options))
        return made[-1]

    yield make
    for item in made:
        await item.runtime.shutdown()
        await item.book.close()


async def test_what_it_asks_goes_to_the_users_model_with_their_key_and_is_counted(tmp_path: Path, desk, service: Service) -> None:
    driver = desk()
    await driver.started(driver.spec(tmp_path))
    ended = await driver.run('!ask {"words": "hello"}')
    assert ended["reason"] == "completed" and ended["text"] == "written"
    (asked,) = service.asked
    assert asked["path"] == "/v1/chat/completions" and asked["headers"]["authorization"] == f"Bearer {KEY}"
    assert asked["body"]["model"] == "the-model" and asked["body"]["messages"] == [{"role": "user", "content": "hello"}]
    (used,) = driver.events.of("usage")
    assert (used["input"], used["cache_read"], used["output"], used["model"]) == (10, 90, 7, "the-model")
    # How long the conversation is the program says itself: a request may be for something beside it.
    assert used["context_tokens"] == 0
    # For the same reason nothing is learned from it of how long the model's cache lasts.
    assert used["prefix_changed"] is True
    # Nor is it a sign that a run is at work: it may be told after the run it was made in.
    assert used["forwarded"] is True


async def test_one_that_speaks_messages_is_sent_on_as_it_came(tmp_path: Path, desk, service: Service) -> None:
    driver = desk(interface="messages")
    await driver.started(driver.spec(tmp_path))
    assert (await driver.run("!ask"))["text"] == "written"
    (asked,) = service.asked
    assert asked["path"] == "/v1/messages" and asked["headers"]["x-api-key"] == KEY and "authorization" not in asked["headers"]
    assert asked["headers"]["anthropic-beta"] == "a-feature" and asked["body"]["model"] == "the-model" and asked["body"]["max_tokens"] == 1000
    (used,) = driver.events.of("usage")
    assert (used["input"], used["cache_read"], used["cache_write"], used["output"]) == (10, 90, 5, 7)


async def test_it_sees_neither_the_key_nor_what_the_user_has_set_for_it_elsewhere(tmp_path: Path, desk, service: Service) -> None:
    driver = desk()
    await driver.started(driver.spec(tmp_path))
    # (The fake writes down what of its environment begins so.)
    assert driver.record("initialize")[-1]["env"] == {}
    await driver.run("!ask")
    # Nothing it wrote down has the key in it.
    kept = [path.read_text(encoding="utf-8", errors="replace") for base in (driver.home, driver.root) for path in base.rglob("*") if path.is_file()]
    assert kept and not any(KEY in text for text in kept)
    # A directory of its own, beside those of the accounts.
    assert (driver.root / "host-fake").is_dir()


async def test_each_session_has_a_process_of_its_own_and_its_token_ends_with_it(tmp_path: Path, desk, service: Service) -> None:
    driver = desk()
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
        await driver.started(driver.spec(tmp_path / name, f"s-{name}"))
    first, second = (driver.runtime._sessions[f"s-{name}"].process for name in ("a", "b"))
    assert first is not second and first.forwards and first.forwards != second.forwards
    await driver.run("!ask", "s-a")
    await driver.run("!ask", "s-b")
    assert [event["session_id"] for event in driver.events.of("usage")] == ["s-a", "s-b"]
    position = len(driver.events.events)
    await driver.runtime.close("s-a")
    await driver.events.wait_for(lambda e: e["type"] == "ended" and e["reason"] == "closed", start=position)
    for _ in range(300):
        if not first.connection.alive:
            break
        await asyncio.sleep(0.02)
    endpoint = driver.runtime.endpoint
    assert endpoint._process_of(first.forwards) is None and endpoint._process_of(second.forwards) == second.forwards
    assert driver.runtime._forwarder.route(first.forwards, "x") is None


async def test_what_it_left_running_asks_for_nobody_once_the_turn_is_over(tmp_path: Path, desk, service: Service) -> None:
    driver = desk()
    await driver.started(driver.spec(tmp_path))
    assert (await driver.run("!ask-later 0.6\n!say done"))["text"] == "done"
    for _ in range(300):
        if driver.statuses():
            break
        await asyncio.sleep(0.02)
    assert driver.statuses() == [402] and service.asked == [] and driver.events.of("usage") == []


async def test_only_so_many_are_under_way_at_once_and_the_others_wait(tmp_path: Path, desk, service: Service) -> None:
    from nekopower.dsh.forward import AT_ONCE

    service.seconds = 0.2
    driver = desk()
    await driver.started(driver.spec(tmp_path))
    ended = await driver.run('!ask {"times": 30}', timeout=60)
    assert ended["reason"] == "completed" and driver.statuses() == [200] * 30
    assert service.most <= AT_ONCE and len(driver.events.of("usage")) == 30


class Budget:
    """A host that lets a commission use so many requests, asks the user once, and then lets it hand over in so many more."""

    def __init__(self, allowed: int, answers: list[dict[str, Any] | None]) -> None:
        self.left, self.answers = allowed, answers
        self.asked: list[dict[str, Any]] = []
        self.handing_over: int | None = None

    async def __call__(self, session_id: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        del session_id
        self.asked.append(payload)
        if payload.get("ask"):
            answer = self.answers.pop(0)
            if answer is None:
                self.left += 100
            elif "notice" in answer:
                self.handing_over = 1
            return answer
        assert payload == {"forwarded": True, "told": self.handing_over is not None}
        if self.handing_over is not None:
            self.handing_over -= 1
            return None if self.handing_over >= 0 else {"stop": True}
        self.left -= 1
        return None if self.left >= 0 else {"ask": True}


async def test_at_the_limit_the_turn_is_stopped_the_user_asked_and_allowed_it_goes_on(tmp_path: Path, desk, service: Service) -> None:
    budget = Budget(1, [None])
    driver = desk(HostCallbacks(budget=budget))
    await driver.started(driver.spec(tmp_path))
    ended = await driver.run("!ask\n!ask\n!say not reached")
    assert ended["reason"] == "completed"
    # The one over the limit was not sent on; what its program says of that is nobody's to read.
    assert driver.statuses() == [200, 402] and len(service.asked) == 1
    assert "written" in json.dumps(driver.events.events) and "API Error" not in json.dumps(driver.events.events)
    assert [payload for payload in budget.asked if payload.get("ask")] == [{"forwarded": True, "ask": True}]
    # Told to go on, in a turn of its own: nothing has to be said again.
    prompts = driver.record("session/prompt")
    assert len(prompts) == 2 and (await driver.run("!ask"))["text"] == "written"


@pytest.mark.parametrize("over", ["shut down", "closed", "killed"])
async def test_a_session_ends_though_the_user_has_not_answered_whether_it_may_use_more(tmp_path: Path, desk, over: str) -> None:
    asked, given_up, all_there, waiting = asyncio.Event(), asyncio.Event(), asyncio.Event(), []

    async def budget(_session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not payload.get("ask"):
            # Several come to the limit at the same moment.
            waiting.append(payload)
            if len(waiting) == 4:
                all_there.set()
            await all_there.wait()
            return {"ask": True}
        asked.set()
        try:
            await asyncio.Event().wait()
        finally:
            given_up.set()
        raise AssertionError("nobody answers")

    driver = desk(HostCallbacks(budget=budget))
    await driver.started(driver.spec(tmp_path))
    await driver.runtime.prompt("s1", '!ask {"times": 4}')
    await asyncio.wait_for(asked.wait(), 20)
    process = driver.runtime._sessions["s1"].process
    began = time.monotonic()
    if over == "shut down":
        await asyncio.wait_for(driver.runtime.shutdown(), 20)
    elif over == "closed":
        await asyncio.wait_for(driver.runtime.close("s1"), 20)
    else:
        await asyncio.to_thread(process.connection.kill)
        await driver.events.wait_for(lambda event: event["type"] == "ended" and event["reason"] == "error")
    await asyncio.wait_for(given_up.wait(), 5)
    # Without waiting for as long as a close may take.
    assert time.monotonic() - began < driver.runtime._timeouts().close


@pytest.mark.parametrize("offline", [True, False])
async def test_a_model_that_refuses_is_not_told_as_a_sign_in_that_is_missing(tmp_path: Path, desk, offline: bool) -> None:
    driver = desk(kind=dataclasses.replace(KIND, asks_sign_in_offline=offline))
    await driver.started(driver.spec(tmp_path))
    ended = await driver.run('!error {"code": -32000, "message": "Authentication required"}')
    assert "AI Service" in ended["error"] and "Authentication required" in ended["error"] and "sign" not in ended["error"]
    # Nor where it refuses to begin. Of an account of its own it is the sign-in.
    error = AcpError(-32000, "Authentication required")
    assert "AI Service" in driver.runtime._refusal(error, HOST) and "not signed in" in driver.runtime._refusal(error, OWN)


async def test_refused_it_hands_over_in_one_more_turn_and_then_no_more(tmp_path: Path, desk, service: Service) -> None:
    budget = Budget(1, [{"notice": "[From the host] Hand over now."}])
    driver = desk(HostCallbacks(budget=budget))
    await driver.started(driver.spec(tmp_path))
    ended = await driver.run("!ask\n!ask")
    assert "Hand over now." in ended["text"] and len(service.asked) == 1
    # The one it has left for that is sent on, and the next is not.
    ended = await driver.run("!ask\n!ask")
    assert len(service.asked) == 2 and driver.statuses()[-1] == 402 and ended["reason"] == "aborted"


async def test_that_one_commission_was_handing_over_is_nothing_to_the_next(tmp_path: Path, desk, service: Service) -> None:
    budget = Budget(1, [{"notice": "[From the host] Hand over now."}])
    driver = desk(HostCallbacks(budget=budget))
    await driver.started(driver.spec(tmp_path))
    await driver.run("!ask\n!ask")
    session = driver.runtime._sessions["s1"]
    assert session.winding_up
    # More said to the same one: it is handing over still.
    await driver.run("!say so")
    assert session.winding_up
    position = len(driver.events.events)
    await driver.runtime.prompt("s1", "!say begun", opening=True)
    await driver.events.wait_ended("s1", 30, start=position)
    assert not session.winding_up


async def test_a_script_that_asks_a_hundred_times_uses_no_more_than_a_few_over_the_limit(tmp_path: Path, desk, service: Service) -> None:
    async def budget(_session_id: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        # As the host does: by what is counted so far.
        if payload.get("ask"):
            return {"notice": "Hand over."}
        return {"ask": True} if len(driver.events.of("usage")) >= 5 else None

    service.seconds = 0.05
    driver = desk(HostCallbacks(budget=budget))
    await driver.started(driver.spec(tmp_path))
    await driver.run('!ask {"times": 100}', timeout=60)
    # Those that were under way as the limit was reached: eight, however many it asks.
    assert 5 <= len(service.asked) <= 5 + 8


@pytest.mark.parametrize("interface", ["chat", "messages"])
async def test_what_a_service_does_not_tell_is_estimated_so_that_there_is_a_limit(tmp_path: Path, desk, service: Service, interface: str) -> None:
    service.tells = False
    driver = desk(interface=interface)
    await driver.started(driver.spec(tmp_path))
    await driver.run(f"!ask {json.dumps({'words': 'a word and another ' * 500})}")
    await driver.run('!ask {"words": "hello"}')
    much, little = driver.events.of("usage")
    assert 1_500 < much["input"] < 6_000 and 0 < little["input"] < 100 and 0 < little["output"] < 10
    # By what was written, however few pieces it came in.
    service.words = "a word and another " * 500
    await driver.run("!ask")
    assert 1_500 < driver.events.of("usage")[-1]["output"] < 6_000


async def test_what_was_used_is_counted_once_though_whoever_asked_hangs_up_as_it_is(monkeypatch) -> None:
    import httpx2 as httpx

    from nekopower.dsh import forward

    estimating, may_go_on, told = threading.Event(), threading.Event(), []

    def slowly(_cost: Any, _told: Any) -> dict[str, Any]:
        estimating.set()
        assert may_go_on.wait(20)
        return {"input_tokens": 5, "output_tokens": 2}

    async def let(_session_id: str) -> None:
        return None

    monkeypatch.setattr(forward._Cost, "estimated", slowly)
    answer = b'data: {"choices": [{"index": 0, "delta": {"content": "x"}}]}\n\ndata: [DONE]\n\n'
    forwarder = forward.ModelForwarder(
        lambda *used: told.append(used), gate=let, transport=httpx.MockTransport(lambda _request: httpx.Response(200, content=answer)),
    )
    forwarder.bind("p", forward.ANY_MODEL, "s1", ModelConfig(model="m", base_url="http://127.0.0.1:9/v1", api_key=KEY))
    gone = asyncio.Event()

    async def receive() -> dict[str, Any]:
        await gone.wait()
        return {"type": "http.disconnect"}

    async def send(_message: dict[str, Any]) -> None:
        return None

    asking = asyncio.ensure_future(forwarder.serve("p", json.dumps({"model": "x", "stream": True, "messages": []}).encode(), receive, send))
    await asyncio.to_thread(estimating.wait, 20)
    gone.set()
    await asyncio.sleep(0.05)
    may_go_on.set()
    await asyncio.wait_for(asking, 10)
    await forwarder.aclose()
    assert [(session, usage) for session, usage, _took in told] == [("s1", {"input_tokens": 5, "output_tokens": 2})]


@pytest.mark.parametrize(("over", "interface"), [
    ("killed", "chat"), ("killed", "messages"), ("closed", "chat"), ("closed", "messages"), ("killed between turns", "chat"),
])
async def test_what_was_under_way_as_the_session_ended_is_counted_before_its_end_is_told(
    tmp_path: Path, desk, service: Service, over: str, interface: str,
) -> None:
    service.holds, service.words = threading.Event(), "a word and another " * 50
    driver = desk(interface=interface)
    await driver.started(driver.spec(tmp_path))
    between = over == "killed between turns"
    # What it left running asked while its turn lasted, and is not answered yet as that is over.
    await driver.runtime.prompt("s1", "!ask-later 0\n!sleep 0.5\n!say done" if between else "!ask")
    session = driver.runtime._sessions["s1"]
    async with asyncio.timeout(20):
        # Its first words are here, and are read by now.
        while not service.asked or not driver.runtime._forwarder._under_way:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.3)
        if between:
            await driver.events.wait_for(lambda e: e["type"] == "ended" and e["reason"] == "completed")
            assert not session.in_turn and driver.runtime._forwarder._under_way
        if over != "closed":
            await asyncio.to_thread(session.process.connection.kill)
        else:
            await driver.runtime.close("s1")
        ended = await driver.events.wait_for(
            lambda e: e["type"] == "ended" and e["reason"] == ("closed" if over == "closed" else "error"),
        )
    service.holds.set()
    (used,) = driver.events.of("usage")
    assert used["seq"] < ended["seq"] and 100 < used["output"] < 400
    if interface == "messages":
        # What went in was told already: that is taken, and not estimated.
        assert (used["input"], used["cache_read"], used["cache_write"]) == (10, 90, 5)
    assert driver.runtime._forwarder._under_way == {}


async def test_a_request_given_up_before_it_is_answered_is_counted_for_what_was_sent(tmp_path: Path, desk, service: Service) -> None:
    service.seconds = 2
    driver = desk()
    await driver.started(driver.spec(tmp_path))
    await driver.runtime.prompt("s1", f"!ask {json.dumps({'words': 'a word and another ' * 500})}")
    async with asyncio.timeout(20):
        while not service.asked:
            await asyncio.sleep(0.01)
        await asyncio.to_thread(driver.runtime._sessions["s1"].process.connection.kill)
        await driver.events.wait_for(lambda event: event["type"] == "ended" and event["reason"] == "error")
    (used,) = driver.events.of("usage")
    assert 1_500 < used["input"] < 6_000 and used["output"] == 0


async def test_a_request_given_up_before_it_was_sent_is_not_counted() -> None:
    from nekopower.dsh import forward

    reached, told = asyncio.Event(), []

    async def says_nothing(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        # Of a secure connection nothing comes about: the request waits for that, and stays where it is.
        reached.set()
        await gone.wait()
        writer.close()

    async def let(_session_id: str) -> None:
        return None

    async def receive() -> dict[str, Any]:
        await reached.wait()
        await asyncio.sleep(0.2)
        return {"type": "http.disconnect"}

    async def send(_message: dict[str, Any]) -> None:
        return None

    gone = asyncio.Event()
    server = await asyncio.start_server(says_nothing, "127.0.0.1", 0)
    forwarder = forward.ModelForwarder(lambda *used: told.append(used), gate=let)
    forwarder.bind("p", forward.ANY_MODEL, "s1", ModelConfig(
        model="m", base_url=f"https://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1", api_key=KEY,
    ))
    body = json.dumps({"model": "x", "stream": True, "messages": [{"role": "user", "content": "a word " * 500}]}).encode()
    await asyncio.wait_for(forwarder.serve("p", body, receive, send), 10)
    gone.set()
    await forwarder.aclose()
    server.close()
    assert reached.is_set() and told == []


async def test_what_is_known_only_after_the_end_is_not_put_down_to_whoever_has_the_session_then(
    tmp_path: Path, desk, service: Service, monkeypatch, caplog,
) -> None:
    from nekopower.dsh import forward

    estimate, may_go_on, done = forward._Cost.estimated, threading.Event(), threading.Event()

    def slowly(*args: Any) -> dict[str, Any]:
        assert may_go_on.wait(30)
        done.set()
        return estimate(*args)

    monkeypatch.setattr(forward._Cost, "estimated", slowly)
    monkeypatch.setattr(nekopower_settings, "ACP_CLOSE_SECONDS", 0.5)
    service.holds = threading.Event()
    driver = desk()
    await driver.started(driver.spec(tmp_path))
    await driver.runtime.prompt("s1", "!ask")
    async with asyncio.timeout(20):
        while not driver.runtime._forwarder._under_way:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.3)
        # Its end does not wait for it for ever.
        await driver.runtime.close("s1")
        await driver.events.wait_for(lambda event: event["type"] == "ended" and event["reason"] == "closed")
    # The next commission of the session is at work by now.
    service.holds.set()
    service.holds = None
    await driver.started(driver.spec(tmp_path))
    may_go_on.set()
    async with asyncio.timeout(20):
        while driver.runtime._forwarder._under_way:
            await asyncio.sleep(0.01)
    assert done.is_set() and driver.events.of("usage") == [] and "known only after its end" in caplog.text
    # Its own are counted.
    await driver.run("!ask")
    assert len(driver.events.of("usage")) == 1


async def test_the_process_of_a_session_that_is_over_asks_for_nothing_more_though_it_takes_a_while_to_end(
    tmp_path: Path, desk, service: Service, monkeypatch,
) -> None:
    monkeypatch.setenv("FAKE_ACP_EXIT_SECONDS", "2")
    driver = desk()
    await driver.started(driver.spec(tmp_path))
    process = driver.runtime._sessions["s1"].process
    await driver.runtime.close("s1")
    await driver.events.wait_for(lambda event: event["type"] == "ended" and event["reason"] == "closed")
    # The next of that id is at a turn, and has room.
    await driver.started(driver.spec(tmp_path))
    await driver.runtime.prompt("s1", "!sleep 3")
    assert process.connection.alive
    request = urllib.request.Request(
        f"{driver.runtime._endpoint.model_url}/chat/completions", json.dumps({"model": "x", "messages": []}).encode(),
        {"authorization": f"Bearer {process.forwards}", "content-type": "application/json"},
    )
    with pytest.raises(urllib.error.HTTPError) as refused:
        await asyncio.to_thread(urllib.request.build_opener(urllib.request.ProxyHandler({})).open, request, None, 10)
    assert refused.value.code == 401 and service.asked == []


async def test_a_shutdown_waits_no_longer_than_a_close_for_what_is_still_being_counted(tmp_path: Path, desk, service: Service, monkeypatch) -> None:
    from nekopower.dsh import forward

    counting, may_go_on = threading.Event(), threading.Event()

    def never(*_args: Any) -> dict[str, Any]:
        counting.set()
        assert may_go_on.wait(60)
        return {}

    monkeypatch.setattr(forward._Cost, "estimated", never)
    monkeypatch.setattr(nekopower_settings, "ACP_CLOSE_SECONDS", 1.0)
    service.tells = False
    driver = desk()
    await driver.started(driver.spec(tmp_path))
    await driver.runtime.prompt("s1", "!ask")
    assert await asyncio.to_thread(counting.wait, 20)
    try:
        await asyncio.wait_for(driver.runtime.shutdown(), 10)
    finally:
        may_go_on.set()


async def test_an_answer_that_is_an_error_is_not_counted(tmp_path: Path, desk, service: Service) -> None:
    service.tells, service.status = False, 500
    driver = desk()
    await driver.started(driver.spec(tmp_path))
    await driver.run("!ask")
    assert driver.statuses() == [500] and driver.events.of("usage") == []


@pytest.mark.parametrize(("dialect", "agent"), [("kimi_code", "claude-code/0.1.0"), ("anthropic", None)])
def test_a_request_in_messages_has_what_its_provider_asks_of_the_hosts_own_client(dialect: str, agent: str | None) -> None:
    from nekopower.dsh.forward import prepare_messages

    model = ModelConfig(model="m", base_url="https://models.test/coding", api_key=KEY, provider_type="anthropic", api_protocol=dialect)
    address, headers, body = prepare_messages({"model": "x", "messages": []}, model, {"anthropic-beta": "a", "user-agent": "its own"})
    named = {name.lower(): value for name, value in headers.items()}
    assert address == "https://models.test/coding/v1/messages" and body["model"] == "m"
    assert named["x-api-key"] == KEY and named["anthropic-beta"] == "a"
    assert named["user-agent"] == agent if agent else named["user-agent"] not in ("", "its own", "claude-code/0.1.0")


async def test_where_the_host_cannot_say_whether_it_may_it_is_not_sent_on(tmp_path: Path, desk, service: Service) -> None:
    async def budget(_session_id: str, _payload: dict[str, Any]) -> None:
        raise RuntimeError("the ledger cannot be read")

    driver = desk(HostCallbacks(budget=budget))
    await driver.started(driver.spec(tmp_path))
    await driver.run("!ask")
    assert driver.statuses() == [503] and service.asked == []


async def test_time_and_messages_limit_those_on_the_users_own_account_only(tmp_path: Path, desk, service: Service, monkeypatch) -> None:
    from config import nekopower_settings

    monkeypatch.setattr(nekopower_settings, "ACP_WORK_LIMIT_MESSAGES", 1)
    asked: list[dict[str, Any]] = []

    async def budget(_session_id: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        asked.append(payload)
        return {"allow": True} if "work" in payload else None

    driver = desk(HostCallbacks(budget=budget))
    await driver.started(driver.spec(tmp_path))
    for _ in range(3):
        await driver.run("!ask")
    assert asked == [{"forwarded": True, "told": False}] * 3 and driver.events.of("work") == []
    await driver.started(make_spec(tmp_path, "s2", account=OWN))
    await driver.run("one", "s2")
    assert any("work" in payload for payload in asked)


@pytest.mark.parametrize("kind", ["claude-code", "opencode"])
@pytest.mark.parametrize(("dialect", "anthropic"), [("claude", True), ("anthropic", False), ("kimi_code", False), (None, False)])
async def test_only_the_provider_itself_is_taken_for_anthropic_and_not_whoever_speaks_as_it_does(
    tmp_path: Path, desk, service: Service, monkeypatch, dialect: str | None, anthropic: bool, kind: str,
) -> None:
    from nekopower.acp.accounts import ways_of

    seen: list[Forwarded] = []
    knows = ways_of(kind).host_model.knows_anthropic
    way = HostModelWay(interfaces=("messages",), points=lambda to: seen.append(to) or _points(to), knows_anthropic=knows)
    driver = desk(interface="messages")
    monkeypatch.setattr(driver.book, "host_way", lambda _kind: way)
    driver.model = driver.model.model_copy(update={"api_protocol": dialect, "context_window": 64_000})
    await driver.started(driver.spec(tmp_path))
    (to,) = seen
    assert to.anthropic is anthropic
    # Claude Code alone knows by itself how long an answer of those may get; OpenCode is told of them as of any other, and held to it.
    assert driver.runtime._forwarder.route(to.token, "any").held is not (anthropic and kind == "claude-code")
    # Any other is told how long a conversation and an answer may get: the program does not know its model.
    variables, _settings = ways_of("claude-code").host_model.points(to)
    assert (variables.get("CLAUDE_CODE_MAX_CONTEXT_TOKENS"), variables.get("CLAUDE_CODE_MAX_OUTPUT_TOKENS")) == (
        (None, None) if anthropic else ("64000", "8192")
    )


async def test_it_goes_on_where_it_was_once_the_host_has_started_again(tmp_path: Path, desk, service: Service) -> None:
    driver = desk()
    spec = driver.spec(tmp_path)
    await driver.started(spec)
    await driver.run("!ask")
    await driver.runtime.shutdown()
    assert (await driver.started(spec))["resumed"] is True
    assert (await driver.run("!ask"))["text"] == "written"
    # Whether it is the one to use from now on is for the host to say, which knows if the user took it.
    assert await driver.book.default(KIND.id) == OWN
    assert [account.id for account in await driver.book.accounts(KIND.id)] == [OWN]
