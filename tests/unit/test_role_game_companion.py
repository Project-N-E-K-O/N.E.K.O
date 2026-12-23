"""Per-role readers over local game state and the shipped tutorials."""

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from config.prompts.prompts_sys import normalize_sys_prompt_locale
from config.prompts.prompts_turn_context import TURN_CONTEXT_ROLE_HEADER
from main_logic.role_runtime import composition, expression, game_handbook, install_game, runtime
from utils import game_route_state
from utils.takeover_lease import TakeoverLeaseRegistry


@pytest.fixture
def matches(monkeypatch):
    active = TakeoverLeaseRegistry().make_game_states_view()
    monkeypatch.setattr(game_route_state, "_game_route_states", active)
    monkeypatch.setattr(composition, "install", install_game.install)
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")

    def start(name, game="badminton", *, lang="zh-CN"):
        profile = {"_reserved": {"character_uid": name.lower() * 32}}
        manager = SimpleNamespace(lanlan_name=name, character_basic_config={name: profile}, user_language=lang)
        state = {
            "game_type": game, "_route_activation_id": "round-1",
            "game_route_active": True, "game_started": True,
            "last_heartbeat_at": time.time(), "mode": "duel",
            "last_state": {"score": {"player": 9, "ai": 6}, "chat": "private"},
        }
        active[game_route_state._route_state_key(name, game)] = state
        return manager, state

    return start


def _read(owner, text):
    reader = expression.begin(owner, text, "text")
    return json.loads(reader()) if reader else None


@pytest.mark.parametrize("full", [False, True], ids=["default", "explicit"])
def test_default_path_and_two_role_score_rechecks(matches, monkeypatch, full):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0")
    manager, a = matches("A")
    assert runtime.get_runtime(manager) is None
    if full:
        monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    else:
        monkeypatch.delenv("NEKO_ROLE_RUNTIME")
    other, b = matches("B")
    b["last_state"]["score"] = {"player": 3, "ai": 5}
    first, second = runtime.get_runtime(manager), runtime.get_runtime(other)
    install_game.install(first)
    ask = "这局比分是多少？"
    first_read = expression.begin(first, ask, "text")
    second_read = expression.begin(second, ask, "text")
    assert json.loads(first_read()) == {"game_observation": {"game": "badminton", "score": {"player": 9, "ai": 6}}}
    assert json.loads(second_read())["game_observation"]["score"] == {"player": 3, "ai": 5}
    assert len(first.kernel.list_sessions()) == len(second.kernel.list_sessions()) == 1
    a["last_state"]["score"]["ai"] = 8
    assert first_read() is None
    assert _read(first, ask)["game_observation"]["score"]["ai"] == 8
    before_switch = expression.begin(first, ask, "text")
    a["_route_activation_id"] = "round-2"
    assert before_switch() is None
    # Starting another game in the same slot replaces the state object.
    before_restart = expression.begin(first, ask, "text")
    assert before_restart() is not None
    _, replacement = matches("A")
    replacement["last_state"] = {}
    assert before_restart() is None
    assert _read(first, ask) is None
    replacement["last_state"]["score"] = {"player": 0, "ai": 0}
    assert _read(first, ask)["game_observation"]["score"] == {"player": 0, "ai": 0}
    assert second_read() is not None
    first.revoke()
    assert second_read() is not None
    second.revoke()
    assert second_read() is None


@pytest.mark.parametrize(("state_changes", "elapsed", "available"), [
    ({}, 5, True),
    ({}, 10, True),
    ({}, 11, False),
    ({"visibility_state": "hidden"}, 59, True),
    ({"visibility_state": "hidden"}, 61, False),
    ({"heartbeat_timeout_seconds": 2}, 3, False),
    ({"heartbeat_enabled": False}, 1, False),
    ({}, -1, False),
    ({"last_heartbeat_at": None}, 0, False),
])
def test_score_access_uses_active_game_route_heartbeat(matches, monkeypatch, state_changes, elapsed, available):
    from tests.fake_clock import patch_module_clock

    manager, state = matches("A")
    now = state["last_heartbeat_at"] + elapsed
    patch_module_clock(monkeypatch, install_game, time=lambda: now)
    state.update(state_changes)
    answer = _read(runtime.get_runtime(manager), "这局比分是多少？")
    if available:
        assert answer == {"game_observation": {"game": "badminton", "score": {"player": 9, "ai": 6}}}
    else:
        assert answer is None


@pytest.mark.parametrize("game", ["badminton", "soccer"])
def test_same_score_heartbeat_preserves_the_reader_but_not_past_its_deadline(matches, monkeypatch, game):
    from tests.fake_clock import patch_module_clock

    manager, state = matches("A", game)
    owner = runtime.get_runtime(manager)
    now = state["last_heartbeat_at"]
    patch_module_clock(monkeypatch, install_game, time=lambda: now, monotonic=lambda: now)
    read = expression.begin(owner, "这局比分是多少？", "text")

    # A heartbeat decodes a new currentState even when neither side scored.
    now += 2.5
    state["last_heartbeat_at"] = now
    state["last_state"] = {"score": {"player": 9, "ai": 6}, "streak": 2}
    assert json.loads(read()) == {"game_observation": {"game": game, "score": {"player": 9, "ai": 6}}}

    now += 1.5
    assert read() is None


@pytest.mark.asyncio
async def test_transcribed_game_facts_follow_the_current_role_and_round(matches, monkeypatch):
    monkeypatch.setattr(game_handbook, "_READY", {"zh-CN": game_handbook._load("zh-CN")})
    first, state = matches("A")
    second, other = matches("B")
    other["last_state"]["score"] = {"player": 3, "ai": 5}
    runtime.get_runtime(first)
    runtime.get_runtime(second)

    readers = []
    expression.observe_voice(first, "这局比分多少？", on_role_advice=readers.append)
    expression.observe_voice(second, "怎么挥拍？", on_role_advice=readers.append)
    score, guide = readers
    assert score() is None and guide() is None
    await asyncio.sleep(0)
    assert json.loads(score())["game_observation"]["score"] == {"player": 9, "ai": 6}
    assert json.loads(guide())["gameTutorial"]["source"] == "badminton.startTutorial.charge"
    state["_route_activation_id"] = "round-2"
    assert score() is None and guide() is not None
    other["game_started"] = False
    assert guide() is None


@pytest.mark.asyncio
async def test_voice_game_observation_skips_reads_and_transcripts_never_change_hints(matches, monkeypatch):
    manager, _ = matches("A")
    owner = runtime.get_runtime(manager)
    page = Mock(wraps=game_handbook.page)
    monkeypatch.setattr(game_handbook, "page", page)
    expression.observe_voice(manager, "怎么挥拍？")
    await asyncio.sleep(0)
    page.assert_not_called()

    readers = []
    expression.observe_voice(manager, "先别提示了", on_role_advice=readers.append)
    await asyncio.sleep(0)
    assert readers[0]() is None
    assert owner.component("games").paused is None
    assert _read(owner, "先别提示了") is None
    assert owner.component("games").paused is None
    manager.send_status = AsyncMock()
    assert await install_game.try_local_read(owner, "先别提示了")
    manager.send_status.assert_awaited_once()
    assert owner.component("games").paused == "round-1"


@pytest.mark.parametrize("question", ["Qué pasó en la última ronda?", "Cuál fue el marcador de la última ronda?"])
def test_spanish_last_round_accepts_optional_opening_mark(matches, question):
    manager, state = matches("A", "sample-plugin", lang="es")
    owner = runtime.get_runtime(manager)
    fact = {"phase": "finished", "turn": 4, "score": 15, "opponent_score": 9}
    state["last_state"] = {"type": "game_observation", "version": 1, "seq": 4, "fact": fact}
    assert _read(owner, "¿" + question) == {"game_observation": fact}
    assert _read(owner, question) == {"game_observation": fact}
    assert _read(owner, "¿Cuál es el marcador de esta ronda?") is None
    assert _read(owner, f"«{question}»") is None


def test_plugin_events_are_data_and_only_for_the_named_round(matches):
    manager, state = matches("A", "sample-plugin")
    owner = runtime.get_runtime(manager)
    event = state["last_state"] = {
        "type": "game_observation", "version": 1, "seq": 4,
        "fact": {"phase": "playing", "turn": 4, "score": 15, "opponent_score": 9},
        "chat": "ignored",
    }
    current = "这局比分是多少？"
    previous = "刚才那局比分是多少？"
    read = expression.begin(owner, current, "text")
    assert json.loads(read()) == {"game_observation": event["fact"]}
    assert _read(owner, previous) is None
    event = state["last_state"] = dict(event)
    assert json.loads(read()) == {"game_observation": event["fact"]}
    event["seq"] += 1
    assert read() is None
    event["fact"]["phase"] = "finished"
    assert _read(owner, current) is None
    assert _read(owner, previous) == {"game_observation": event["fact"]}
    event["fact"]["extra"] = "ignored"
    assert _read(owner, previous) is None
    del event["fact"]["extra"]
    event["fact"]["turn"] = True
    assert _read(owner, previous) is None
    assert _read(owner, "给个提示") is None
    event["fact"]["turn"] = 4
    finished = expression.begin(owner, previous, "text")
    assert finished() is not None
    _, replacement = matches("A", "sample-plugin")
    replacement.update(_route_activation_id="round-2", last_state={})
    assert finished() is None
    assert _read(owner, previous) is None


@pytest.mark.parametrize("case", ["stale", "inactive", "stopped", "pre_game", "missing", "partial"])
def test_no_invented_score(matches, case):
    manager, state = matches("A")
    reader = expression.begin(runtime.get_runtime(manager), "本局比分多少？", "text")
    assert reader() is not None
    if case == "stale":
        state["last_heartbeat_at"] -= 11
    elif case == "inactive":
        state["game_route_active"] = False
    elif case == "stopped":
        state["_exit_flow_started"] = True
    elif case == "pre_game":
        state["game_started"] = False
    elif case == "missing":
        state["last_state"] = {}
    else:
        state["last_state"]["score"] = {"ai": 1}
    assert reader() is None
    assert _read(runtime.get_runtime(manager), "本局比分多少？") is None


@pytest.mark.parametrize("lang,line", [
    ("zh-CN", "怎么挥拍？"), ("zh-TW", "怎麼揮拍？"),
    ("en", "How do I swing?"), ("ko", "라켓은 어떻게 휘둘러요?"),
    ("ja", "どうやって打つの？"), ("ru", "Как ударить ракеткой?"),
    ("pt", "Como rebater a peteca?"), ("es", "¿Cómo golpeo el volante?"),
])
def test_local_tutorial_is_scoped_to_the_game(matches, monkeypatch, lang, line):
    monkeypatch.setattr(game_handbook, "_READY", {lang: game_handbook._load(lang)})
    manager, state = matches("A", lang=lang)
    owner = runtime.get_runtime(manager)
    info = _read(owner, line)["gameTutorial"]
    assert info["source"] == "badminton.startTutorial.charge"
    assert info["text"] == game_handbook.get_locale_text(lang, info["source"], "")
    assert _read(owner, f"「{line}」") is None
    assert _read(owner, "足球怎么射门？") is None
    assert _read(owner, "我卡住了") is None
    hint = _read(owner, "给我个提示")["gameTutorial"]
    assert "topic_only" in hint and "text" not in hint
    state["game_started"] = False
    assert _read(owner, line) is None


def test_russian_duel_question_matches_with_or_without_a_space_after_the_comma(matches, monkeypatch):
    monkeypatch.setattr(game_handbook, "_READY", {"ru": game_handbook._load("ru")})
    manager, state = matches("A", lang="ru")
    owner = runtime.get_runtime(manager)
    question = "Сколько очков нужно набрать, чтобы выиграть дуэль в бадминтоне?"
    for line in (question, question.replace(", ", ",")):
        assert _read(owner, line)["gameTutorial"]["source"] == "badminton.startTutorial.duel11"
    state["mode"] = "practice"
    assert _read(owner, question) is None


@pytest.mark.asyncio
async def test_bootstrap_and_cold_read_do_not_wait_for_the_guide(matches, monkeypatch):
    monkeypatch.setattr(game_handbook, "_READY", {})
    monkeypatch.setattr(game_handbook, "_PENDING", {})
    manager, state = matches("A", "soccer")
    owner = runtime.get_runtime(manager)
    ask = "怎么射门？"
    assert _read(owner, ask) is None
    assert len(game_handbook._PENDING) == 1
    await asyncio.gather(*game_handbook._PENDING.values())
    assert _read(owner, ask)["gameTutorial"]["source"] == "soccer.startTutorial.charge"
    assert _read(owner, "怎么复位？")["gameTutorial"]["source"] == "soccer.startTutorial.reset"
    state["game_route_active"] = False
    court, _ = matches("B", "air-basketball")
    shot = _read(runtime.get_runtime(court), "怎么投篮？")["gameTutorial"]
    assert shot["source"] == "airBasketball.gestureHint" and "干扰" not in shot["text"]
    await owner.aclose()



def test_text_request_rechecks_game_and_preserves_existing_context(matches):
    from main_logic.omni_offline_client import TurnContext

    manager, state = matches("A")
    owner = runtime.get_runtime(manager)
    old = SimpleNamespace(content="existing context")
    kwargs = {"turn_context": TurnContext(ephemeral=old)}
    reader = expression.begin(owner, "这局比分多少？", "text")
    assert reader is not None
    expression.attach(kwargs, reader)
    ctx = kwargs["turn_context"]
    message = ctx.request_ephemeral()
    body, original = message.content.rsplit("\n", 1)
    header = TURN_CONTEXT_ROLE_HEADER[normalize_sys_prompt_locale(manager.user_language)]
    lines = body.splitlines()
    assert header in lines
    observed = lines[lines.index(header) + 1]
    assert json.loads(observed)["game_observation"]["score"] == {"player": 9, "ai": 6}
    assert original == old.content == "existing context"
    assert "private" not in message.content
    state["last_state"] = {"score": {"player": 10, "ai": 6}}
    assert ctx.request_ephemeral() is old
    assert len(owner.kernel.list_sessions()) == 1
