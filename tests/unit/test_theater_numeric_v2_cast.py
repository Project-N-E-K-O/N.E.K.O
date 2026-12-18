"""Verify casting a Numeric v2 Session to another installed character (#4548)."""  # noqa: DOCSTRING_CJK

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote

import pytest

from services.theater import numeric_v2_identity
from services.theater.llm_context import _load_character_profile
from services.theater.numeric_v2_actor import NumericV2Actor
from tests.unit.test_theater_numeric_v2_router import _client, _ConfigManager, numeric_theater_router

_CURRENT_ID = "character_" + "1" * 32
_CAST_ID = "character_" + "2" * 32
_STORY_ID = "numeric_v2_contract"
_BASE = "/api/theater-numeric"


def _cast_card(name: str, character_id: str, personality: str) -> dict:
    return {"昵称": name, "性格": personality, "_reserved": {"character_id": character_id}}


class _CastConfigManager(_ConfigManager):
    """Two installed characters; the second one is not the current character."""

    def __init__(self, root: Path):
        super().__init__(root)
        self.installed = ["测试猫娘", "新猫娘"]
        # Tests may rename the cast character; its character_id never changes.
        self.cast_name = "新猫娘"

    def load_characters(self, *, require_authoritative=False) -> dict:
        cards = {
            "测试猫娘": _cast_card("测试猫娘", _CURRENT_ID, "安静而认真。"),
            self.cast_name: _cast_card(self.cast_name, _CAST_ID, "活泼而坦率。"),
        }
        names = ["测试猫娘"] + ([self.cast_name] if len(self.installed) > 1 else [])
        return {
            "当前猫娘": "测试猫娘",
            "猫娘": {name: cards[name] for name in names},
            "主人": {"昵称": "哥哥"},
        }


class _RenamableCurrentManager(_ConfigManager):
    """One installed character that can be renamed while keeping its character_id."""

    def __init__(self, root: Path):
        super().__init__(root)
        self.current_name = "测试猫娘"

    def load_characters(self, *, require_authoritative=False) -> dict:
        return {
            "当前猫娘": self.current_name,
            "猫娘": {self.current_name: _cast_card(self.current_name, _CURRENT_ID, "安静而认真。")},
            "主人": {"昵称": "哥哥"},
        }


def _cast_client(tmp_path, monkeypatch):
    manager = _CastConfigManager(tmp_path)
    return manager, _client(tmp_path, monkeypatch, config_manager=manager)


def _enable_casting(client, enabled: bool, character_id: str = ""):
    response = client.post(f"{_BASE}/cast/options", json={"enabled": enabled, "character_id": character_id})
    assert response.status_code == 200, response.text
    assert response.json() == {"ok": True, "enabled": enabled, "character_id": character_id if enabled else ""}


def _start_cast_session(client, session_id: str = "cast_session", character_id: str = _CAST_ID):
    return client.post(
        f"{_BASE}/session/start",
        json={"story_id": _STORY_ID, "session_id": session_id, "character_id": character_id},
    )


def _submit_turn(client, client_turn_id: str):
    return client.post(
        f"{_BASE}/session/input",
        json={
            "story_id": _STORY_ID,
            "session_id": "cast_session",
            "client_turn_id": client_turn_id,
            "base_revision": 0,
            "message": "我在听。",
        },
    )


def test_cast_options_report_the_switch_off_and_the_castable_characters(tmp_path, monkeypatch):
    _, client = _cast_client(tmp_path, monkeypatch)
    with client:
        listed = client.get(f"{_BASE}/cast/options")
    assert listed.status_code == 200, listed.text
    assert listed.json() == {
        "ok": True,
        "enabled": False,
        "character_id": "",
        "characters": [{"character_id": _CAST_ID, "name": "新猫娘"}],
    }


def test_cast_options_reject_a_payload_without_a_boolean(tmp_path, monkeypatch):
    _, client = _cast_client(tmp_path, monkeypatch)
    with client:
        rejected = client.post(f"{_BASE}/cast/options", json={"enabled": "yes"})
        assert rejected.status_code == 400
        assert rejected.json() == {"ok": False, "reason": "numeric_cast_options_invalid"}
        # No switch was written.
        assert not (tmp_path / "theater" / "numeric_v2" / "cast_options.json").exists()


def test_cast_options_remember_only_a_character_that_can_be_cast(tmp_path, monkeypatch):
    manager, client = _cast_client(tmp_path, monkeypatch)
    with client:
        # An uninstalled id is refused and nothing is written.
        rejected = client.post(f"{_BASE}/cast/options", json={"enabled": True, "character_id": "ghost"})
        assert rejected.status_code == 400
        assert rejected.json() == {"ok": False, "reason": "numeric_cast_options_invalid"}
        assert not (tmp_path / "theater" / "numeric_v2" / "cast_options.json").exists()

        # A castable id is remembered and reported back on the next read.
        _enable_casting(client, True, _CAST_ID)
        assert client.get(f"{_BASE}/cast/options").json() == {
            "ok": True,
            "enabled": True,
            "character_id": _CAST_ID,
            "characters": [{"character_id": _CAST_ID, "name": "新猫娘"}],
        }

        # Switching off forgets the character, so a stale choice never binds a later session.
        _enable_casting(client, False, _CAST_ID)
        assert numeric_v2_identity.numeric_v2_cast_selection(manager) == ""
        assert json.loads(numeric_v2_identity.numeric_v2_cast_options_path(manager).read_text(encoding="utf-8")) == {
            "cast_enabled": False,
            "cast_character_id": "",
        }


def test_remembered_character_that_was_removed_is_reported_as_unset(tmp_path, monkeypatch):
    manager, client = _cast_client(tmp_path, monkeypatch)
    with client:
        _enable_casting(client, True, _CAST_ID)
    options_path = numeric_v2_identity.numeric_v2_cast_options_path(manager)
    options_path.write_text(
        json.dumps({"cast_enabled": True, "cast_character_id": "deleted_character"}), encoding="utf-8"
    )
    assert numeric_v2_identity.numeric_v2_cast_selection(manager) == ""


def test_another_character_is_refused_while_casting_is_off(tmp_path, monkeypatch):
    _, client = _cast_client(tmp_path, monkeypatch)
    with client:
        blocked = _start_cast_session(client)
        # Default behaviour is unchanged: only the current character may open a Session.
        assert blocked.status_code == 409
        assert blocked.json()["reason"] == "catgirl_changed_requires_new_session"
        stale_list = client.get(f"{_BASE}/stories", params={"character_id": _CAST_ID})
        assert stale_list.status_code == 409
        assert stale_list.json()["reason"] == "catgirl_changed_requires_new_session"
        # Memory and archive routes answer the same conflict code as the story and archive lists.
        stale_memory = client.get(f"{_BASE}/memory/stories", params={"character_id": _CAST_ID})
        assert stale_memory.status_code == 409, stale_memory.text
        assert stale_memory.json()["reason"] == "catgirl_changed_requires_new_session"
        stale_pin = client.post(
            f"{_BASE}/memory/archive/pin",
            json={"story_id": _STORY_ID, "session_id": "cast_session", "pinned": True, "character_id": _CAST_ID},
        )
        assert stale_pin.status_code == 409, stale_pin.text
        assert stale_pin.json()["reason"] == "catgirl_changed_requires_new_session"


def test_cast_session_is_bound_to_the_selected_character(tmp_path, monkeypatch):
    manager, client = _cast_client(tmp_path, monkeypatch)
    with client:
        _enable_casting(client, True)
        assert client.get(f"{_BASE}/cast/options").json()["enabled"] is True

        started = _start_cast_session(client)
        assert started.status_code == 200, started.text
        assert started.json()["participants"]["catgirl_name"] == "新猫娘"
        stored = json.loads(
            (tmp_path / "theater" / "numeric_v2" / "sessions" / "cast_session.json").read_text(encoding="utf-8")
        )
        assert stored["session"]["catgirl_binding"]["character_id"] == _CAST_ID

        # Every later step follows the Session's own character.
        active = client.get(
            f"{_BASE}/session/active", params={"story_id": _STORY_ID, "character_id": _CAST_ID},
        )
        assert active.status_code == 200, active.text
        assert active.json()["resumed"] is True
        assert active.json()["participants"]["catgirl_name"] == "新猫娘"
        restored = client.get(f"{_BASE}/session/cast_session", params={"story_id": _STORY_ID})
        assert restored.status_code == 200, restored.text
        submitted = _submit_turn(client, "cast_turn_1")
        assert submitted.status_code == 200, submitted.text

        # Story and archive lists resolve the requested character while the default stays current.
        cast_list = client.get(f"{_BASE}/stories", params={"character_id": _CAST_ID})
        assert cast_list.status_code == 200, cast_list.text
        assert cast_list.json()["character_id"] == _CAST_ID
        current_list = client.get(f"{_BASE}/stories")
        assert current_list.json()["character_id"] == _CURRENT_ID
        archives = client.get(
            f"{_BASE}/memory/archives", params={"story_id": _STORY_ID, "character_id": _CAST_ID},
        )
        assert archives.status_code == 200, archives.text

        # The Actor bound to the cast character reads that character's persona.
        actor = NumericV2Actor(manager, catgirl_name=stored["session"]["catgirl_binding"]["catgirl_name"])
        assert "活泼而坦率" in actor._character_profile()


def test_turning_casting_off_requires_a_new_cast_session(tmp_path, monkeypatch):
    _, client = _cast_client(tmp_path, monkeypatch)
    with client:
        _enable_casting(client, True)
        assert _start_cast_session(client).status_code == 200

        _enable_casting(client, False)
        blocked = client.get(
            f"{_BASE}/session/active", params={"story_id": _STORY_ID, "character_id": _CAST_ID},
        )
        assert blocked.status_code == 409
        assert blocked.json()["reason"] == "catgirl_changed_requires_new_session"
        submitted = _submit_turn(client, "cast_turn_off")
        assert submitted.status_code == 409
        assert submitted.json()["reason"] == "catgirl_changed_requires_new_session"
        restarted = _start_cast_session(client, "cast_session_after_off")
        assert restarted.status_code == 409
        # The current character still starts as before.
        plain = _start_cast_session(client, "plain_session", _CURRENT_ID)
        assert plain.status_code == 200, plain.text


def test_uninstalled_character_is_refused_even_with_casting_on(tmp_path, monkeypatch):
    _, client = _cast_client(tmp_path, monkeypatch)
    with client:
        _enable_casting(client, True)
        blocked = _start_cast_session(client, "ghost", "character_" + "9" * 32)
        assert blocked.status_code == 409
        assert blocked.json()["reason"] == "catgirl_changed_requires_new_session"


def test_removing_the_cast_character_ends_access_to_its_session(tmp_path, monkeypatch):
    manager, client = _cast_client(tmp_path, monkeypatch)
    with client:
        _enable_casting(client, True)
        assert _start_cast_session(client).status_code == 200

        manager.installed = ["测试猫娘"]
        blocked = client.get(
            f"{_BASE}/session/active", params={"story_id": _STORY_ID, "character_id": _CAST_ID},
        )
        assert blocked.status_code == 409
        assert blocked.json()["reason"] == "catgirl_changed_requires_new_session"
        # The character is no longer offered for casting.
        assert client.get(f"{_BASE}/cast/options").json()["characters"] == []


def test_a_renamed_cast_character_keeps_its_persona(tmp_path, monkeypatch):
    manager, client = _cast_client(tmp_path, monkeypatch)
    seen: list[str] = []
    generate_turn = NumericV2Actor.generate_turn

    async def recording_turn(self, *args, **kwargs):
        seen.append(f"{self.catgirl_name}:{self._character_profile()}")
        return await generate_turn(self, *args, **kwargs)

    monkeypatch.setattr(NumericV2Actor, "generate_turn", recording_turn)
    with client:
        _enable_casting(client, True)
        assert _start_cast_session(client).status_code == 200
        # Renaming the installed card keeps its character_id: the Session stays valid and the
        # Actor must read the card under its new name, not the name the Session started with.
        manager.cast_name = "改名猫娘"
        assert _submit_turn(client, "cast_turn_renamed").status_code == 200
        assert seen, "the turn must reach the Actor"
        assert seen[-1] == "改名猫娘:" + _load_character_profile(manager, "改名猫娘")
        assert "活泼而坦率" in seen[-1]


def test_a_rename_during_the_turn_does_not_discard_the_finished_turn(tmp_path, monkeypatch):
    manager, client = _cast_client(tmp_path, monkeypatch)
    generate_turn = NumericV2Actor.generate_turn

    async def renaming_turn(self, *args, **kwargs):
        # The card is renamed while the model is still writing; the character_id never changes.
        manager.cast_name = "改名猫娘"
        return await generate_turn(self, *args, **kwargs)

    monkeypatch.setattr(NumericV2Actor, "generate_turn", renaming_turn)
    with client:
        _enable_casting(client, True)
        assert _start_cast_session(client).status_code == 200
        submitted = _submit_turn(client, "cast_turn_renamed_midway")
        # The commit-time persona check must read the card by character_id: an unchanged persona
        # under a new name is not a persona change and must not discard the finished turn.
        assert submitted.status_code == 200, submitted.text
        assert submitted.json()["participants"]["catgirl_name"] == "改名猫娘"


def test_a_rename_of_the_current_character_during_the_turn_keeps_the_turn(tmp_path, monkeypatch):
    manager = _RenamableCurrentManager(tmp_path)
    client = _client(tmp_path, monkeypatch, config_manager=manager)
    generate_turn = NumericV2Actor.generate_turn

    async def renaming_turn(self, *args, **kwargs):
        manager.current_name = "改名猫娘"
        return await generate_turn(self, *args, **kwargs)

    monkeypatch.setattr(NumericV2Actor, "generate_turn", renaming_turn)
    with client:
        # Casting stays off: the current character hosts the Session.
        started = client.post(f"{_BASE}/session/start", json={"story_id": _STORY_ID, "session_id": "plain_session"})
        assert started.status_code == 200, started.text
        submitted = client.post(f"{_BASE}/session/input", json={
            "story_id": _STORY_ID,
            "session_id": "plain_session",
            "client_turn_id": "plain_turn_renamed",
            "base_revision": 0,
            "message": "我在听。",
        })
        assert submitted.status_code == 200, submitted.text
        assert submitted.json()["participants"]["catgirl_name"] == "改名猫娘"


def test_other_persona_is_readable_only_for_a_cast_character(tmp_path, monkeypatch):
    manager, client = _cast_client(tmp_path, monkeypatch)
    with client:
        # Switch off: another character's persona stays unreadable.
        assert _load_character_profile(manager, "新猫娘") == ""
        assert NumericV2Actor(manager, catgirl_name="新猫娘")._character_profile() == ""
        assert "安静而认真" in NumericV2Actor(manager)._character_profile()

        _enable_casting(client, True)
        options_path = numeric_v2_identity.numeric_v2_cast_options_path(manager)
        assert options_path == tmp_path / "theater" / "numeric_v2" / "cast_options.json"
        assert json.loads(options_path.read_text(encoding="utf-8")) == {"cast_enabled": True, "cast_character_id": ""}
        assert "活泼而坦率" in _load_character_profile(manager, "新猫娘")
        assert "活泼而坦率" in NumericV2Actor(manager, catgirl_name="新猫娘")._character_profile()
        # The current character keeps its own persona either way.
        assert "安静而认真" in NumericV2Actor(manager)._character_profile()
        # Still no way to read a character that is not installed.
        assert _load_character_profile(manager, "不存在的猫娘") == ""


def test_a_bound_character_that_stopped_resolving_reads_no_persona(tmp_path, monkeypatch):
    manager, client = _cast_client(tmp_path, monkeypatch)
    with client:
        _enable_casting(client, True, _CAST_ID)
        assert "活泼而坦率" in NumericV2Actor(
            manager, catgirl_name="新猫娘", character_id=_CAST_ID
        )._character_profile()
        # The turn starts on cast_b, then that binding stops resolving mid-turn while the old name is
        # reused by another installed character: reading by name would hand the request the successor.
        assert "活泼而坦率" in _load_character_profile(manager, "新猫娘")
        actor = NumericV2Actor(
            manager, catgirl_name="新猫娘", character_id="character_" + "3" * 32
        )
        assert actor._character_profile() == ""
        # The display name still falls back to the turn-start name; only the persona read refuses.
        assert actor._current_catgirl_name() == "新猫娘"


def test_cast_switch_reads_a_corrupt_options_file_as_off(tmp_path, monkeypatch):
    manager, client = _cast_client(tmp_path, monkeypatch)
    options_path = tmp_path / "theater" / "numeric_v2" / "cast_options.json"
    options_path.parent.mkdir(parents=True, exist_ok=True)
    options_path.write_text("{not json", encoding="utf-8")
    assert numeric_v2_identity.numeric_v2_cast_enabled(manager) is False


@pytest.mark.parametrize("enabled", [True, False])
def test_cast_switch_round_trips_through_the_options_file(tmp_path, monkeypatch, enabled):
    manager, client = _cast_client(tmp_path, monkeypatch)
    with client:
        _enable_casting(client, enabled)
    assert numeric_v2_identity.numeric_v2_cast_enabled(manager) is enabled


def test_cast_binding_is_located_by_character_id_not_by_name(tmp_path, monkeypatch):
    manager, _ = _cast_client(tmp_path, monkeypatch)
    binding = numeric_v2_identity.numeric_v2_cast_binding(manager, _CAST_ID)
    assert binding["character_id"] == _CAST_ID
    assert binding["catgirl_name"] == "新猫娘"
    with pytest.raises(ValueError, match="theater_cast_character_unavailable"):
        numeric_v2_identity.numeric_v2_cast_binding(manager, _CAST_ID.upper())
    assert numeric_v2_identity.numeric_v2_cast_choices(manager) == [
        {"character_id": _CAST_ID, "name": "新猫娘"},
    ]
    assert numeric_theater_router._current_catgirl_binding(manager, None)["character_id"] == _CURRENT_ID
    assert numeric_theater_router._current_catgirl_binding(manager, _CURRENT_ID)["character_id"] == _CURRENT_ID


def test_forget_holds_the_character_lock_only_for_a_cast_target(tmp_path, monkeypatch):
    """The by-name memory call is fenced by the character lock for a cast target only."""

    _manager, client = _cast_client(tmp_path, monkeypatch)
    observed = []

    async def post(url, **kwargs):
        if url.endswith("/theater/forget"):
            observed.append(numeric_theater_router.character_config_mutation_lock.locked())
            return SimpleNamespace(
                is_success=True, content=b"{}",
                json=lambda: {"ok": True, "forget_marker": "marker_1"},
            )
        return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"status": "cached"})

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    with client:
        _enable_casting(client, True, _CAST_ID)
        cast = client.post(f"{_BASE}/memory/forget", json={"story_id": _STORY_ID, "character_id": _CAST_ID})
        current = client.post(f"{_BASE}/memory/forget", json={"story_id": _STORY_ID, "character_id": _CURRENT_ID})

    assert cast.status_code == 200, cast.text
    assert current.status_code == 200, current.text
    # A cast target may not be the character a rename of that name would move to, so its
    # memory round trip stays inside character_config_mutation_lock. The current character
    # keeps the released-lock path.
    assert observed == [True, False]


def test_archiving_a_cast_session_after_the_switch_turns_off_reports_a_character_conflict(tmp_path, monkeypatch):
    """A character conflict is answered as such, not as a memory service failure."""

    _manager, client = _cast_client(tmp_path, monkeypatch)
    posted: list[str] = []

    async def post(url, **kwargs):
        posted.append(url)
        return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"status": "cached"})

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    with client:
        _enable_casting(client, True)
        assert _start_cast_session(client).status_code == 200
        ended = client.post(
            f"{_BASE}/session/end",
            json={"story_id": _STORY_ID, "session_id": "cast_session", "base_revision": 0, "base_lifecycle_revision": 0},
        ).json()
        # The remembered cast character is dropped, so the receipt's Session can no longer bind it.
        _enable_casting(client, False)
        blocked = client.post(
            f"{_BASE}/session/archive",
            json={
                "story_id": _STORY_ID,
                "session_id": "cast_session",
                "revision": 0,
                "end_receipt_id": ended["end_receipt_id"],
                "archive_request_id": ended["archive_request_id"],
            },
        )

    assert blocked.status_code == 409
    assert blocked.json()["reason"] == "catgirl_changed_requires_new_session"
    # Nothing reached the memory service: this was never a memory write failure.
    assert posted == []


def test_skip_retracts_again_under_the_renamed_cast_character(tmp_path, monkeypatch):
    """A rename during the retraction must not leave a refused summary hidden behind "skipped"."""

    manager, client = _cast_client(tmp_path, monkeypatch)
    retractions: list[str] = []
    locked_while_retracting: list[bool] = []

    async def post(url, **kwargs):
        if url.endswith("/theater/retract"):
            retractions.append(unquote(url))
            locked_while_retracting.append(numeric_theater_router.character_config_mutation_lock.locked())
            if len(retractions) == 1:
                # The rename lands while the first retraction runs under the old name.
                manager.cast_name = "改后的猫娘"
            return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"ok": True})
        # The archive attempt fails, leaving the summary staged as possibly written.
        return SimpleNamespace(is_success=False, content=b"{}", json=lambda: {"ok": False})

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    body = {"story_id": _STORY_ID, "session_id": "cast_session", "revision": 0}
    with client:
        _enable_casting(client, True)
        assert _start_cast_session(client).status_code == 200
        ended = client.post(
            f"{_BASE}/session/end",
            json={"story_id": _STORY_ID, "session_id": "cast_session", "base_revision": 0, "base_lifecycle_revision": 0},
        ).json()
        body["end_receipt_id"] = ended["end_receipt_id"]
        body["archive_request_id"] = ended["archive_request_id"]
        assert client.post(f"{_BASE}/session/archive", json=body).status_code == 502
        skipped = client.post(f"{_BASE}/session/archive/skip", json=body)

    assert skipped.status_code == 200, skipped.text
    assert skipped.json() == {"ok": True, "status": "skipped"}
    # The retraction follows the rename instead of leaving the summary under the new name.
    assert len(retractions) == 2, retractions
    assert "/internal/memory/新猫娘/theater/retract" in retractions[0]
    assert "/internal/memory/改后的猫娘/theater/retract" in retractions[1]
    # The memory round trip stays out of the character lock, as the current-character path does.
    assert locked_while_retracting == [False, False]


def test_a_cast_session_does_not_speak_through_the_cast_characters_player(tmp_path, monkeypatch):
    """A cast Session has no voice: the bridge compares against the page's current character."""

    from services.theater.tts_bridge import speak_committed_line as bridge

    manager = _CastConfigManager(tmp_path)
    client = _client(tmp_path, monkeypatch, config_manager=manager, opening_text="（她抬起眼睛）你回来了。（她让开门口）先进来吧。")
    captured: dict = {}

    async def capture_speech(*args, **kwargs):
        captured.update(kwargs)
        return {"audio_queued": True, "speech_id": "speech-cast"}

    monkeypatch.setattr(numeric_theater_router, "speak_committed_line", capture_speech)
    with client:
        _enable_casting(client, True)
        assert _start_cast_session(client).status_code == 200
        spoken = client.post(
            f"{_BASE}/session/speak-block",
            json={
                "story_id": _STORY_ID,
                "session_id": "cast_session",
                "revision": 0,
                "block_index": 2,
                "dialogue_block_indexes": [2, 4],
                "playback_request_id": "cast-tts",
                "lifecycle_revision": 0,
            },
        )
        assert spoken.status_code == 200, spoken.text
        assert captured["lanlan_name"] == "新猫娘"
        # The page still shows the current character, so the bridge must skip instead of
        # speaking through the cast character's player.
        assert captured["resolve_current_catgirl"]() == "测试猫娘"
        outcome = client.portal.call(
            lambda: bridge(
                "你回来了。",
                session_id="cast_session",
                state_revision=0,
                lanlan_name=captured["lanlan_name"],
                resolve_current_catgirl=captured["resolve_current_catgirl"],
                get_session_manager=lambda: None,
                metadata_kind="theater_numeric_v2_dialogue_block",
                request_id="cast-tts-bridge",
            )
        )
    assert outcome == {"ok": True, "skipped": "character_changed"}


def test_forget_refuses_when_the_current_character_switched_while_waiting(tmp_path, monkeypatch):
    """A stale cast decision may not send an unlocked by-name forget for a non-current character."""

    _manager, client = _cast_client(tmp_path, monkeypatch)
    real = numeric_theater_router.numeric_v2_catgirl_binding
    reads: list[int] = []
    posted: list[str] = []

    def switching(config_manager):
        reads.append(1)
        # The request was authorised while this character was still current.
        if len(reads) == 1:
            return real(config_manager)
        return {"character_id": _CAST_ID, "catgirl_name": "新猫娘"}

    async def post(url, **kwargs):
        posted.append(url)
        return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"ok": True})

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    with client:
        _enable_casting(client, True, _CAST_ID)
        monkeypatch.setattr(numeric_theater_router, "numeric_v2_catgirl_binding", switching)
        blocked = client.post(f"{_BASE}/memory/forget", json={"story_id": _STORY_ID, "character_id": _CURRENT_ID})

    assert blocked.status_code == 409
    assert blocked.json()["reason"] == "catgirl_changed_requires_refresh"
    # Nothing reached the memory service: by-name deletion was not sent without the lock.
    assert posted == []



def test_memory_stories_drops_a_read_the_character_was_renamed_during(tmp_path, monkeypatch):
    """A by-name read may not hand the page summaries a successor stored under the old name."""

    manager, client = _cast_client(tmp_path, monkeypatch)

    async def get(url, **kwargs):
        # The rename and the name takeover land between resolving the name and the read.
        manager.cast_name = "改后的猫娘"
        return SimpleNamespace(
            is_success=True,
            content=b"{}",
            json=lambda: {
                "ok": True,
                "stories": [
                    {
                        "story_id": _STORY_ID,
                        "title": "继任者的旧剧本",
                        "memory_summaries": ["继任者的记忆"],
                    }
                ],
            },
        )

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client",
        lambda: SimpleNamespace(get=get),
    )
    with client:
        _enable_casting(client, True)
        response = client.get(f"{_BASE}/memory/stories", params={"character_id": _CAST_ID})

    assert response.status_code == 409, response.text
    assert response.json()["reason"] == "catgirl_changed_requires_new_session"
    # The summaries belong to whoever holds the name now, so none of them reach the page.
    assert "继任者的记忆" not in response.text


def test_archiving_retracts_carried_attempts_again_under_the_renamed_cast_character(
    tmp_path, monkeypatch
):
    """A rename during the carried retraction must not overwrite a summary it could not take back."""

    manager, client = _cast_client(tmp_path, monkeypatch)
    retractions: list[str] = []
    writes: list[str] = []

    async def post(url, **kwargs):
        if url.endswith("/theater/retract"):
            retractions.append(unquote(url))
            if len(retractions) == 1:
                # The rename lands while the carried attempt is retracted under the old name.
                manager.cast_name = "改后的猫娘"
            return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"ok": True})
        writes.append(unquote(url))
        return SimpleNamespace(
            is_success=True, content=b"{}", json=lambda: {"status": "cached", "count": 1}
        )

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post)
    )
    body = {"story_id": _STORY_ID, "session_id": "cast_session", "revision": 1}
    with client:
        _enable_casting(client, True)
        assert _start_cast_session(client).status_code == 200
        assert _submit_turn(client, "cast_turn_carried").status_code == 200
        ended = client.post(
            f"{_BASE}/session/end",
            json={
                "story_id": _STORY_ID,
                "session_id": "cast_session",
                "base_revision": 1,
                "base_lifecycle_revision": 0,
            },
        ).json()
        body["end_receipt_id"] = ended["end_receipt_id"]
        body["archive_request_id"] = ended["archive_request_id"]
        # A replaced receipt hands the earlier attempt's retraction over to this one.
        receipt_path = (
            tmp_path / "theater" / "numeric_v2" / "end_receipts" / f"{ended['end_receipt_id']}.json"
        )
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        receipt["pending_retractions"] = [
            {
                "archive_request_id": "theater_archive_earlier",
                "archive_attempt": 1,
                "archive_through_revision": 1,
            }
        ]
        receipt_path.write_text(json.dumps(receipt, ensure_ascii=False), encoding="utf-8")
        archived = client.post(f"{_BASE}/session/archive", json=body)

    assert archived.status_code == 200, archived.text
    # The carried attempt is retracted again under the name the character answers to now.
    assert len(retractions) == 2, retractions
    assert "/internal/memory/新猫娘/theater/retract" in retractions[0]
    assert "/internal/memory/改后的猫娘/theater/retract" in retractions[1]
    # The new summary follows the same rename instead of landing in the old namespace.
    assert writes and "/cache/改后的猫娘" in writes[0], writes


def _carry_a_pending_retraction(tmp_path, ended) -> None:
    """Hand an earlier attempt's retraction to the receipt, as a replaced receipt does."""

    receipt_path = (
        tmp_path / "theater" / "numeric_v2" / "end_receipts" / f"{ended['end_receipt_id']}.json"
    )
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt["pending_retractions"] = [
        {
            "archive_request_id": "theater_archive_earlier",
            "archive_attempt": 1,
            "archive_through_revision": 1,
        }
    ]
    receipt_path.write_text(json.dumps(receipt, ensure_ascii=False), encoding="utf-8")


def test_archiving_refuses_to_write_under_a_name_the_character_lost(tmp_path, monkeypatch):
    """A character that no longer resolves must not have its summary stored under the old name."""

    manager, client = _cast_client(tmp_path, monkeypatch)
    retractions: list[str] = []
    writes: list[str] = []

    async def post(url, **kwargs):
        if url.endswith("/theater/retract"):
            retractions.append(unquote(url))
            if len(retractions) == 1:
                # The character is removed while the carried attempt is retracted.
                manager.installed = ["测试猫娘"]
            return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"ok": True})
        writes.append(unquote(url))
        return SimpleNamespace(
            is_success=True, content=b"{}", json=lambda: {"status": "cached", "count": 1}
        )

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post)
    )
    body = {"story_id": _STORY_ID, "session_id": "cast_session", "revision": 1}
    with client:
        _enable_casting(client, True)
        assert _start_cast_session(client).status_code == 200
        assert _submit_turn(client, "cast_turn_lost").status_code == 200
        ended = client.post(
            f"{_BASE}/session/end",
            json={
                "story_id": _STORY_ID,
                "session_id": "cast_session",
                "base_revision": 1,
                "base_lifecycle_revision": 0,
            },
        ).json()
        body["end_receipt_id"] = ended["end_receipt_id"]
        body["archive_request_id"] = ended["archive_request_id"]
        _carry_a_pending_retraction(tmp_path, ended)
        archived = client.post(f"{_BASE}/session/archive", json=body)

    assert archived.status_code == 409, archived.text
    assert archived.json()["reason"] == "catgirl_changed_requires_new_session"
    # No summary may land in the namespace the character no longer owns.
    assert writes == []
    # The receipt stays retryable instead of being left in the writing state.
    stored = json.loads(
        (
            tmp_path / "theater" / "numeric_v2" / "end_receipts" / f"{ended['end_receipt_id']}.json"
        ).read_text(encoding="utf-8")
    )
    assert stored["status"] == "pending"


def test_skipping_refuses_a_receipt_whose_character_no_longer_resolves(tmp_path, monkeypatch):
    """A skip may not retract, and then mark skipped, under a name the character has lost."""

    manager, client = _cast_client(tmp_path, monkeypatch)
    retractions: list[str] = []

    async def post(url, **kwargs):
        if url.endswith("/theater/retract"):
            retractions.append(unquote(url))
            if len(retractions) == 1:
                manager.installed = ["测试猫娘"]
            return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"ok": True})
        return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"status": "cached"})

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post)
    )
    body = {"story_id": _STORY_ID, "session_id": "cast_session", "revision": 1}
    with client:
        _enable_casting(client, True)
        assert _start_cast_session(client).status_code == 200
        assert _submit_turn(client, "cast_turn_skip_lost").status_code == 200
        ended = client.post(
            f"{_BASE}/session/end",
            json={
                "story_id": _STORY_ID,
                "session_id": "cast_session",
                "base_revision": 1,
                "base_lifecycle_revision": 0,
            },
        ).json()
        body["end_receipt_id"] = ended["end_receipt_id"]
        body["archive_request_id"] = ended["archive_request_id"]
        _carry_a_pending_retraction(tmp_path, ended)
        skipped = client.post(f"{_BASE}/session/archive/skip", json=body)

    assert skipped.status_code == 409, skipped.text
    assert skipped.json()["reason"] == "numeric_end_receipt_character_mismatch"
    # Only the attempt issued before the removal reached the memory service.
    assert len(retractions) == 1, retractions
    stored = json.loads(
        (
            tmp_path / "theater" / "numeric_v2" / "end_receipts" / f"{ended['end_receipt_id']}.json"
        ).read_text(encoding="utf-8")
    )
    assert stored["status"] == "pending"

def test_a_queued_retraction_runs_again_under_the_new_name_before_completing(tmp_path, monkeypatch):
    """A zero-delete success under the old name may not consume a queued retraction."""

    manager, client = _cast_client(tmp_path, monkeypatch)
    retractions: list[str] = []

    async def post(url, **kwargs):
        if url.endswith("/theater/retract"):
            retractions.append(unquote(url))
            if len(retractions) == 1:
                # The rename lands while the queued intent is retracted under the old name.
                manager.cast_name = "改后的猫娘"
            return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"ok": True})
        return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"status": "cached"})

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post)
    )
    body = {"story_id": _STORY_ID, "session_id": "cast_session", "revision": 0}
    with client:
        _enable_casting(client, True)
        assert _start_cast_session(client).status_code == 200
        ended = client.post(
            f"{_BASE}/session/end",
            json={
                "story_id": _STORY_ID,
                "session_id": "cast_session",
                "base_revision": 0,
                "base_lifecycle_revision": 0,
            },
        ).json()
        body["end_receipt_id"] = ended["end_receipt_id"]
        body["archive_request_id"] = ended["archive_request_id"]
        store = numeric_theater_router._archive_store(manager)
        # Restart replacement queues an unresolved write instead of retracting it inline.
        queued = json.loads(
            (
                tmp_path / "theater" / "numeric_v2" / "end_receipts" / f"{ended['end_receipt_id']}.json"
            ).read_text(encoding="utf-8")
        )
        queued["archive_attempt"] = 1
        assert store.queue_retractions(queued) == 1
        assert store.pending_retract_intents(character_id=_CAST_ID)
        skipped = client.post(f"{_BASE}/session/archive/skip", json=body)

    assert skipped.status_code == 200, skipped.text
    assert len(retractions) == 2, retractions
    assert "/internal/memory/新猫娘/theater/retract" in retractions[0]
    assert "/internal/memory/改后的猫娘/theater/retract" in retractions[1]
    # The intent is only dropped once the retraction followed the rename.
    assert store.pending_retract_intents(character_id=_CAST_ID) == []