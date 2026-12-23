"""Synthetic local role actions. No service, model or persisted state."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic.role_runtime import actions, composition, runtime
from main_logic.role_runtime.actions import capture
from main_logic.role_runtime.install_work import WorkDesk

pytestmark = pytest.mark.unit


def _role(name="A"):
    return SimpleNamespace(
        lanlan_name=name,
        character_basic_config={name: {"_reserved": {"character_uid": name.lower() * 32}}},
        session=object(),
    )


@pytest.fixture(autouse=True)
def enabled(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setattr(composition, "install", lambda owner: owner.attach("work", WorkDesk(owner)))


def test_scope_and_source_are_independent():
    role = _role()
    turn = capture(role, "work")
    session = capture(role, "notice", source="reminder", scope="session")
    promise = capture(role, "report", source="result", scope="role")
    runtime.interrupt(role)
    assert not turn.claim()
    assert session.claim() and promise.claim()
    original = role.session
    role.session = object()
    assert not session.current() and promise.current()
    role.session = original
    assert not session.current()
    runtime.retire(role)
    assert not promise.current()


def test_reload_without_polling_and_other_role():
    a, b = _role(), _role("B")
    old = capture(a, "report", source="result", scope="role")
    other = capture(b, "report", source="result", scope="role")
    a._reload_generation = 1
    a._reload_pending = True
    paused = capture(a, "report", source="result", scope="role")
    assert not paused.claim()
    a._reload_pending = False
    assert not paused.claim() and not old.current()
    assert capture(a, "report").claim() and other.claim()
    a.character_basic_config["A"]["_reserved"]["character_uid"] = "c" * 32
    assert not capture(a, "report").claim()
    assert other.current()


def test_quiet_round_trip_expires_the_opening_not_the_promised_result():
    role = _role()
    desk = runtime.get_runtime(role).component("work")
    desk.select("leisure")
    short = capture(role, "chat", source="ambient")
    rendering = capture(role, "nudge", source="reminder")
    promised = capture(role, "notification", source="reminder", scope="role")
    result = capture(role, "report", source="result", scope="role")
    desk.control("quiet", True)
    desk.control("quiet", False)
    assert not short.current() and not short.claim()
    assert not rendering.current()
    assert promised.claim() and result.claim()
    assert capture(role, "chat", source="ambient").allowed()


def test_activity_and_promises_do_not_inherit_ambient_admission():
    role = _role()
    def ambient():
        return capture(role, "chat", source="ambient")

    activity = capture(role, "game", source="activity")
    desk = runtime.get_runtime(role).component("work")
    assert ambient().allowed() and ambient().initiative() is None
    desk.select("leisure")
    assert ambient().initiative() == "steady"
    desk.control("initiative", "active")
    assert ambient().initiative() == "active"
    desk.control("initiative", "quiet")
    assert not ambient().allowed()
    desk.select("work")
    assert not ambient().allowed()
    desk.select("game")
    assert not ambient().allowed() and activity.claim()
    desk.control("quiet", True)
    assert activity.current() and not activity.allowed()
    for source in ("user", "reminder", "result"):
        explicit = capture(role, "notice", source=source)
        assert explicit.initiative() is None and explicit.claim()
    runtime.interrupt(role)
    assert explicit.initiative() == "quiet"


@pytest.mark.parametrize("outcome", ["done", "accepted", "unknown"])
def test_request_isolated_by_role_capability_and_session(monkeypatch, outcome):
    now = 20.0
    monkeypatch.setattr(actions, "time", SimpleNamespace(monotonic=lambda: now))
    a, b = _role(), _role("B")
    first = capture(a, "play")
    assert first.claim("id")
    assert not first.claim("different")
    duplicate = capture(a, "play", source="activity")
    assert not duplicate.claim("id")
    duplicate.finish("failed")
    assert not capture(a, "play").claim("id")
    assert capture(a, "other").claim("id")
    assert capture(b, "play").claim("id")
    first.finish(outcome)
    first.finish("failed")
    assert not first.current()
    runtime.interrupt(a)
    assert not capture(a, "play").claim("id")
    now += 60
    again = capture(a, "play")
    assert again.claim("id")
    again.finish("done")
    a.session = object()
    assert capture(a, "play").claim("id")


def test_aborted_attempts_and_anonymous_actions_do_not_block_other_tickets():
    role = _role()
    first, second = capture(role, "music"), capture(role, "music")
    assert first.claim() and second.claim()
    pending = capture(role, "music")
    assert pending.claim("1")
    pending.finish("cancelled")
    retry = capture(role, "music")
    assert retry.claim("1")
    retry.finish("failed")
    assert capture(role, "music").claim("1")


def test_role_claim_survives_session_replacement_but_not_reload():
    role = _role()

    def report():
        return capture(role, "delivery", source="result", scope="role")

    old = report()
    assert old.claim("result-id")
    role.session = object()
    assert not report().claim("result-id")
    role._reload_generation = 1
    new = report()
    assert new.claim("result-id")
    old.finish("failed")
    assert not report().claim("result-id")
    new.finish("accepted")
    assert not report().claim("result-id")


def test_receipt_bound_does_not_evict_active_claims():
    role = _role()
    active = capture(role, "music")
    assert active.claim("active")
    for key in range(65):
        action = capture(role, "music")
        assert action.claim(str(key))
        action.finish("done")
    assert not capture(role, "music").claim("active")
    assert capture(role, "music").claim("0")
    assert not capture(role, "music").claim("1")


def test_disabled_switch_and_stand_ins_do_not_install_components(monkeypatch):
    role = _role()
    assert capture(SimpleNamespace(), "legacy").claim()
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0")
    assert capture(role, "legacy", source="ambient").claim()
    assert not hasattr(role, "_role_runtime")
    role._reload_pending = True
    assert not capture(role, "legacy").allowed()


def test_install_failure_expires_only_this_ticket(monkeypatch):
    role = _role()
    install = Mock(side_effect=[RuntimeError("install failed"), None])
    monkeypatch.setattr(composition, "install", install)
    with pytest.raises(ValueError, match="missing capability"):
        capture(role, None)
    install.assert_not_called()
    failed = capture(role, "write")
    assert not failed.current() and not failed.claim("id")
    install.assert_called_once()
    assert capture(role, "write").claim("id")
    assert not failed.allowed() and not failed.claim("id")


@pytest.mark.asyncio
async def test_install_failure_denies_settings_write(monkeypatch):
    from main_logic.self_settings import service

    role = _role()
    install = Mock(side_effect=RuntimeError("install failed"))
    write = AsyncMock()
    monkeypatch.setattr(composition, "install", install)
    monkeypatch.setattr(service, "handle_self_settings_action", write)
    result = await service.dispatch_settings_action(
        action="set", character_name="A", session_manager={"A": role}, via="turn_check",
    )
    assert result["stale"] and not result["acted"]
    write.assert_not_called()
    install.assert_called_once()


def test_install_failure_skips_enable_question(monkeypatch):
    from main_logic import nekopower_enable as cards

    install = Mock(side_effect=RuntimeError("install failed"))
    monkeypatch.setattr(composition, "install", install)
    monkeypatch.setattr(cards, "_states", {})
    assert cards.ask("A", lang="en", name="A", manager=_role()) == (cards.STALE, None)
    assert cards.waiting_card("A") is None
    install.assert_called_once()


def test_native_speech_onset_precedes_vad_and_is_connection_scoped():
    role = _role()
    role._asr_route_mode = "native"
    role._takeover_active = True
    role._can_release_proactive = lambda: pytest.fail("activity owns its playback")
    session = role.session = SimpleNamespace(
        _voice_handoff_input_open=True, _voice_handoff_input_generation=1, _connection_generation=1,
    )
    ticket = capture(role, "game", source="activity")
    assert ticket.allowed() and not ticket.can_speak()
    session._connection_generation = 2
    assert ticket.can_speak()
    session._audio_in_buffer = True
    assert not ticket.can_speak()
    session._audio_in_buffer = False
    session._client_vad_active = True
    assert not ticket.can_speak()
    session._client_vad_active = False
    assert ticket.can_speak()
    runtime.interrupt(role)
    assert not ticket.can_speak()


def test_independent_input_defers_speech_without_dropping_promises():
    role = _role()
    role._asr_route_mode = "independent"
    ticket = capture(role, "callback", source="result", scope="role")
    assert not ticket.can_speak()
    role._independent_asr_user_turn_active = lambda: True
    assert ticket.allowed() and not ticket.can_speak()
    runtime.interrupt(role)
    role._independent_asr_user_turn_active = lambda: False
    assert ticket.can_speak()
