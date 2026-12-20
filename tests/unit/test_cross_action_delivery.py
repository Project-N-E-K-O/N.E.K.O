"""A delayed update and a promised reminder sharing one batch have distinct lifetimes."""

import asyncio

import pytest

from main_logic.proactive_chat.attention import Opportunity
from main_logic.proactive_delivery import DELIVERY_ACK_FUTURE_KEY, ProactiveDeliveryManager
from main_logic.role_runtime import composition, expression, install_work, runtime
from tests.unit.test_installed_work import _say
from tests.unit.test_proactive_sm_integration import _FakeOmniOffline, _make_mgr, _make_voice_sess


class _Session(_FakeOmniOffline):
    before_send = None

    async def prompt_ephemeral(
        self, instruction, *, _before_request=None, may_call=None, lookup_tools=None, **kwargs,
    ):
        if self.before_send:
            self.before_send()
            self.before_send = None
        if _before_request and not _before_request():
            return False
        return await super().prompt_ephemeral(instruction, **kwargs)


def _submit(mgr, channel, summary, *, origin="event", metadata=None, **fields):
    ack = asyncio.get_running_loop().create_future()
    mgr.submit_proactive_callback({
        "origin": origin, "channel": channel, "status": "completed", "summary": summary,
        "plugin_push": channel.startswith("plugin:"), "metadata": metadata or {},
        DELIVERY_ACK_FUTURE_KEY: ack, **fields,
    }, coalesce_key=metadata and metadata.get("reminder_id"))
    return ack


@pytest.fixture
async def waiting_batch(monkeypatch):
    def install(owner):
        expression.install(owner)
        install_work.install(owner)

    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setattr(composition, "install", install)
    mgr = _make_mgr(_Session())
    mgr.proactive_manager = ProactiveDeliveryManager(deliver=mgr._deliver_proactive_batch)
    mgr.character_basic_config = {"Test": {"_reserved": {"character_uid": "a" * 32}}}
    owner = runtime.get_runtime(mgr)

    try:
        _say(owner, "/neko leisure")
        opening = Opportunity.capture(mgr)
        assert opening.allowed()
        mgr.proactive_manager.on_playback_start()
        update = _submit(mgr, "plugin:sports", "SCORE_UPDATE")
        reminder = dict(event_type="reminder_fired", reminder_id="r1")
        replaced = _submit(mgr, "plugin:memo_reminder", "OLD_TIME", metadata=reminder)
        alarm = _submit(mgr, "plugin:memo_reminder", "MEETING_DUE", metadata=reminder)
        assert replaced.result() is False
        yield owner, opening, update, alarm
    finally:
        mgr.proactive_manager.reset_gate()
        await owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["none", "quiet", "resume", "input", "late"])
async def test_optional_update_expires_independently_of_a_reminder(waiting_batch, change):
    owner, opening, update, alarm = waiting_batch
    mgr = owner.manager
    if change in ("quiet", "resume"):
        desk = owner.component("work")
        desk.control("quiet", True)
        if change == "resume":
            desk.control("quiet", False)
            assert Opportunity.capture(mgr).allowed()
    elif change == "input":
        _say(owner, "换个话题吧")
    elif change == "late":
        mgr.session.before_send = lambda: _say(owner, "一起工作吧")

    mgr.proactive_manager.reset_gate()
    await mgr._deliver_proactive_batch(mgr.proactive_manager.drain_pending())
    assert opening.allowed() is (change == "none")
    if change == "late":
        # A mixed request already rendered cannot drop one cue in place.
        assert not mgr.session.called_with and not alarm.done()
        assert await mgr.trigger_agent_callbacks()
    instruction, = mgr.session.called_with
    assert "OLD_TIME" not in instruction and instruction.count("MEETING_DUE") == 1
    assert ("SCORE_UPDATE" in instruction) is (change == "none")
    assert update.result() is (change == "none")
    assert alarm.result() is True
    assert not mgr.pending_agent_callbacks and not mgr.pending_extra_replies


@pytest.mark.asyncio
@pytest.mark.parametrize("voice", [False, True])
async def test_reconnect_drains_only_promises_and_waits_for_speech(waiting_batch, voice):
    owner, opening, update, alarm = waiting_batch
    mgr = owner.manager
    old = mgr.session
    # The acknowledgement and completed result come from different producers.
    started = _submit(mgr, "user_plugin", "TASK_START", task_id="task-1")
    finished = _submit(mgr, "user_plugin", "TASK_DONE", origin="task_result", task_id="task-1")
    mgr._reset_proactive_gate()
    runtime.session_ended(mgr, old)
    mgr.session = _make_voice_sess() if voice else _Session()
    assert not opening.current()
    if voice:
        owner.component("work").control("quiet", True)
        mgr.is_active, mgr.input_mode = True, "audio"
        mgr._asr_route_mode = "native"
        mgr.session._audio_in_buffer = True
        await mgr.trigger_agent_callbacks()
        assert not mgr.session.injected and not alarm.done() and not finished.done()
        mgr.session._audio_in_buffer = False

    assert await mgr.trigger_agent_callbacks()
    assert not old.called_with and update.result() is False
    instruction, = mgr.session.injected if voice else mgr.session.called_with
    assert "SCORE_UPDATE" not in instruction and "OLD_TIME" not in instruction
    assert instruction.count("MEETING_DUE") == 1
    assert "TASK_START" not in instruction and instruction.count("TASK_DONE") == 1
    assert started.result() is False
    assert await asyncio.wait_for(asyncio.gather(alarm, finished), timeout=1) == [True, True]
    assert not mgr.pending_agent_callbacks and not mgr.pending_extra_replies
