"""A second window joining a voice start, through the real endpoint and session manager.

Window A starts voice. Window B clicks the microphone while that start is still
running. On Duplex, B waits until it can really record. Every other voice takes
the microphone at once, as it always has. Either way one window must end up
heard, or the session must end. It may never stay open with nobody recording.
"""

import asyncio
import json
from types import SimpleNamespace

import pytest

import main_routers.websocket_router as websocket_router
from main_logic.core import client_bootstrap, lifecycle
from main_logic.core.client_bootstrap import ClientBootstrapCoordinator, duplex_selected
from main_logic.omni_realtime_client import OmniRealtimeClient
from main_routers import terminal_control
from tests.unit.session_handoff_harness import ConnectedSocket, ProviderClient, drain_manager, make_full_manager
from tests.unit.test_websocket_binary_audio import _install_protocol_endpoint


class Window(ConnectedSocket):
    """One page. Sends the frames that the shipped frontend sends."""

    client = "test"

    def __init__(self, name):
        super().__init__()
        self.name = name
        self.closed = False
        self.inbox = asyncio.Queue()
        self.query_params = {"tid": "terminal", "pid": "page"}

    async def accept(self):
        pass

    async def receive(self):
        return await self.inbox.get()

    async def close(self, code=1000, reason=None):
        self.closed = True

    def push(self, **message):
        self.inbox.put_nowait({"type": "websocket.receive", "text": json.dumps(dict(message, window=self.name))})

    def leave(self):
        self.inbox.put_nowait({"type": "websocket.disconnect", "code": 1000})

    def start(self, *, independent, request_id=None):
        self.push(action="start_session", input_type="audio", request_id=request_id or self.name,
                  independent_asr_enabled=independent)

    def sync(self, generation, *, owner="core", muted=False):
        self.control("lease_sync", generation, owner=owner, hard_muted=muted, focus_suppressed=False)

    def control(self, event, generation, **state):
        self.push(action="voice_input_control", event=event, lease_generation=generation, engaged=True, **state)

    def speak(self):
        self.push(action="stream_data", input_type="audio", sample_rate_hz=16_000, data=[1, -1] * 80)

    def fail(self, *, device=True, request_id=None):
        self.push(action="end_session", failed_start_request_id=request_id or self.name,
                  **({"capture_failed": True} if device else {}))

    def got(self, kind, request_id=None):
        return any(m.get("type") == kind and m.get("request_id") == (request_id or self.name) for m in self.messages)


async def until(predicate):
    async with asyncio.timeout(3):
        while not predicate():
            await asyncio.sleep(0.005)


@pytest.fixture
async def stage(monkeypatch):
    terminal_control.reset_for_tests()
    manager, _, clients = await make_full_manager(monkeypatch)
    heard = []

    async def stream(message):
        if manager.is_active and manager._voice_input_accepts_pcm():
            heard.append(message["window"])

    manager.stream_data = stream
    selecting = asyncio.Event()
    selecting.set()
    prompt_parts = manager._build_initial_prompt_parts

    async def held_prompt():
        await selecting.wait()
        return await prompt_parts()

    manager._build_initial_prompt_parts = held_prompt
    a, b = Window("a"), Window("b")
    _install_protocol_endpoint(monkeypatch, manager=manager, websocket=a)
    monkeypatch.setattr(websocket_router, "get_session_manager", lambda: {"cat": manager})
    tasks = []

    def open_window(window):
        tasks.append(asyncio.create_task(websocket_router.websocket_endpoint(window, "cat")))
        return tasks[-1]

    def choose_duplex():
        config = manager._config_manager
        config.core["CORE_API_TYPE"] = config.model["api_type"] = "gemini"
        config.model["model"] = "gemini-live-duplex-1"
        manager._read_asr_config = lambda: SimpleNamespace(slot_may_override=False)
        monkeypatch.setattr(lifecycle.OmniRealtimeClient, "_is_gemini_duplex", True, raising=False)

    async def both_click(phase, *, independent=False):
        """Return once B has clicked and A's start is still in the given phase."""
        if phase == "selecting":
            selecting.clear()
        a.task = open_window(a)
        a.start(independent=independent)
        await until(lambda: manager._starting_session_count > 0 and manager._voice_lease_connection_id)
        a.sync(1)
        if phase != "selecting":
            await until(lambda: clients and clients[0].connect_entered.is_set())
        if phase == "active":
            clients[0].allow_connect.set()
            await until(lambda: a.got("session_started"))
        b.task = open_window(b)
        b.start(independent=independent)
        await until(b.inbox.empty)
        await asyncio.sleep(0.02)

    async def finish_start(answered=b):
        selecting.set()
        await until(lambda: clients)
        clients[0].allow_connect.set()
        await until(lambda: answered.got("session_started"))

    async def a_leaves():
        a.leave()
        await a.task

    allow_text = asyncio.Event()

    class TextClient(ProviderClient):
        async def connect(self, *_args, **_kwargs):
            await allow_text.wait()

    monkeypatch.setattr(lifecycle, "OmniOfflineClient", TextClient)

    def open_text():
        """The server greets in text, as it does without any window asking."""
        tasks.append(asyncio.create_task(manager.start_session(b, input_mode="text")))
        return tasks[-1]

    yield SimpleNamespace(
        manager=manager, clients=clients, heard=heard, a=a, b=b,
        open_window=open_window, open_text=open_text, allow_text=allow_text,
        choose_duplex=choose_duplex, both_click=both_click, finish_start=finish_start, a_leaves=a_leaves,
    )
    a.leave()
    b.leave()
    selecting.set()
    allow_text.set()
    await drain_manager(manager, clients, *tasks)
    terminal_control.reset_for_tests()


def running(stage):
    return stage.manager.is_active and stage.manager.session is not None


async def answered(window):
    """Let this window's queued frames finish before looking at the result."""
    window.push(action="ping")
    await until(lambda: any(m.get("type") == "pong" for m in window.messages))
    await asyncio.sleep(0.02)


# Ordinary voice: nothing here may wait, hand off or scope its cleanup.


@pytest.mark.asyncio
@pytest.mark.parametrize("independent", [False, True])
@pytest.mark.parametrize("phase", ["selecting", "connecting"])
async def test_ordinary_second_window_takes_the_microphone_at_once(stage, phase, independent):
    begin = stage.manager._begin_voice_input_connection
    owners = []
    stage.manager._begin_voice_input_connection = lambda connection: (owners.append(connection), begin(connection))[1]
    await stage.both_click(phase, independent=independent)
    await until(lambda: len(set(owners)) == 2)
    assert stage.manager._starting_session_count > 0  # A's start is still running.
    await stage.finish_start()
    stage.b.sync(1)
    if not independent:  # No recognizer runs here, so that route stays blocked.
        stage.b.speak()
        await until(lambda: stage.heard == ["b"])
    await answered(stage.b)
    assert running(stage)


@pytest.mark.asyncio
@pytest.mark.parametrize("request_id", ["b", "stale"])
@pytest.mark.parametrize("device", [True, False])
@pytest.mark.parametrize("phase", ["selecting", "connecting"])
async def test_ordinary_failed_window_ends_the_voice_session(stage, phase, device, request_id):
    await stage.both_click(phase)
    if device:
        await stage.finish_start()
    stage.b.fail(device=device, request_id=request_id)
    await until(lambda: stage.manager._starting_session_count == 0 and not running(stage))


@pytest.mark.asyncio
async def test_ordinary_start_is_not_mistaken_for_the_duplex_session_it_replaces(stage, monkeypatch):
    """The user picked another model. The old session is still closing."""
    manager, config = stage.manager, stage.manager._config_manager
    before = dict(config.core), dict(config.model)
    stage.choose_duplex()
    stage.a.task = stage.open_window(stage.a)
    stage.a.start(independent=False)
    await until(lambda: stage.clients)
    await stage.finish_start(stage.a)
    old = manager.session
    old._is_gemini_duplex = True
    config.core, config.model = before
    monkeypatch.setattr(lifecycle.OmniRealtimeClient, "_is_gemini_duplex", False)
    owner = manager._voice_lease_connection_id
    async with manager.lock:  # The old session cannot be put away yet.
        stage.a.push(action="pause_session")
        stage.a.start(independent=False, request_id="a2")
        await until(lambda: manager._starting_session_count > 0)
        stage.b.task = stage.open_window(stage.b)
        stage.b.start(independent=False)
        await until(lambda: manager._voice_lease_connection_id not in (None, owner))
        assert manager.session is old and not stage.b.got("session_failed")
    await until(lambda: len(stage.clients) == 2)
    stage.clients[1].allow_connect.set()
    await until(lambda: running(stage))
    stage.b.sync(1)
    stage.b.speak()
    await until(lambda: stage.heard == ["b"])


def break_lookup(stage, monkeypatch, how):
    """Settings answer with an error, or never answer at all."""
    async def broken(*_args, **_kwargs):
        if how == "raises":
            raise OSError("settings unavailable")
        await asyncio.Event().wait()

    if how == "raises":  # The start itself still reads its own settings.
        monkeypatch.setattr(client_bootstrap, "duplex_selected", broken)
    else:
        stage.manager._config_manager.aget_core_config = broken


@pytest.mark.asyncio
@pytest.mark.parametrize("duplex", [True, False])
async def test_second_window_lets_a_slow_settings_read_finish(stage, monkeypatch, duplex):
    """Until the model is known, nobody may take the microphone from a Duplex start."""
    if duplex:
        stage.choose_duplex()
    known = asyncio.Event()

    async def slow(host):
        await known.wait()
        return await duplex_selected(host)

    monkeypatch.setattr(client_bootstrap, "duplex_selected", slow)
    begin = stage.manager._begin_voice_input_connection
    owners = []
    stage.manager._begin_voice_input_connection = lambda connection: (owners.append(connection), begin(connection))[1]
    await stage.both_click("selecting")
    assert len(set(owners)) == 1
    known.set()
    await answered(stage.b)
    assert len(set(owners)) == (1 if duplex else 2)
    await stage.finish_start()
    stage.b.sync(1)
    stage.b.speak()
    await until(lambda: stage.heard == ["b"])
    assert running(stage)


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["raises", "hangs"])
@pytest.mark.parametrize("action", ["failed_start", "pause_session"])
async def test_broken_settings_never_hold_up_a_stop(stage, monkeypatch, how, action):
    break_lookup(stage, monkeypatch, how)
    await stage.both_click("selecting")
    if action == "failed_start":
        stage.b.fail(device=False)
    else:
        stage.b.push(action=action)
    await until(lambda: stage.manager._starting_session_count == 0 and not running(stage))


@pytest.mark.asyncio
@pytest.mark.parametrize("env", [None, "NEKO_GEMINI_LIVE_DUPLEX", "NEKO_GEMINI_LIVE_1"])
@pytest.mark.parametrize(("api_type", "model", "custom", "always"), [
    ("gemini", "gemini-3.8-live", False, None),  # Only the trial switch picks Duplex.
    ("gemini", "gemini-3.8-live", True, False),
    ("gemini", "gemini-live-duplex-1", True, True),
    ("gemini", "models/Gemini-Live-Duplex-1", False, True),
    ("gemini", "gemini-live-1", False, False),
    ("free", "gemini-live-duplex-1", False, False),
    ("openai", "gpt-realtime-2.1", False, False),
    ("qwen", "test", False, False),
])
async def test_early_answer_matches_the_client_that_gets_built(stage, monkeypatch, env, api_type, model, custom, always):
    for name in ("NEKO_GEMINI_LIVE_DUPLEX", "NEKO_GEMINI_LIVE_1"):
        monkeypatch.delenv(name, raising=False)
    if env:
        monkeypatch.setenv(env, "1")
    manager = stage.manager
    config = manager._config_manager.model
    config.update(api_type=api_type, model=model, is_custom=custom, base_url="")
    manager.core_api_type = api_type
    client = ClientBootstrapCoordinator.for_manager(manager).create_realtime_client(
        OmniRealtimeClient, realtime_config=dict(config), tool_definitions=[], noise_reduction_enabled=False,
    )
    expected = env == "NEKO_GEMINI_LIVE_DUPLEX" if always is None else always
    assert client._is_gemini_duplex is expected
    assert await duplex_selected(manager) is expected


# Duplex: B waits, and A keeps recording until B can.


PHASES = ["selecting", "connecting", "active"]


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("first", ["lease", "opening_device", "audio", "audio_after_reconnect"])
async def test_duplex_second_window_is_heard_after_the_recorder_leaves(stage, phase, first):
    stage.choose_duplex()
    await stage.both_click(phase)
    await stage.finish_start()
    # B now opens its device. The browser prompt can take seconds.
    await stage.a_leaves()
    if first == "audio_after_reconnect":
        stage.manager.session._connection_generation = 7
        first = "audio"
    if first == "opening_device":
        stage.b.sync(1, owner="none")
    if first != "audio":
        stage.b.sync(2)
        # The state itself must land. Audio alone would only guess that
        # this window is unmuted.
        await until(lambda: stage.manager._voice_lease_generation == 2)
    stage.b.speak()
    await until(lambda: stage.heard == ["b"])
    stage.b.speak()
    await until(lambda: stage.heard == ["b", "b"])
    assert running(stage) and not stage.b.closed


@pytest.mark.asyncio
@pytest.mark.parametrize("device", [True, False])
@pytest.mark.parametrize(("phase", "left"), [
    ("selecting", "while_waiting"), ("connecting", "while_waiting"),
    *((phase, left) for phase in PHASES for left in ("after_the_answer", "after_a_reconnect")),
])
async def test_duplex_failure_ends_the_session_after_the_recorder_left(stage, phase, left, device):
    stage.choose_duplex()
    await stage.both_click(phase)
    if left == "while_waiting":
        await stage.a_leaves()
    await stage.finish_start()
    if left != "while_waiting":
        await stage.a_leaves()
        stage.b.sync(1, owner="none")
    if left == "after_a_reconnect":
        stage.manager.session._connection_generation = 7
    stage.b.fail(device=device)
    await until(lambda: not running(stage))


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["selecting", "connecting"])
async def test_duplex_giving_up_after_the_recorder_left_ends_the_start(stage, phase):
    stage.choose_duplex()
    await stage.both_click(phase)
    await stage.a_leaves()
    stage.b.fail(device=False)
    await until(lambda: stage.manager._starting_session_count == 0)
    assert not running(stage)


@pytest.mark.asyncio
@pytest.mark.parametrize("text_starts", [False, True])
@pytest.mark.parametrize("first", ["lease", "audio"])
async def test_duplex_window_learns_that_the_recorder_stopped_voice(stage, first, text_starts):
    stage.choose_duplex()
    await stage.both_click("active")
    await stage.finish_start()
    stage.a.push(action="pause_session")
    await until(lambda: not running(stage))
    if text_starts:
        stage.open_text()
        await until(lambda: stage.manager._starting_session_count > 0)
    owner = stage.manager._voice_lease_connection_id
    stage.b.messages.clear()
    # The browser granted the microphone after voice was already over.
    stage.b.sync(2) if first == "lease" else stage.b.speak()
    await until(lambda: any(m.get("type") == "session_ended_by_server" for m in stage.b.messages))
    # More frames are already on their way before the page hears that.
    stage.b.speak()
    stage.b.sync(3)
    stage.b.speak()
    stage.b.fail()
    stage.b.speak()
    await answered(stage.b)
    assert not stage.heard and stage.manager._voice_lease_connection_id == owner
    assert not stage.b.got("session_started")
    assert sum(m.get("type") == "session_ended_by_server" for m in stage.b.messages) == 1
    # Asking for voice again is a fresh start, not the refused offer.
    stage.b.start(independent=False, request_id="again")
    if not text_starts:
        await until(lambda: stage.manager._voice_lease_connection_id not in (None, owner))


@pytest.mark.asyncio
@pytest.mark.parametrize("started", [True, False])
@pytest.mark.parametrize("device", [True, False])
@pytest.mark.parametrize("reporter", ["a", "b"])
async def test_duplex_late_report_leaves_the_text_that_replaced_voice(stage, monkeypatch, reporter, device, started):
    """The page reports its microphone after voice ended and a greeting opened text."""
    stage.choose_duplex()
    if reporter == "a":
        stage.a.task = stage.open_window(stage.a)
        stage.a.start(independent=False)
        await until(lambda: stage.clients and stage.clients[0].connect_entered.is_set())
        await stage.finish_start(stage.a)
    else:
        await stage.both_click("connecting")
        await stage.finish_start()
    window = getattr(stage, reporter)
    stage.manager.request_end_session()
    await until(lambda: not running(stage))
    text = stage.open_text()
    if started:
        stage.allow_text.set()
        await text
    else:
        await until(lambda: stage.manager._starting_session_count > 0)
    operation = stage.manager._start_operation
    window.fail(device=device)
    await answered(window)
    if not started:
        stage.allow_text.set()
        await text
    assert running(stage) and stage.manager.input_mode == "text"
    assert stage.manager._start_operation is operation and operation.valid


@pytest.mark.asyncio
async def test_duplex_built_against_a_failed_lookup_can_still_be_cleaned_up(stage, monkeypatch):
    stage.choose_duplex()
    break_lookup(stage, monkeypatch, "raises")
    await stage.both_click("selecting")
    await stage.finish_start()
    assert stage.manager.session._is_gemini_duplex
    stage.b.fail()
    await until(lambda: not running(stage))


@pytest.mark.asyncio
async def test_duplex_client_overrules_a_failed_lookup(stage, monkeypatch):
    stage.choose_duplex()
    break_lookup(stage, monkeypatch, "raises")
    await stage.both_click("connecting")  # The client exists, so the answer is known.
    recorder = stage.manager._voice_lease_connection_id
    await stage.finish_start()
    assert stage.manager._voice_lease_connection_id == recorder
    stage.b.speak()
    await until(lambda: stage.heard == ["b"])
    assert stage.manager._voice_lease_connection_id != recorder


@pytest.mark.asyncio
async def test_duplex_rules_hold_when_settings_break_while_waiting(stage, monkeypatch):
    stage.choose_duplex()
    await stage.both_click("selecting")
    break_lookup(stage, monkeypatch, "raises")
    stage.b.fail(device=False)
    await answered(stage.b)
    assert stage.manager._starting_session_count > 0


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["lost_microphone", "wrong_request"])
async def test_duplex_joining_grants_no_rights_over_anyone_else(stage, why):
    stage.choose_duplex()
    await stage.both_click("selecting")
    await stage.a_leaves()
    await stage.finish_start()
    if why == "lost_microphone":
        stage.manager._begin_voice_input_connection("successor")
    stage.b.fail(request_id="stale" if why == "wrong_request" else None)
    await answered(stage.b)
    assert running(stage)


@pytest.mark.asyncio
@pytest.mark.parametrize("still_muted", [False, True])
@pytest.mark.parametrize(("event", "state"), [
    ("lease_sync", {"owner": "none", "hard_muted": True, "focus_suppressed": False}),
    ("lease_sync", {"owner": "none", "hard_muted": False, "focus_suppressed": True}),
    ("hard_mute", {}),
    ("focus_suppress", {}),
])
async def test_duplex_muting_while_waiting_keeps_the_start(stage, event, state, still_muted):
    stage.choose_duplex()
    await stage.both_click("selecting")
    stage.b.control(event, 1, **state)
    await until(stage.b.inbox.empty)
    await stage.finish_start()
    stage.b.sync(2, muted=still_muted)
    stage.b.speak()
    if still_muted:
        await until(lambda: stage.manager._voice_lease_hard_muted)
        await answered(stage.b)
        assert not stage.heard
    else:
        await until(lambda: stage.heard == ["b"])
    assert running(stage)


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["closes", "times_out"])
async def test_duplex_waiting_window_that_gives_up_leaves_the_recorder_alone(stage, how):
    stage.choose_duplex()
    await stage.both_click("selecting")
    if how == "closes":
        stage.b.leave()
        await stage.b.task
    else:
        stage.b.fail(device=False)
        await until(stage.b.inbox.empty)
    await stage.finish_start(stage.a)
    stage.a.sync(5)
    stage.a.speak()
    await until(lambda: stage.heard == ["a"])
    assert running(stage) and not stage.a.closed and not stage.b.got("session_started")


@pytest.mark.asyncio
async def test_duplex_recorder_leaving_during_admission_gets_the_window_an_answer(stage, monkeypatch):
    stage.choose_duplex()
    manager = stage.manager
    join = manager.session_start_guard_coordinator.acknowledge_duplicate

    async def leave_now(*args, on_handoff_ready, **kwargs):
        async def ready():
            await manager._revoke_voice_input_connection(manager._voice_lease_connection_id)
            await on_handoff_ready()

        await join(*args, on_handoff_ready=ready, **kwargs)

    monkeypatch.setattr(type(manager.session_start_guard_coordinator), "acknowledge_duplicate",
                        lambda _self, *args, **kwargs: leave_now(*args, **kwargs))
    await stage.both_click("selecting")
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.4):
            await stage.finish_start()
    assert stage.b.got("session_failed")
    stage.b.fail(device=False)  # The page unwinds. Nobody records, so voice ends.
    await until(lambda: not running(stage))
