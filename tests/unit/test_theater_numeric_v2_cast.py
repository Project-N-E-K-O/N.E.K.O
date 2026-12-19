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
from tests.unit.test_theater_numeric_v2_router import _client, _ConfigManager, _performance, numeric_theater_router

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
        # Tests may switch the current character; casting stays off unless a test enables it.
        self.current_name = "测试猫娘"

    def load_characters(self, *, require_authoritative=False) -> dict:
        cards = {
            "测试猫娘": _cast_card("测试猫娘", _CURRENT_ID, "安静而认真。"),
            self.cast_name: _cast_card(self.cast_name, _CAST_ID, "活泼而坦率。"),
        }
        names = ["测试猫娘"] + ([self.cast_name] if len(self.installed) > 1 else [])
        return {
            "当前猫娘": self.current_name,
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


class _FileBackedCastConfigManager(_CastConfigManager):
    """Cast fixture whose strict reads open a real characters.json file."""

    def __init__(self, root: Path):
        super().__init__(root)
        self.characters_path = root / "characters.json"
        self.authoritative_calls = 0

    def get_config_path(self, filename: str):
        if filename == "characters.json":
            return self.characters_path
        return self.config_dir / filename

    def write_cards(self, cards: dict, current: str = "测试猫娘") -> None:
        self.characters_path.write_text(
            json.dumps({"当前猫娘": current, "猫娘": cards}, ensure_ascii=False),
            encoding="utf-8",
        )

    def load_characters(self, *, require_authoritative=False) -> dict:
        if require_authoritative:
            self.authoritative_calls += 1
            raise OSError("an unrelated legacy card cannot write its migration back")
        return super().load_characters(require_authoritative=require_authoritative)


def _enable_file_casting(manager: _CastConfigManager) -> None:
    path = numeric_v2_identity.numeric_v2_cast_options_path(manager)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"cast_enabled": True, "cast_character_id": _CAST_ID}),
        encoding="utf-8",
    )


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
    from services.theater.numeric_v2_actor import NumericV2ActorUnavailableError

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
        with pytest.raises(NumericV2ActorUnavailableError, match="numeric_v2_actor_character_unavailable"):
            actor._character_profile()
        # Generation must stop instead of resuming under the turn-start name that now names the successor.
        with pytest.raises(NumericV2ActorUnavailableError, match="numeric_v2_actor_character_unavailable"):
            actor._current_catgirl_name()


def test_a_resolved_bound_character_without_persona_fields_keeps_the_empty_persona(tmp_path, monkeypatch):
    from services.theater.numeric_v2_actor import NumericV2Actor

    manager, client = _cast_client(tmp_path, monkeypatch)
    original = manager.load_characters

    def load_characters(*, require_authoritative=False):
        characters = original(require_authoritative=require_authoritative)
        characters["猫娘"][manager.cast_name] = _cast_card(manager.cast_name, _CAST_ID, "")
        return characters

    manager.load_characters = load_characters
    with client:
        _enable_casting(client, True, _CAST_ID)
        actor = NumericV2Actor(manager, catgirl_name="新猫娘", character_id=_CAST_ID)
        assert actor._current_catgirl_name() == "新猫娘"
        assert actor._character_profile() == ""


def test_a_bound_character_card_read_failure_stops_before_generation(tmp_path, monkeypatch):
    from services.theater.llm_context import CharacterProfileReadError
    from services.theater.numeric_v2_actor import NumericV2ActorUnavailableError

    manager, client = _cast_client(tmp_path, monkeypatch)
    original = manager.load_characters
    calls: list[bool] = []

    def load_characters(*, require_authoritative=False):
        calls.append(require_authoritative)
        if require_authoritative:
            raise OSError("character card file temporarily unreadable")
        # Default loaders may serve a process-cache copy when characters.json is unreadable;
        # strict bound-actor reads must not accept that stale copy as a live card.
        return original(require_authoritative=False)

    with client:
        _enable_casting(client, True, _CAST_ID)
        manager.load_characters = load_characters
        actor = NumericV2Actor(manager, catgirl_name="新猫娘", character_id=_CAST_ID)
        monkeypatch.setattr(actor, "_name_for_character_id", lambda: "新猫娘")
        with pytest.raises(NumericV2ActorUnavailableError, match="numeric_v2_actor_character_unavailable"):
            actor._character_profile()
        assert True in calls, "有角色 ID 的角色卡读取必须走 authoritative 读取"
        with pytest.raises(CharacterProfileReadError, match="character_profile_read_failed"):
            _load_character_profile(manager, "新猫娘", require_card=True)
        # An explicitly requested best-effort lookup keeps the legacy empty-persona fallback.
        assert _load_character_profile(manager, "新猫娘") == ""
        for error_type in (OSError, ValueError, FileNotFoundError):
            def failing_load_characters(*, require_authoritative=False, error_type=error_type):
                raise error_type("character card file temporarily unreadable")

            manager.load_characters = failing_load_characters
            with pytest.raises(CharacterProfileReadError, match="character_profile_read_failed"):
                _load_character_profile(manager, "新猫娘", require_card=True)
        assert _load_character_profile(manager, "新猫娘") == ""
        assert NumericV2Actor(manager, catgirl_name="新猫娘")._character_profile() == ""


def test_a_strict_bound_read_uses_one_file_snapshot_and_ignores_a_reused_old_name(tmp_path):
    manager = _FileBackedCastConfigManager(tmp_path)
    manager.write_cards({
        "测试猫娘": _cast_card("测试猫娘", _CURRENT_ID, "安静而认真。"),
        "改名猫娘": _cast_card("改名猫娘", _CAST_ID, "文件人设。"),
        # The turn started under the name "新猫娘"; another card now owns that name.
        "新猫娘": _cast_card("新猫娘", "character_" + "9" * 32, "继任者人设。"),
        # An unrelated legacy card without a persisted id would block an authoritative roster migration.
        "旧卡": {"昵称": "旧卡", "性格": "旧人设。"},
    })
    _enable_file_casting(manager)
    actor = NumericV2Actor(manager, catgirl_name="新猫娘", character_id=_CAST_ID)
    assert "文件人设" in actor._character_profile()
    assert "继任者人设" not in actor._character_profile()
    assert manager.authoritative_calls == 0


def test_a_strict_bound_read_opens_the_file_instead_of_using_a_clean_cache(tmp_path, monkeypatch):
    from services.theater.llm_context import CharacterProfileReadError

    manager = _FileBackedCastConfigManager(tmp_path)
    manager.write_cards({
        "测试猫娘": _cast_card("测试猫娘", _CURRENT_ID, "安静而认真。"),
        "新猫娘": _cast_card("新猫娘", _CAST_ID, "文件人设。"),
    })
    _enable_file_casting(manager)
    # The default loader can still serve its process-cache copy when the file cannot be opened.
    # Make the name its current character so the ordinary path does not take the cast roster check.
    manager.current_name = "新猫娘"
    assert "活泼而坦率" in _load_character_profile(manager, "新猫娘")
    real_open = open

    def fail_characters_open(file, *args, **kwargs):
        if Path(file) == manager.characters_path:
            raise PermissionError("characters.json cannot be opened")
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr("builtins.open", fail_characters_open)
    with pytest.raises(CharacterProfileReadError, match="character_profile_read_failed"):
        _load_character_profile(manager, "新猫娘", require_card=True, character_id=_CAST_ID)
    # The ordinary best-effort path keeps its cached fallback.
    assert "活泼而坦率" in _load_character_profile(manager, "新猫娘")


def test_a_bound_actor_does_not_resolve_its_name_before_the_strict_card_read(tmp_path, monkeypatch):
    manager = _FileBackedCastConfigManager(tmp_path)
    manager.write_cards({
        "测试猫娘": _cast_card("测试猫娘", _CURRENT_ID, "安静而认真。"),
        "改名猫娘": _cast_card("改名猫娘", _CAST_ID, "文件人设。"),
    })
    _enable_file_casting(manager)
    actor = NumericV2Actor(manager, catgirl_name="新猫娘", character_id=_CAST_ID)

    def unexpected_name_lookup():
        raise AssertionError("a bound actor must read its card by id, not via a separate name lookup")

    monkeypatch.setattr(actor, "_name_for_character_id", unexpected_name_lookup)
    assert "文件人设" in actor._character_profile()


def test_an_actor_without_a_binding_id_keeps_the_legacy_name_lookup(tmp_path, monkeypatch):
    from services.theater.numeric_v2_actor import NumericV2Actor

    manager, client = _cast_client(tmp_path, monkeypatch)
    with client:
        _enable_casting(client, True, _CAST_ID)
        # No binding id: the explicit name stays a best-effort lookup and never turns into a hard failure.
        assert "活泼而坦率" in NumericV2Actor(manager, catgirl_name="新猫娘")._character_profile()
        assert NumericV2Actor(manager, catgirl_name="不存在的猫娘")._character_profile() == ""
        assert "安静而认真" in NumericV2Actor(manager)._character_profile()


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


def test_cast_choices_read_the_current_character_and_roster_from_one_snapshot(tmp_path, monkeypatch):
    manager, _ = _cast_client(tmp_path, monkeypatch)
    original = manager.load_characters
    calls: list[bool] = []

    def switching_snapshot(*, require_authoritative=False):
        calls.append(require_authoritative)
        characters = original(require_authoritative=require_authoritative)
        # Reading twice would see the switch to cast_b between the two reads: the second
        # snapshot alone would filter cast_b out and hand the page an empty dropdown.
        characters["当前猫娘"] = "测试猫娘" if len(calls) == 1 else "新猫娘"
        return characters

    monkeypatch.setattr(manager, "load_characters", switching_snapshot)
    assert numeric_v2_identity.numeric_v2_cast_choices(manager) == [
        {"character_id": _CAST_ID, "name": "新猫娘"},
    ]
    assert calls == [True]

    def unavailable(*, require_authoritative=False):
        raise OSError("characters unreadable")

    monkeypatch.setattr(manager, "load_characters", unavailable)
    with pytest.raises(ValueError, match="current_catgirl_identity_unavailable"):
        numeric_v2_identity.numeric_v2_cast_choices(manager)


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


def test_forget_holds_the_character_lock_during_local_preparation_for_the_current_character(tmp_path, monkeypatch):
    manager, client = _cast_client(tmp_path, monkeypatch)
    observed: list[bool] = []
    original_prepare = numeric_theater_router.NumericV2ArchiveStore.prepare_forget

    def observing_prepare(self, **kwargs):
        observed.append(numeric_theater_router.character_config_mutation_lock.locked())
        return original_prepare(self, **kwargs)

    async def post(url, **kwargs):
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"ok": True, "forget_marker": "marker_1"},
        )

    monkeypatch.setattr(numeric_theater_router.NumericV2ArchiveStore, "prepare_forget", observing_prepare)
    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    with client:
        _enable_casting(client, True, _CAST_ID)
        current = client.post(f"{_BASE}/memory/forget", json={"story_id": _STORY_ID, "character_id": _CURRENT_ID})
        cast = client.post(f"{_BASE}/memory/forget", json={"story_id": _STORY_ID, "character_id": _CAST_ID})

    assert current.status_code == 200, current.text
    assert cast.status_code == 200, cast.text
    # Character deletion shares this lock: it either completes before admission (no intent is
    # created) or waits until the intent has been written and can include it in its manifest.
    assert observed == [True, True]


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
    retraction_payloads: list[dict] = []
    writes: list[str] = []
    write_payloads: list[dict] = []

    async def post(url, **kwargs):
        if url.endswith("/theater/retract"):
            retractions.append(unquote(url))
            retraction_payloads.append(kwargs["json"])
            if len(retractions) == 1:
                # The rename lands while the carried attempt is retracted under the old name.
                manager.cast_name = "改后的猫娘"
            return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"ok": True})
        writes.append(unquote(url))
        write_payloads.append(kwargs["json"])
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
    # The carried attempt is retracted under the old name, then retracted again because the
    # character moved to a new name while that request was in flight.
    assert len(retractions) == 2, retractions
    assert "/internal/memory/新猫娘/theater/retract" in retractions[0]
    assert "/internal/memory/改后的猫娘/theater/retract" in retractions[1]
    assert [payload["archive_request_id"] for payload in retraction_payloads] == [
        "theater_archive_earlier",
        "theater_archive_earlier",
    ]
    assert all(payload["theater_character_id"] == _CAST_ID for payload in retraction_payloads)
    # The new summary follows the same rename instead of landing in the old namespace.
    assert writes and "/cache/改后的猫娘" in writes[0], writes
    assert write_payloads[0]["theater_character_id"] == _CAST_ID


def test_archiving_follows_a_rename_after_an_identity_conflict_on_a_carried_retraction(
    tmp_path, monkeypatch
):
    """An identity refusal follows a rename that landed before memory handled the request."""

    manager, client = _cast_client(tmp_path, monkeypatch)
    retractions: list[str] = []
    retraction_payloads: list[dict] = []
    writes: list[str] = []
    write_payloads: list[dict] = []

    async def post(url, **kwargs):
        if url.endswith("/theater/retract"):
            retractions.append(unquote(url))
            retraction_payloads.append(kwargs["json"])
            if len(retractions) == 1:
                # Memory sees the old name already owned by a successor while the cast
                # character itself answers to the new name.
                manager.cast_name = "改后的猫娘"
                return SimpleNamespace(
                    status_code=409,
                    is_success=False,
                    content=b"{}",
                    json=lambda: {
                        "status": "error",
                        "ok": False,
                        "error_code": "theater_character_identity_mismatch",
                    },
                )
            return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"ok": True})
        writes.append(unquote(url))
        write_payloads.append(kwargs["json"])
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
        assert _submit_turn(client, "cast_turn_conflict").status_code == 200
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
    assert len(retractions) == 2, retractions
    assert "/internal/memory/新猫娘/theater/retract" in retractions[0]
    assert "/internal/memory/改后的猫娘/theater/retract" in retractions[1]
    assert [payload["archive_request_id"] for payload in retraction_payloads] == [
        "theater_archive_earlier",
        "theater_archive_earlier",
    ]
    assert all(payload["theater_character_id"] == _CAST_ID for payload in retraction_payloads)
    assert writes and "/cache/改后的猫娘" in writes[0], writes
    assert write_payloads[0]["theater_character_id"] == _CAST_ID


def test_skipping_follows_a_rename_after_an_identity_conflict_on_the_staged_retraction(
    tmp_path, monkeypatch
):
    """The staged archive's own retraction follows a rename after an identity refusal."""

    manager, client = _cast_client(tmp_path, monkeypatch)
    retractions: list[str] = []
    retraction_payloads: list[dict] = []

    async def post(url, **kwargs):
        if url.endswith("/theater/retract"):
            retractions.append(unquote(url))
            retraction_payloads.append(kwargs["json"])
            if len(retractions) == 1:
                manager.cast_name = "改后的猫娘"
                return SimpleNamespace(
                    status_code=409,
                    is_success=False,
                    content=b"{}",
                    json=lambda: {
                        "status": "error",
                        "ok": False,
                        "error_code": "theater_character_identity_mismatch",
                    },
                )
            return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"ok": True})
        # The first archive attempt fails, leaving the summary staged as possibly written.
        return SimpleNamespace(is_success=False, content=b"{}", json=lambda: {"ok": False})

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post)
    )
    body = {"story_id": _STORY_ID, "session_id": "cast_session", "revision": 1}
    with client:
        _enable_casting(client, True)
        assert _start_cast_session(client).status_code == 200
        assert _submit_turn(client, "cast_turn_conflict_skip").status_code == 200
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
        assert client.post(f"{_BASE}/session/archive", json=body).status_code == 502
        skipped = client.post(f"{_BASE}/session/archive/skip", json=body)

    assert skipped.status_code == 200, skipped.text
    assert len(retractions) == 2, retractions
    assert "/internal/memory/新猫娘/theater/retract" in retractions[0]
    assert "/internal/memory/改后的猫娘/theater/retract" in retractions[1]
    assert [payload["archive_request_id"] for payload in retraction_payloads] == [
        ended["archive_request_id"],
        ended["archive_request_id"],
    ]
    assert all(payload["theater_character_id"] == _CAST_ID for payload in retraction_payloads)


def test_skipping_keeps_a_failure_when_an_identity_conflict_does_not_follow_a_rename(
    tmp_path, monkeypatch
):
    """A conflict that persists under the same name is reported, not retried or marked skipped."""

    _, client = _cast_client(tmp_path, monkeypatch)
    retractions: list[dict] = []

    async def post(url, **kwargs):
        if url.endswith("/theater/retract"):
            retractions.append(kwargs["json"])
            return SimpleNamespace(
                status_code=409,
                is_success=False,
                content=b"{}",
                json=lambda: {
                    "status": "error",
                    "ok": False,
                    "error_code": "theater_character_identity_mismatch",
                },
            )
        return SimpleNamespace(is_success=False, content=b"{}", json=lambda: {"ok": False})

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post)
    )
    body = {"story_id": _STORY_ID, "session_id": "cast_session", "revision": 1}
    with client:
        _enable_casting(client, True)
        assert _start_cast_session(client).status_code == 200
        assert _submit_turn(client, "cast_turn_conflict_same_name").status_code == 200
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
        assert client.post(f"{_BASE}/session/archive", json=body).status_code == 502
        skipped = client.post(f"{_BASE}/session/archive/skip", json=body)

    assert skipped.status_code == 502, skipped.text
    assert skipped.json()["reason"] == "numeric_archive_memory_failed"
    assert len(retractions) == 1, retractions
    assert all(payload["theater_character_id"] == _CAST_ID for payload in retractions)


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


def test_cast_options_read_the_switch_once_so_off_never_carries_a_character(tmp_path, monkeypatch):
    """One read of the switch: "off" must never arrive beside the id another tab just enabled."""

    manager, client = _cast_client(tmp_path, monkeypatch)
    options_path = numeric_v2_identity.numeric_v2_cast_options_path(manager)
    options_path.parent.mkdir(parents=True, exist_ok=True)
    options_path.write_text(
        json.dumps({"cast_enabled": False, "cast_character_id": ""}), encoding="utf-8"
    )
    reads: list[Path] = []

    def switching(path):
        reads.append(path)
        # A second tab enables casting with B between two reads of the same file.
        if len(reads) == 1:
            return {"cast_enabled": False, "cast_character_id": ""}
        return {"cast_enabled": True, "cast_character_id": _CAST_ID}

    monkeypatch.setattr(numeric_v2_identity, "read_json", switching)
    with client:
        listed = client.get(f"{_BASE}/cast/options")

    # The page adopts both fields, so a second read could hand it "off" plus a character to load.
    assert len(reads) == 1, reads
    assert listed.json() == {
        "ok": True,
        "enabled": False,
        "character_id": "",
        "characters": [{"character_id": _CAST_ID, "name": "新猫娘"}],
    }


def test_cast_options_check_the_candidate_before_remembering_it_under_the_character_lock(
    tmp_path, monkeypatch
):
    """A character removed between the candidate check and the write must not be remembered."""

    manager, client = _cast_client(tmp_path, monkeypatch)
    reads_while_locked: list[bool] = []
    loading = manager.load_characters

    def recording(*, require_authoritative=False):
        reads_while_locked.append(numeric_theater_router.character_config_mutation_lock.locked())
        return loading(require_authoritative=require_authoritative)

    monkeypatch.setattr(manager, "load_characters", recording)
    with client:
        _enable_casting(client, True, _CAST_ID)

    # Character removal holds the same lock, so the install list is only trustworthy inside it.
    assert reads_while_locked
    assert all(reads_while_locked), reads_while_locked


def test_a_queued_retraction_stops_the_queue_once_the_character_stops_resolving(
    tmp_path, monkeypatch
):
    """A name the character lost may not be used for the rest of the queue either."""

    manager, client = _cast_client(tmp_path, monkeypatch)
    retractions: list[str] = []

    async def post(url, **kwargs):
        if url.endswith("/theater/retract"):
            retractions.append(unquote(url))
            # The character is removed while the first queued intent is retracted.
            manager.installed = ["测试猫娘"]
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
        queued_receipt = {
            "receipt_id": ended["end_receipt_id"],
            "story_id": _STORY_ID,
            "session_id": "cast_session",
            "character_id": _CAST_ID,
            "catgirl_name": "新猫娘",
            "pending_retractions": [
                {
                    "archive_request_id": "theater_archive_queued_a",
                    "archive_attempt": 1,
                    "archive_through_revision": 1,
                },
                {
                    "archive_request_id": "theater_archive_queued_b",
                    "archive_attempt": 1,
                    "archive_through_revision": 2,
                },
            ],
        }
        assert store.queue_retractions(queued_receipt) == 2
        skipped = client.post(f"{_BASE}/session/archive/skip", json=body)

    assert skipped.status_code == 409, skipped.text
    assert skipped.json()["reason"] == "numeric_end_receipt_character_mismatch"
    # Only the intent already in flight was retracted; the other never reached the old name.
    assert len(retractions) == 1, retractions
    assert len(store.pending_retract_intents(character_id=_CAST_ID)) == 2


def test_forget_uses_the_name_a_rename_moved_to_after_the_drain(tmp_path, monkeypatch):
    """A rename that keeps the character id must neither keep the old name nor refuse the new one."""

    manager = _RenamableCurrentManager(tmp_path)
    client = _client(tmp_path, monkeypatch, config_manager=manager)
    posted: list[str] = []

    async def post(url, **kwargs):
        posted.append(unquote(url))
        return SimpleNamespace(
            is_success=True, content=b"{}", json=lambda: {"ok": True, "forget_marker": "marker_1"}
        )

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post)
    )
    draining = numeric_theater_router._drain_queued_retractions

    async def renaming_drain(config_manager, store, binding, **kwargs):
        drained = await draining(config_manager, store, binding, **kwargs)
        # The rename lands after the binding was resolved and before the by-name forget.
        manager.current_name = "改后的猫娘"
        return drained

    monkeypatch.setattr(numeric_theater_router, "_drain_queued_retractions", renaming_drain)
    with client:
        forgotten = client.post(
            f"{_BASE}/memory/forget", json={"story_id": _STORY_ID, "character_id": _CURRENT_ID}
        )

    assert forgotten.status_code == 200, forgotten.text
    # The forget follows the rename instead of deleting under the old name or refusing the new one.
    assert len(posted) == 1, posted
    assert posted[0].endswith("/internal/memory/改后的猫娘/theater/forget"), posted

def test_a_carried_retraction_follows_the_rename_the_queue_already_found(tmp_path, monkeypatch):
    """A drain that discovered a rename must hand it to the caller's own retractions."""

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
        _carry_a_pending_retraction(tmp_path, ended)
        store = numeric_theater_router._archive_store(manager)
        queued = json.loads(
            (
                tmp_path / "theater" / "numeric_v2" / "end_receipts" / f"{ended['end_receipt_id']}.json"
            ).read_text(encoding="utf-8")
        )
        assert store.queue_retractions(queued) == 1
        skipped = client.post(f"{_BASE}/session/archive/skip", json=body)

    assert skipped.status_code == 200, skipped.text
    # Queued (old, new) then the carried attempt; the caller uses the name the drain settled on.
    assert len(retractions) == 3, retractions
    assert "/internal/memory/改后的猫娘/theater/retract" in retractions[2]

def test_archiving_keeps_using_the_name_of_a_character_that_is_no_longer_current(
    tmp_path, monkeypatch
):
    """Switching the current character mid-archive must not fail a summary that is still X's own."""

    manager, client = _cast_client(tmp_path, monkeypatch)
    writes: list[str] = []
    retractions: list[str] = []

    async def post(url, **kwargs):
        if url.endswith("/theater/retract"):
            retractions.append(unquote(url))
            # The user switches the current character while the retraction is in flight.
            manager.current_name = "新猫娘"
            return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"ok": True})
        writes.append(unquote(url))
        return SimpleNamespace(
            is_success=True, content=b"{}", json=lambda: {"status": "cached", "count": 1}
        )

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post)
    )
    with client:
        assert client.post(
            f"{_BASE}/session/start", json={"story_id": _STORY_ID, "session_id": "current_session"}
        ).status_code == 200
        assert client.post(
            f"{_BASE}/session/input",
            json={
                "story_id": _STORY_ID,
                "session_id": "current_session",
                "client_turn_id": "current_turn",
                "base_revision": 0,
                "message": "我在听。",
            },
        ).status_code == 200
        ended = client.post(
            f"{_BASE}/session/end",
            json={
                "story_id": _STORY_ID,
                "session_id": "current_session",
                "base_revision": 1,
                "base_lifecycle_revision": 0,
            },
        ).json()
        # A replaced receipt hands an earlier attempt over, so the rename window is the retraction.
        _carry_a_pending_retraction(tmp_path, ended)
        archived = client.post(
            f"{_BASE}/session/archive",
            json={
                "story_id": _STORY_ID,
                "session_id": "current_session",
                "revision": 1,
                "end_receipt_id": ended["end_receipt_id"],
                "archive_request_id": ended["archive_request_id"],
            },
        )
        stored = json.loads(
            (
                tmp_path / "theater" / "numeric_v2" / "end_receipts" / f"{ended['end_receipt_id']}.json"
            ).read_text(encoding="utf-8")
        )

    assert archived.status_code == 200, archived.text
    # The ended Session still belongs to 测试猫娘: its name never changed, only the current pick did.
    assert writes and "/cache/测试猫娘" in writes[0], writes
    assert stored["status"] == "written"


def _end_current_session(client, turn_id: str):
    """Play one turn as the current character and end it, returning the end receipt payload."""

    assert client.post(
        f"{_BASE}/session/start", json={"story_id": _STORY_ID, "session_id": "current_session"}
    ).status_code == 200
    assert client.post(
        f"{_BASE}/session/input",
        json={
            "story_id": _STORY_ID,
            "session_id": "current_session",
            "client_turn_id": turn_id,
            "base_revision": 0,
            "message": "我在听。",
        },
    ).status_code == 200
    return client.post(
        f"{_BASE}/session/end",
        json={
            "story_id": _STORY_ID,
            "session_id": "current_session",
            "base_revision": 1,
            "base_lifecycle_revision": 0,
        },
    ).json()


def _receipt_of(tmp_path, ended) -> dict:
    receipt_path = (
        tmp_path / "theater" / "numeric_v2" / "end_receipts" / f"{ended['end_receipt_id']}.json"
    )
    return json.loads(receipt_path.read_text(encoding="utf-8"))


def test_an_unrelated_broken_card_does_not_block_archiving_the_current_character(tmp_path, monkeypatch):
    """Only the cast path needs the whole roster; the current character's own card is enough."""

    manager, client = _cast_client(tmp_path, monkeypatch)
    writes: list[str] = []

    async def post(url, **kwargs):
        if url.endswith("/theater/retract"):
            return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"ok": True})
        writes.append(unquote(url))
        return SimpleNamespace(
            is_success=True, content=b"{}", json=lambda: {"status": "cached", "count": 1}
        )

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post)
    )
    with client:
        ended = _end_current_session(client, "broken_card_turn")
        _carry_a_pending_retraction(tmp_path, ended)
        loading = manager.load_characters

        def with_broken_card(*, require_authoritative=False):
            characters = loading(require_authoritative=require_authoritative)
            # An unrelated card became unreadable after the Session ended; the current one is intact.
            characters["猫娘"]["新猫娘"] = "损坏的卡片"
            return characters

        monkeypatch.setattr(manager, "load_characters", with_broken_card)
        archived = client.post(
            f"{_BASE}/session/archive",
            json={
                "story_id": _STORY_ID,
                "session_id": "current_session",
                "revision": 1,
                "end_receipt_id": ended["end_receipt_id"],
                "archive_request_id": ended["archive_request_id"],
            },
        )

    assert archived.status_code == 200, archived.text
    assert writes and "/cache/测试猫娘" in writes[0], writes
    assert _receipt_of(tmp_path, ended)["status"] == "written"


def test_cast_options_validate_the_remembered_character_against_the_returned_candidates(
    tmp_path, monkeypatch
):
    """The confirmed id and the dropdown entries must come from one roster snapshot."""

    manager, client = _cast_client(tmp_path, monkeypatch)
    with client:
        _enable_casting(client, True, _CAST_ID)
        reads: list[int] = []
        loading = manager.load_characters

        def shrinking(*, require_authoritative=False):
            reads.append(1)
            characters = loading(require_authoritative=require_authoritative)
            if len(reads) > 1:
                # B is deleted after the first snapshot: a second roster read would drop it.
                characters["猫娘"] = {"测试猫娘": characters["猫娘"]["测试猫娘"]}
            return characters

        monkeypatch.setattr(manager, "load_characters", shrinking)
        listed = client.get(f"{_BASE}/cast/options")

    # One snapshot supplies both the confirmed id and the dropdown candidates.
    assert len(reads) == 1, reads
    assert listed.json() == {
        "ok": True,
        "enabled": True,
        "character_id": _CAST_ID,
        "characters": [{"character_id": _CAST_ID, "name": "新猫娘"}],
    }


def test_archiving_a_cast_session_stops_when_casting_is_switched_off_mid_retraction(
    tmp_path, monkeypatch
):
    """A Session admitted through casting may not finish its write after the switch went off."""

    manager, client = _cast_client(tmp_path, monkeypatch)
    writes: list[str] = []

    async def post(url, **kwargs):
        if url.endswith("/theater/retract"):
            # The user switches casting off while the carried attempt is being retracted.
            numeric_v2_identity.numeric_v2_cast_options_path(manager).write_text(
                json.dumps({"cast_enabled": False, "cast_character_id": ""}), encoding="utf-8"
            )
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
        assert _submit_turn(client, "cast_turn_revoked").status_code == 200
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
    assert writes == []
    # Same archive_request_id, still retryable once casting is on again.
    assert _receipt_of(tmp_path, ended)["status"] == "pending"


def test_skipping_a_cast_session_stops_when_casting_is_switched_off_mid_retraction(
    tmp_path, monkeypatch
):
    """The final conflict cannot unsend a retraction, so the switch is checked before each one."""

    manager, client = _cast_client(tmp_path, monkeypatch)
    retractions: list[str] = []

    async def post(url, **kwargs):
        if url.endswith("/theater/retract"):
            retractions.append(unquote(url))
            numeric_v2_identity.numeric_v2_cast_options_path(manager).write_text(
                json.dumps({"cast_enabled": False, "cast_character_id": ""}), encoding="utf-8"
            )
            return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"ok": True})
        return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"status": "cached"})

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post)
    )
    body = {"story_id": _STORY_ID, "session_id": "cast_session", "revision": 1}
    with client:
        _enable_casting(client, True)
        assert _start_cast_session(client).status_code == 200
        assert _submit_turn(client, "cast_turn_skip_revoked").status_code == 200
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
        receipt_path = (
            tmp_path / "theater" / "numeric_v2" / "end_receipts" / f"{ended['end_receipt_id']}.json"
        )
        carried = json.loads(receipt_path.read_text(encoding="utf-8"))
        # Two inherited attempts, so a missing per-attempt check is observable.
        carried["pending_retractions"].append(
            {
                "archive_request_id": "theater_archive_earlier_second",
                "archive_attempt": 2,
                "archive_through_revision": 1,
            }
        )
        receipt_path.write_text(json.dumps(carried, ensure_ascii=False), encoding="utf-8")
        skipped = client.post(f"{_BASE}/session/archive/skip", json=body)

    assert skipped.status_code == 409, skipped.text
    assert skipped.json()["reason"] == "numeric_end_receipt_character_mismatch"
    # Only the attempt already in flight was sent; the second one waited for no response.
    assert len(retractions) == 1, retractions
    assert _receipt_of(tmp_path, ended)["status"] == "pending"


def test_a_queued_retraction_is_not_completed_under_a_name_that_changed_again(tmp_path, monkeypatch):
    """A retry that succeeded under a stale name is not a confirmation; the intent stays queued."""

    manager, client = _cast_client(tmp_path, monkeypatch)
    retractions: list[str] = []

    async def post(url, **kwargs):
        if url.endswith("/theater/retract"):
            retractions.append(unquote(url))
            # Every retry lands while yet another rename happens.
            manager.cast_name = f"改名{len(retractions)}"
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
        queued = _receipt_of(tmp_path, ended)
        queued["archive_attempt"] = 1
        assert store.queue_retractions(queued) == 1
        skipped = client.post(f"{_BASE}/session/archive/skip", json=body)

    assert skipped.status_code == 409, skipped.text
    assert skipped.json()["reason"] == "numeric_end_receipt_character_mismatch"
    # Bounded retries, and nothing is marked confirmed under a name the character already left.
    assert len(retractions) == 3, retractions
    assert len(store.pending_retract_intents(character_id=_CAST_ID)) == 1


def test_forget_retracts_in_flight_attempts_under_the_name_a_rename_moved_to(tmp_path, monkeypatch):
    """A rename landing before the in-flight retractions must redirect them and the forget alike."""

    manager = _RenamableCurrentManager(tmp_path)
    client = _client(tmp_path, monkeypatch, config_manager=manager)
    posted: list[str] = []

    async def post(url, **kwargs):
        posted.append(unquote(url))
        return SimpleNamespace(
            is_success=True, content=b"{}", json=lambda: {"ok": True, "forget_marker": "marker_1"}
        )

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post)
    )
    draining = numeric_theater_router._drain_queued_retractions

    async def renaming_drain(config_manager, store, binding, **kwargs):
        drained = await draining(config_manager, store, binding, **kwargs)
        # The rename lands while the character lock is released and the queue is empty.
        manager.current_name = "改后的猫娘"
        return drained

    monkeypatch.setattr(numeric_theater_router, "_drain_queued_retractions", renaming_drain)
    with client:
        ended = _end_current_session(client, "forget_in_flight_turn")
        # An unresolved archive attempt gives the forget something to retract by name.
        _carry_a_pending_retraction(tmp_path, ended)
        forgotten = client.post(
            f"{_BASE}/memory/forget", json={"story_id": _STORY_ID, "character_id": _CURRENT_ID}
        )

    assert forgotten.status_code == 200, forgotten.text
    # Neither the retraction nor the forget is addressed under the name already left.
    assert len(posted) == 2, posted
    assert posted[0].endswith("/internal/memory/改后的猫娘/theater/retract"), posted
    assert posted[1].endswith("/internal/memory/改后的猫娘/theater/forget"), posted


def test_archiving_a_cast_session_settles_a_write_the_memory_service_already_confirmed(
    tmp_path, monkeypatch
):
    """Switching casting off while /cache is in flight must not refuse a write memory accepted."""

    manager, client = _cast_client(tmp_path, monkeypatch)
    writes: list[str] = []

    async def post(url, **kwargs):
        if url.endswith("/theater/retract"):
            return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"ok": True})
        writes.append(unquote(url))
        # The switch goes off after this request was sent; the memory service still accepts it.
        numeric_v2_identity.numeric_v2_cast_options_path(manager).write_text(
            json.dumps({"cast_enabled": False, "cast_character_id": ""}), encoding="utf-8"
        )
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
        assert _submit_turn(client, "cast_turn_settled").status_code == 200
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
        archived = client.post(f"{_BASE}/session/archive", json=body)

    assert archived.status_code == 200, archived.text
    assert archived.json()["status"] == "written"
    assert writes and "/cache/新猫娘" in writes[0], writes
    assert _receipt_of(tmp_path, ended)["status"] == "written"


def test_archiving_a_cast_session_stops_between_queued_retractions_when_casting_is_switched_off(
    tmp_path, monkeypatch
):
    """The drain's guard stops the next queued retraction once the switch is off mid-queue."""

    manager, client = _cast_client(tmp_path, monkeypatch)
    retractions: list[str] = []

    async def post(url, **kwargs):
        retractions.append(unquote(url))
        numeric_v2_identity.numeric_v2_cast_options_path(manager).write_text(
            json.dumps({"cast_enabled": False, "cast_character_id": ""}), encoding="utf-8"
        )
        return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"ok": True})

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post)
    )
    body = {"story_id": _STORY_ID, "session_id": "cast_session", "revision": 1}
    with client:
        _enable_casting(client, True)
        assert _start_cast_session(client).status_code == 200
        assert _submit_turn(client, "cast_turn_queue_guard").status_code == 200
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
        store = numeric_theater_router._archive_store(manager)
        queued_receipt = {
            "receipt_id": ended["end_receipt_id"],
            "story_id": _STORY_ID,
            "session_id": "cast_session",
            "character_id": _CAST_ID,
            "catgirl_name": "新猫娘",
            "pending_retractions": [
                {
                    "archive_request_id": "theater_archive_queued_a",
                    "archive_attempt": 1,
                    "archive_through_revision": 1,
                },
                {
                    "archive_request_id": "theater_archive_queued_b",
                    "archive_attempt": 1,
                    "archive_through_revision": 2,
                },
            ],
        }
        assert store.queue_retractions(queued_receipt) == 2
        archived = client.post(f"{_BASE}/session/archive", json=body)

    assert archived.status_code == 409, archived.text
    assert archived.json()["reason"] == "catgirl_changed_requires_new_session"
    # Only the intent already in flight went out; the second stays queued and nothing was written.
    assert len(retractions) == 1, retractions
    assert len(store.pending_retract_intents(character_id=_CAST_ID)) == 1
    assert _receipt_of(tmp_path, ended)["status"] == "pending"


def test_skipping_a_cast_session_stops_between_queued_retractions_when_casting_is_switched_off(
    tmp_path, monkeypatch
):
    """Same guard on the skip path: a revoked admission may not send the rest of the queue."""

    manager, client = _cast_client(tmp_path, monkeypatch)
    retractions: list[str] = []

    async def post(url, **kwargs):
        if url.endswith("/theater/retract"):
            retractions.append(unquote(url))
            numeric_v2_identity.numeric_v2_cast_options_path(manager).write_text(
                json.dumps({"cast_enabled": False, "cast_character_id": ""}), encoding="utf-8"
            )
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
        queued_receipt = {
            "receipt_id": ended["end_receipt_id"],
            "story_id": _STORY_ID,
            "session_id": "cast_session",
            "character_id": _CAST_ID,
            "catgirl_name": "新猫娘",
            "pending_retractions": [
                {
                    "archive_request_id": "theater_archive_queued_a",
                    "archive_attempt": 1,
                    "archive_through_revision": 1,
                },
                {
                    "archive_request_id": "theater_archive_queued_b",
                    "archive_attempt": 1,
                    "archive_through_revision": 2,
                },
            ],
        }
        assert store.queue_retractions(queued_receipt) == 2
        skipped = client.post(f"{_BASE}/session/archive/skip", json=body)

    assert skipped.status_code == 409, skipped.text
    assert skipped.json()["reason"] == "numeric_end_receipt_character_mismatch"
    assert len(retractions) == 1, retractions
    assert len(store.pending_retract_intents(character_id=_CAST_ID)) == 1


def test_archiving_a_cast_session_reports_a_storage_failure_when_the_receipt_cannot_reset(
    tmp_path, monkeypatch
):
    """A receipt that could not be returned to pending is not reported as a retryable conflict."""

    manager, client = _cast_client(tmp_path, monkeypatch)
    original_aupdate = numeric_theater_router.NumericV2ArchiveStore.aupdate

    async def failing_aupdate(self, receipt, *, status, **kwargs):
        if status == "pending":
            raise numeric_theater_router.NumericV2ArchiveError("numeric_end_receipt_write_failed")
        return await original_aupdate(self, receipt, status=status, **kwargs)

    async def post(url, **kwargs):
        if url.endswith("/theater/retract"):
            # The user switches casting off while the carried attempt is being retracted.
            numeric_v2_identity.numeric_v2_cast_options_path(manager).write_text(
                json.dumps({"cast_enabled": False, "cast_character_id": ""}), encoding="utf-8"
            )
            return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"ok": True})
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
        assert _submit_turn(client, "cast_turn_reset_failed").status_code == 200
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
        monkeypatch.setattr(
            numeric_theater_router.NumericV2ArchiveStore, "aupdate", failing_aupdate
        )
        archived = client.post(f"{_BASE}/session/archive", json=body)

    assert archived.status_code == 502, archived.text
    assert archived.json()["reason"] == "numeric_archive_memory_failed"
    # The receipt still says "writing" and keeps the staged archive and request id for a retry.
    assert _receipt_of(tmp_path, ended)["status"] == "writing"

def test_queued_retractions_resolve_the_name_again_after_the_queue_read(tmp_path, monkeypatch):
    """A rename landing while the queue is read must not send any queued retraction to the old name."""

    manager, client = _cast_client(tmp_path, monkeypatch)
    retractions: list[str] = []
    original_pending = numeric_theater_router.NumericV2ArchiveStore.pending_retract_intents

    def renaming_pending(self, *, character_id, legacy_catgirl_name=""):
        manager.cast_name = "改后的猫娘"
        return original_pending(
            self, character_id=character_id, legacy_catgirl_name=legacy_catgirl_name
        )

    async def post(url, **kwargs):
        if url.endswith("/theater/retract"):
            retractions.append(unquote(url))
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
        queued_receipt = {
            "receipt_id": ended["end_receipt_id"],
            "story_id": _STORY_ID,
            "session_id": "cast_session",
            "character_id": _CAST_ID,
            "catgirl_name": "新猫娘",
            "pending_retractions": [
                {
                    "archive_request_id": "theater_archive_queued_a",
                    "archive_attempt": 1,
                    "archive_through_revision": 1,
                },
                {
                    "archive_request_id": "theater_archive_queued_b",
                    "archive_attempt": 1,
                    "archive_through_revision": 2,
                },
            ],
        }
        assert store.queue_retractions(queued_receipt) == 2
        monkeypatch.setattr(
            numeric_theater_router.NumericV2ArchiveStore, "pending_retract_intents", renaming_pending
        )
        skipped = client.post(f"{_BASE}/session/archive/skip", json=body)

    assert skipped.status_code == 200, skipped.text
    # Both intents went out under the name the character answers to after the queue read.
    assert len(retractions) == 2, retractions
    assert all("改后的猫娘" in url for url in retractions), retractions
    assert store.pending_retract_intents(character_id=_CAST_ID) == []


def test_archiving_a_cast_session_follows_a_rename_landed_during_an_empty_queue_read(
    tmp_path, monkeypatch
):
    """An empty queue still refreshes the name, so the receipt's own retraction never uses the old one."""

    manager, client = _cast_client(tmp_path, monkeypatch)
    retractions: list[str] = []
    writes: list[str] = []
    original_pending = numeric_theater_router.NumericV2ArchiveStore.pending_retract_intents

    def renaming_pending(self, *, character_id, legacy_catgirl_name=""):
        manager.cast_name = "改后的猫娘"
        return original_pending(
            self, character_id=character_id, legacy_catgirl_name=legacy_catgirl_name
        )

    async def post(url, **kwargs):
        if url.endswith("/theater/retract"):
            retractions.append(unquote(url))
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
        assert _submit_turn(client, "cast_turn_empty_queue_rename").status_code == 200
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
        monkeypatch.setattr(
            numeric_theater_router.NumericV2ArchiveStore, "pending_retract_intents", renaming_pending
        )
        archived = client.post(f"{_BASE}/session/archive", json=body)

    assert archived.status_code == 200, archived.text
    assert archived.json()["status"] == "written"
    assert len(retractions) == 1, retractions
    assert "改后的猫娘" in retractions[0], retractions
    assert len(writes) == 1 and "改后的猫娘" in writes[0], writes


def test_memory_stories_keeps_the_local_forget_list_when_the_memory_service_is_down(
    tmp_path, monkeypatch
):
    """No summary was read under the name, so a rename during the failed read keeps the local list."""

    manager = _RenamableCurrentManager(tmp_path)
    client = _client(tmp_path, monkeypatch, config_manager=manager)

    async def get(url, **kwargs):
        # The character is renamed while the memory service times out.
        manager.current_name = "改后的猫娘"
        raise OSError("memory offline")

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(get=get)
    )
    with client:
        store = numeric_theater_router._archive_store(manager)
        store.prepare_forget(
            story_id="deleted_story", character_id=_CURRENT_ID, legacy_catgirl_name="测试猫娘"
        )
        listed = client.get(f"{_BASE}/memory/stories")

    assert listed.status_code == 200, listed.text
    assert listed.json() == {
        "ok": True,
        "stories": [
            {
                "story_id": "deleted_story",
                "title": "deleted_story",
                "memory_summaries": [],
                "forget_pending": True,
                "memory_only": True,
            }
        ],
        "character_id": _CURRENT_ID,
        "memory_available": False,
    }


def test_forget_follows_a_rename_that_lands_while_retracting_its_attempts(tmp_path, monkeypatch):
    """A rename during one retraction must carry the next retraction and the forget to the new name."""

    manager = _RenamableCurrentManager(tmp_path)
    client = _client(tmp_path, monkeypatch, config_manager=manager)
    posted: list[str] = []
    posted_payloads: list[dict] = []
    retractions = 0

    async def post(url, **kwargs):
        nonlocal retractions
        posted.append(unquote(url))
        posted_payloads.append(kwargs["json"])
        if url.endswith("/theater/retract"):
            retractions += 1
            if retractions == 1:
                # The rename lands while the first in-flight attempt is retracted.
                manager.current_name = "改后的猫娘"
            return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"ok": True})
        return SimpleNamespace(
            is_success=True, content=b"{}", json=lambda: {"ok": True, "forget_marker": "marker_1"}
        )

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post)
    )
    with client:
        ended = _end_current_session(client, "forget_mid_retract_turn")
        _carry_a_pending_retraction(tmp_path, ended)
        receipt_path = (
            tmp_path / "theater" / "numeric_v2" / "end_receipts" / f"{ended['end_receipt_id']}.json"
        )
        carried = json.loads(receipt_path.read_text(encoding="utf-8"))
        carried["pending_retractions"].append(
            {
                "archive_request_id": "theater_archive_earlier_second",
                "archive_attempt": 2,
                "archive_through_revision": 1,
            }
        )
        receipt_path.write_text(json.dumps(carried, ensure_ascii=False), encoding="utf-8")
        forgotten = client.post(
            f"{_BASE}/memory/forget", json={"story_id": _STORY_ID, "character_id": _CURRENT_ID}
        )

    assert forgotten.status_code == 200, forgotten.text
    # The first attempt is retried under the new name before the second attempt and the forget
    # are sent; every obligation is settled by archive_request_id.
    assert len(posted) == 4, posted
    assert posted[0].endswith("/internal/memory/测试猫娘/theater/retract"), posted
    assert posted[1].endswith("/internal/memory/改后的猫娘/theater/retract"), posted
    assert posted[2].endswith("/internal/memory/改后的猫娘/theater/retract"), posted
    assert posted[3].endswith("/internal/memory/改后的猫娘/theater/forget"), posted
    assert [payload["archive_request_id"] for payload in posted_payloads[:3]] == [
        "theater_archive_earlier",
        "theater_archive_earlier",
        "theater_archive_earlier_second",
    ]
    assert posted_payloads[3]["story_id"] == _STORY_ID
    # The current character's own path predates casting and must not add the
    # receiver-side roster read as a completion condition.
    assert all("theater_character_id" not in payload for payload in posted_payloads)


def test_forget_stops_retracting_attempts_once_the_character_no_longer_resolves(tmp_path, monkeypatch):
    """A character that vanished mid-retraction leaves the rest to the story tombstone."""

    manager = _RenamableCurrentManager(tmp_path)
    client = _client(tmp_path, monkeypatch, config_manager=manager)
    posted: list[str] = []
    removed = False

    async def post(url, **kwargs):
        nonlocal removed
        posted.append(unquote(url))
        if url.endswith("/theater/retract"):
            removed = True
            return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"ok": True})
        return SimpleNamespace(
            is_success=True, content=b"{}", json=lambda: {"ok": True, "forget_marker": "marker_1"}
        )

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post)
    )
    with client:
        ended = _end_current_session(client, "forget_removed_mid_retract_turn")
        _carry_a_pending_retraction(tmp_path, ended)
        receipt_path = (
            tmp_path / "theater" / "numeric_v2" / "end_receipts" / f"{ended['end_receipt_id']}.json"
        )
        carried = json.loads(receipt_path.read_text(encoding="utf-8"))
        carried["pending_retractions"].append(
            {
                "archive_request_id": "theater_archive_earlier_second",
                "archive_attempt": 2,
                "archive_through_revision": 1,
            }
        )
        receipt_path.write_text(json.dumps(carried, ensure_ascii=False), encoding="utf-8")
        loading = manager.load_characters

        def without_the_character(*, require_authoritative=False):
            if removed:
                return {"当前猫娘": "", "猫娘": {}, "主人": {"昵称": "哥哥"}}
            return loading(require_authoritative=require_authoritative)

        monkeypatch.setattr(manager, "load_characters", without_the_character)
        blocked = client.post(
            f"{_BASE}/memory/forget", json={"story_id": _STORY_ID, "character_id": _CURRENT_ID}
        )

    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["reason"] == "catgirl_changed_requires_refresh"
    # Only the attempt already in flight was sent; the second one and the forget waited for no stale name.
    assert len(posted) == 1, posted
    assert posted[0].endswith("/internal/memory/测试猫娘/theater/retract"), posted


def test_carried_and_staged_retractions_follow_a_rename_between_attempts(tmp_path, monkeypatch):
    """Each inherited attempt and the staged archive retract resolve the cast name right before sending."""

    manager, client = _cast_client(tmp_path, monkeypatch)
    retractions: list[str] = []
    retraction_payloads: list[dict] = []

    async def post(url, **kwargs):
        if url.endswith("/theater/retract"):
            retractions.append(unquote(url))
            retraction_payloads.append(kwargs["json"])
            if len(retractions) == 1:
                # The rename lands while the first carried attempt is retracted.
                manager.cast_name = "改后的猫娘"
            return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"ok": True})
        # The archive attempt fails, leaving the summary staged as possibly written.
        return SimpleNamespace(is_success=False, content=b"{}", json=lambda: {"ok": False})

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
        staged_archive_request_id = ended["archive_request_id"]
        assert client.post(f"{_BASE}/session/archive", json=body).status_code == 502
        receipt_path = (
            tmp_path / "theater" / "numeric_v2" / "end_receipts" / f"{ended['end_receipt_id']}.json"
        )
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        # Two inherited attempts, so a missing per-attempt refresh is observable.
        receipt["pending_retractions"] = [
            {
                "archive_request_id": "theater_archive_earlier_first",
                "archive_attempt": 1,
                "archive_through_revision": 1,
            },
            {
                "archive_request_id": "theater_archive_earlier_second",
                "archive_attempt": 2,
                "archive_through_revision": 1,
            },
        ]
        receipt_path.write_text(json.dumps(receipt, ensure_ascii=False), encoding="utf-8")
        skipped = client.post(f"{_BASE}/session/archive/skip", json=body)

    assert skipped.status_code == 200, skipped.text
    # The first carried attempt is retried under the new name after the rename, then the
    # second carried attempt and the staged archive retract follow; every obligation is
    # identified by archive_request_id.
    assert len(retractions) == 4, retractions
    assert "/internal/memory/新猫娘/theater/retract" in retractions[0], retractions
    assert "/internal/memory/改后的猫娘/theater/retract" in retractions[1], retractions
    assert "/internal/memory/改后的猫娘/theater/retract" in retractions[2], retractions
    assert "/internal/memory/改后的猫娘/theater/retract" in retractions[3], retractions
    assert [payload["archive_request_id"] for payload in retraction_payloads] == [
        "theater_archive_earlier_first",
        "theater_archive_earlier_first",
        "theater_archive_earlier_second",
        staged_archive_request_id,
    ]
    assert all(payload["theater_character_id"] == _CAST_ID for payload in retraction_payloads)


def test_carried_retractions_stop_when_the_character_is_removed_between_attempts(tmp_path, monkeypatch):
    """Once the cast character resolves to no name, the remaining inherited attempts are not sent."""

    manager, client = _cast_client(tmp_path, monkeypatch)
    retractions: list[str] = []

    async def post(url, **kwargs):
        if url.endswith("/theater/retract"):
            retractions.append(unquote(url))
            if len(retractions) == 1:
                # The character is removed while the first carried attempt is retracted.
                manager.installed = ["测试猫娘"]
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
        _carry_a_pending_retraction(tmp_path, ended)
        receipt_path = (
            tmp_path / "theater" / "numeric_v2" / "end_receipts" / f"{ended['end_receipt_id']}.json"
        )
        carried = json.loads(receipt_path.read_text(encoding="utf-8"))
        carried["pending_retractions"].append(
            {
                "archive_request_id": "theater_archive_earlier_second",
                "archive_attempt": 2,
                "archive_through_revision": 1,
            }
        )
        receipt_path.write_text(json.dumps(carried, ensure_ascii=False), encoding="utf-8")
        skipped = client.post(f"{_BASE}/session/archive/skip", json=body)

    assert skipped.status_code == 409, skipped.text
    assert skipped.json()["reason"] == "numeric_end_receipt_character_mismatch"
    # Only the attempt already in flight was sent; the second one waited for no response.
    assert len(retractions) == 1, retractions
    assert _receipt_of(tmp_path, ended)["status"] == "pending"


def test_a_failed_last_queued_retraction_still_hands_back_the_current_name(tmp_path, monkeypatch):
    """A queued failure is not an archive failure, but the caller's own forget uses the refreshed name."""

    manager = _RenamableCurrentManager(tmp_path)
    client = _client(tmp_path, monkeypatch, config_manager=manager)
    posted: list[str] = []

    async def post(url, **kwargs):
        posted.append(unquote(url))
        if url.endswith("/theater/retract"):
            # The rename lands while the queued retraction is sent, which then fails.
            manager.current_name = "改后的猫娘"
            return SimpleNamespace(is_success=False, content=b"{}", json=lambda: {"ok": False})
        return SimpleNamespace(
            is_success=True, content=b"{}", json=lambda: {"ok": True, "forget_marker": "marker_1"}
        )

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post)
    )
    with client:
        ended = _end_current_session(client, "forget_queue_failure_turn")
        store = numeric_theater_router._archive_store(manager)
        queued_receipt = {
            "receipt_id": ended["end_receipt_id"],
            "story_id": _STORY_ID,
            "session_id": "current_session",
            "character_id": _CURRENT_ID,
            "catgirl_name": "测试猫娘",
            "pending_retractions": [
                {
                    "archive_request_id": "theater_archive_queued_failing",
                    "archive_attempt": 1,
                    "archive_through_revision": 1,
                }
            ],
        }
        assert store.queue_retractions(queued_receipt) == 1
        real_drain = numeric_theater_router._drain_queued_retractions
        drained_bindings: list[dict[str, str] | None] = []

        async def recording_drain(*args, **kwargs):
            result = await real_drain(*args, **kwargs)
            drained_bindings.append(result)
            return result

        monkeypatch.setattr(
            numeric_theater_router, "_drain_queued_retractions", recording_drain
        )
        forgotten = client.post(
            f"{_BASE}/memory/forget", json={"story_id": _STORY_ID, "character_id": _CURRENT_ID}
        )
        remaining = store.pending_retract_intents(character_id=_CURRENT_ID)

    assert forgotten.status_code == 200, forgotten.text
    # The drain itself hands back the name the character answers to now, so the forget's
    # later refresh cannot hide a stale return value.
    assert len(drained_bindings) == 1, drained_bindings
    assert drained_bindings[0] is not None
    assert drained_bindings[0]["catgirl_name"] == "改后的猫娘"
    # The failed intent stays queued, while the forget itself follows the renamed character.
    assert len(remaining) == 1, remaining
    assert len(posted) == 2, posted
    assert posted[0].endswith("/internal/memory/测试猫娘/theater/retract"), posted
    assert posted[1].endswith("/internal/memory/改后的猫娘/theater/forget"), posted


def test_ordinary_start_does_not_become_a_cast_start_when_character_switches_during_opening(
    tmp_path, monkeypatch
):
    manager, client = _cast_client(tmp_path, monkeypatch)
    switched = False

    async def switch_during_opening(*_args, **_kwargs):
        nonlocal switched
        manager.current_name = "新猫娘"
        switched = True
        return _performance("开场不应按选角提交。", opening=True)

    monkeypatch.setattr(
        numeric_theater_router.NumericV2Actor,
        "generate_opening",
        switch_during_opening,
    )
    with client:
        _enable_casting(client, True)
        blocked = client.post(
            f"{_BASE}/session/start",
            json={
                "story_id": _STORY_ID,
                "session_id": "ordinary_switch",
                "character_id": _CURRENT_ID,
            },
        )

    assert switched
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["reason"] == "catgirl_changed_requires_new_session"
    assert not list((tmp_path / "theater" / "numeric_v2" / "sessions").glob("*.json"))


def test_archiving_reports_a_memory_identity_conflict_as_a_character_conflict(
    tmp_path, monkeypatch
):
    manager, client = _cast_client(tmp_path, monkeypatch)
    posted: list[str] = []

    async def post(url, **kwargs):
        posted.append(unquote(url))
        return SimpleNamespace(
            status_code=409,
            is_success=False,
            content=b"{}",
            json=lambda: {
                "status": "error",
                "ok": False,
                "error_code": "theater_character_identity_mismatch",
                "detail": "theater_character_identity_mismatch",
                "message": "theater_character_identity_mismatch",
            },
        )

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post)
    )
    body = {"story_id": _STORY_ID, "session_id": "cast_session", "revision": 1}
    with client:
        _enable_casting(client, True)
        assert _start_cast_session(client).status_code == 200
        assert _submit_turn(client, "cast_turn_identity_conflict").status_code == 200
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
        archived = client.post(f"{_BASE}/session/archive", json=body)

    assert archived.status_code == 409, archived.text
    assert archived.json()["reason"] == "catgirl_changed_requires_new_session"
    assert posted and posted[0].endswith("/cache/新猫娘"), posted
    assert _receipt_of(tmp_path, ended)["status"] == "pending"


def test_skipping_after_a_failed_written_receipt_retracts_the_staged_summary(
    tmp_path, monkeypatch
):
    """A failed receipt update must leave the staged copy behind so skip still retracts."""

    manager, client = _cast_client(tmp_path, monkeypatch)
    retractions: list[str] = []

    async def post(url, **kwargs):
        if url.endswith("/theater/retract"):
            retractions.append(unquote(url))
            return SimpleNamespace(status_code=200, is_success=True, content=b"{}", json=lambda: {"ok": True})
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"status": "cached", "count": 1},
        )

    original_update = numeric_theater_router.NumericV2ArchiveStore.aupdate

    async def fail_written_update(self, receipt, *, status, **kwargs):
        if status == "written":
            raise numeric_theater_router.MaintenanceModeError(
                "applying_snapshot", operation="save", target="theater/receipts"
            )
        return await original_update(self, receipt, status=status, **kwargs)

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post)
    )
    monkeypatch.setattr(
        numeric_theater_router.NumericV2ArchiveStore, "aupdate", fail_written_update
    )
    body = {"story_id": _STORY_ID, "session_id": "cast_session", "revision": 1}
    with client:
        _enable_casting(client, True)
        assert _start_cast_session(client).status_code == 200
        assert _submit_turn(client, "cast_turn_skip_after_receipt_failure").status_code == 200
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
        with pytest.raises(numeric_theater_router.MaintenanceModeError):
            client.post(f"{_BASE}/session/archive", json=body)
        store = numeric_theater_router._archive_store(manager)
        assert store.has_staged_public_archive(ended["end_receipt_id"])
        skipped = client.post(f"{_BASE}/session/archive/skip", json=body)

    assert skipped.status_code == 200, skipped.text
    assert len(retractions) == 1, retractions
    assert retractions[0].endswith("/internal/memory/新猫娘/theater/retract"), retractions
    assert _receipt_of(tmp_path, ended)["status"] == "skipped"


def test_archive_retry_commits_a_staged_copy_left_by_a_failed_written_receipt_commit(
    tmp_path, monkeypatch
):
    manager, client = _cast_client(tmp_path, monkeypatch)

    async def post(url, **kwargs):
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"status": "cached", "count": 1},
        )

    original_commit = numeric_theater_router.NumericV2ArchiveStore.acommit_staged_public_archive
    commit_calls = 0
    retry_lock_state: dict[str, bool] = {}

    async def fail_first_commit(self, receipt):
        nonlocal commit_calls
        commit_calls += 1
        if commit_calls == 1:
            raise OSError("cold archive publish failed")
        if commit_calls == 2:
            retry_lock_state["memory"] = numeric_theater_router._memory_operation_lock(
                manager, _STORY_ID
            ).locked()
            retry_lock_state["character"] = (
                numeric_theater_router.character_config_mutation_lock.locked()
            )
        return await original_commit(self, receipt)

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post)
    )
    monkeypatch.setattr(
        numeric_theater_router.NumericV2ArchiveStore,
        "acommit_staged_public_archive",
        fail_first_commit,
    )
    body = {"story_id": _STORY_ID, "session_id": "cast_session", "revision": 1}
    with client:
        _enable_casting(client, True)
        assert _start_cast_session(client).status_code == 200
        assert _submit_turn(client, "cast_turn_retry_commit").status_code == 200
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
        first = client.post(f"{_BASE}/session/archive", json=body)
        assert first.status_code == 502, first.text
        assert first.json()["archive_status"] == "written"
        assert first.json()["archive_public_pending"] is True
        store = numeric_theater_router._archive_store(manager)
        assert _receipt_of(tmp_path, ended)["status"] == "written"
        assert store.has_staged_public_archive(ended["end_receipt_id"])
        active_pending = client.get(
            f"{_BASE}/session/active", params={"story_id": _STORY_ID, "character_id": _CAST_ID}
        )
        assert active_pending.status_code == 200, active_pending.text
        assert active_pending.json()["archive_status"] == "written"
        assert active_pending.json()["archive_public_pending"] is True
        retried = client.post(f"{_BASE}/session/archive", json=body)
        active_done = client.get(
            f"{_BASE}/session/active", params={"story_id": _STORY_ID, "character_id": _CAST_ID}
        )

    assert retried.status_code == 200, retried.text
    assert retried.json()["status"] == "already_written"
    assert commit_calls == 2
    assert retry_lock_state == {"memory": True, "character": True}
    assert not store.has_staged_public_archive(ended["end_receipt_id"])
    assert list(store.public_archive_root.glob("*.json"))
    assert active_done.status_code == 200, active_done.text
    assert active_done.json()["archive_status"] == "written"
    assert active_done.json()["archive_public_pending"] is False


def test_written_archive_retry_rechecks_forget_inside_the_memory_lock(tmp_path, monkeypatch):
    manager, client = _cast_client(tmp_path, monkeypatch)

    async def post(url, **kwargs):
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"status": "cached", "count": 1},
        )

    original_commit = numeric_theater_router.NumericV2ArchiveStore.acommit_staged_public_archive
    original_lock = numeric_theater_router._memory_operation_lock
    commit_calls = 0
    injected = {"forget": False}

    async def fail_first_commit(self, receipt):
        nonlocal commit_calls
        commit_calls += 1
        if commit_calls == 1:
            raise OSError("cold archive publish failed")
        return await original_commit(self, receipt)

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post)
    )
    monkeypatch.setattr(
        numeric_theater_router.NumericV2ArchiveStore,
        "acommit_staged_public_archive",
        fail_first_commit,
    )
    body = {"story_id": _STORY_ID, "session_id": "cast_session", "revision": 1}
    with client:
        _enable_casting(client, True)
        assert _start_cast_session(client).status_code == 200
        assert _submit_turn(client, "cast_turn_retry_commit_forget_race").status_code == 200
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
        first = client.post(f"{_BASE}/session/archive", json=body)
        assert first.status_code == 502, first.text
        assert first.json()["archive_status"] == "written"
        assert first.json()["archive_public_pending"] is True
        store = numeric_theater_router._archive_store(manager)

        class _ForgetAfterMemoryLock:
            def __init__(self, inner):
                self.inner = inner

            async def __aenter__(self):
                await self.inner.__aenter__()
                if not injected["forget"]:
                    injected["forget"] = True
                    # The forget intent lands after this retry read pending_forget but
                    # before it re-reads inside the shared memory lock.
                    store._write(
                        store._forget_path(_STORY_ID, _CAST_ID),
                        {
                            "schema": "neko.theater.forget.v1",
                            "story_id": _STORY_ID,
                            "character_id": _CAST_ID,
                        },
                    )
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return await self.inner.__aexit__(exc_type, exc, tb)

        monkeypatch.setattr(
            numeric_theater_router,
            "_memory_operation_lock",
            lambda config_manager, story_id: _ForgetAfterMemoryLock(
                original_lock(config_manager, story_id)
            ),
        )
        retried = client.post(f"{_BASE}/session/archive", json=body)

    assert injected["forget"] is True
    assert retried.status_code == 409, retried.text
    assert retried.json().get("reason") == "numeric_theater_memory_forget_pending", retried.json()
    assert commit_calls == 1
    assert store.has_staged_public_archive(ended["end_receipt_id"])
    assert not store._public_archive_path("cast_session").is_file()


def test_forget_decides_cast_authorization_from_the_binding_admitted_under_the_lock(
    tmp_path, monkeypatch
):
    manager, client = _cast_client(tmp_path, monkeypatch)
    payloads: list[dict] = []
    lock_state_during_post: list[bool] = []
    original_character_lock = numeric_theater_router.character_config_mutation_lock

    async def post(url, **kwargs):
        payloads.append(kwargs["json"])
        lock_state_during_post.append(original_character_lock.locked())
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"ok": True, "forget_marker": "marker_1"},
        )

    original_lock = numeric_theater_router.character_config_mutation_lock

    class _SwitchBeforeLock:
        async def __aenter__(self):
            manager.current_name = "新猫娘"
            return await original_lock.__aenter__()

        async def __aexit__(self, exc_type, exc, tb):
            return await original_lock.__aexit__(exc_type, exc, tb)

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post)
    )
    monkeypatch.setattr(
        numeric_theater_router, "character_config_mutation_lock", _SwitchBeforeLock()
    )
    with client:
        # A was current when the request chose the held-lock path for B; by admission under
        # the lock B is current and casting is off, so this is the ordinary current path.
        forgotten = client.post(
            f"{_BASE}/memory/forget",
            json={"story_id": _STORY_ID, "character_id": _CAST_ID},
        )

    assert forgotten.status_code == 200, forgotten.text
    assert len(payloads) == 1, payloads
    assert "theater_character_id" not in payloads[0]
    # By admission B is the current character, so the global character lock is released
    # before the memory round trip instead of blocking other tabs for the whole request.
    assert lock_state_during_post == [False]


def test_skipping_finishes_by_identity_when_current_switches_during_retraction(
    tmp_path, monkeypatch
):
    manager, client = _cast_client(tmp_path, monkeypatch)
    retractions: list[str] = []
    first_cache = True

    async def post(url, **kwargs):
        nonlocal first_cache
        if url.endswith("/theater/retract"):
            retractions.append(unquote(url))
            manager.current_name = "新猫娘"
            return SimpleNamespace(status_code=200, is_success=True, content=b"{}", json=lambda: {"ok": True})
        if first_cache:
            first_cache = False
            return SimpleNamespace(status_code=503, is_success=False, content=b"{}", json=lambda: {"status": "error"})
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"status": "cached", "count": 1},
        )

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post)
    )
    body = {"story_id": _STORY_ID, "session_id": "cast_session", "revision": 1}
    with client:
        started = client.post(
            f"{_BASE}/session/start",
            json={
                "story_id": _STORY_ID,
                "session_id": "cast_session",
                "character_id": _CURRENT_ID,
            },
        )
        assert started.status_code == 200, started.text
        assert _submit_turn(client, "cast_turn_skip_after_switch").status_code == 200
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
        failed = client.post(f"{_BASE}/session/archive", json=body)
        assert failed.status_code == 502, failed.text
        skipped = client.post(f"{_BASE}/session/archive/skip", json=body)

    assert skipped.status_code == 200, skipped.text
    assert len(retractions) == 1, retractions
    assert retractions[0].endswith("/internal/memory/测试猫娘/theater/retract"), retractions
    assert _receipt_of(tmp_path, ended)["status"] == "skipped"


def test_retraction_binding_does_not_treat_an_unreadable_roster_as_a_removed_character(
    tmp_path,
):
    manager = _CastConfigManager(tmp_path)
    loading = manager.load_characters

    def with_broken_cast_card(*, require_authoritative=False):
        characters = loading(require_authoritative=require_authoritative)
        characters["猫娘"]["新猫娘"] = "损坏的卡片"
        return characters

    manager.load_characters = with_broken_cast_card
    with pytest.raises(ValueError, match="numeric_character_config_unavailable"):
        numeric_theater_router._resolved_retraction_binding(manager, {"character_id": _CAST_ID})


def test_forget_of_the_current_character_survives_switching_after_local_cleanup(
    tmp_path, monkeypatch
):
    """Switching to another character mid-forget must not interrupt a request already admitted by id."""

    manager, client = _cast_client(tmp_path, monkeypatch)
    posted: list[str] = []
    payloads: list[dict] = []

    async def post(url, **kwargs):
        posted.append(unquote(url))
        payloads.append(kwargs["json"])
        return SimpleNamespace(
            is_success=True, content=b"{}", json=lambda: {"ok": True, "forget_marker": "marker_1"}
        )

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post)
    )
    draining = numeric_theater_router._drain_queued_retractions

    async def switching_drain(config_manager, store, binding, **kwargs):
        drained = await draining(config_manager, store, binding, **kwargs)
        # Current switches from A to the other installed character with casting off after the
        # local history cleanup and before the by-name forget request.
        manager.current_name = "新猫娘"
        return drained

    monkeypatch.setattr(numeric_theater_router, "_drain_queued_retractions", switching_drain)
    with client:
        forgotten = client.post(
            f"{_BASE}/memory/forget", json={"story_id": _STORY_ID, "character_id": _CURRENT_ID}
        )

    assert forgotten.status_code == 200, forgotten.text
    assert len(posted) == 1, posted
    assert posted[0].endswith("/internal/memory/测试猫娘/theater/forget"), posted
    assert payloads[0].get("theater_character_id") == _CURRENT_ID, payloads


def test_skipping_cast_session_without_retractions_rechecks_the_switch_before_finish(
    tmp_path, monkeypatch
):
    manager, client = _cast_client(tmp_path, monkeypatch)
    posted: list[str] = []

    async def post(url, **kwargs):
        posted.append(url)
        return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"ok": True})

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post)
    )
    draining = numeric_theater_router._drain_queued_retractions

    async def switch_off_during_drain(config_manager, store, binding, **kwargs):
        drained = await draining(config_manager, store, binding, **kwargs)
        # The empty queue returns without calling guard; casting turns off right here, before
        # the final locked receipt update.
        numeric_v2_identity.numeric_v2_cast_options_path(manager).write_text(
            json.dumps({"cast_enabled": False, "cast_character_id": ""}), encoding="utf-8"
        )
        return drained

    monkeypatch.setattr(numeric_theater_router, "_drain_queued_retractions", switch_off_during_drain)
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
        skipped = client.post(f"{_BASE}/session/archive/skip", json=body)

    assert skipped.status_code == 409, skipped.text
    assert skipped.json()["reason"] == "numeric_end_receipt_character_mismatch"
    assert posted == []
    assert _receipt_of(tmp_path, ended)["status"] == "pending"


def test_skipping_current_session_without_retractions_rechecks_current_character_before_finish(
    tmp_path, monkeypatch
):
    """With no retraction sent, skipping is still an ordinary mutation that needs current admission."""

    manager, client = _cast_client(tmp_path, monkeypatch)
    posted: list[str] = []

    async def post(url, **kwargs):
        posted.append(url)
        return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"ok": True})

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post)
    )
    draining = numeric_theater_router._drain_queued_retractions

    async def switch_character_during_drain(config_manager, store, binding, **kwargs):
        drained = await draining(config_manager, store, binding, **kwargs)
        # No retraction was sent, so nothing settled memory; by the final lock the
        # receipt's character is no longer current (and casting stays off).
        assert "on_dispatch" not in kwargs
        manager.current_name = "新猫娘"
        return drained

    monkeypatch.setattr(numeric_theater_router, "_drain_queued_retractions", switch_character_during_drain)
    body = {"story_id": _STORY_ID, "session_id": "cast_session", "revision": 0}
    with client:
        started = client.post(
            f"{_BASE}/session/start",
            json={"story_id": _STORY_ID, "session_id": "cast_session", "character_id": _CURRENT_ID},
        )
        assert started.status_code == 200, started.text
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
        skipped = client.post(f"{_BASE}/session/archive/skip", json=body)

    assert skipped.status_code == 409, skipped.text
    assert skipped.json()["reason"] == "numeric_end_receipt_character_mismatch"
    assert posted == []
    assert _receipt_of(tmp_path, ended)["status"] == "pending"


def test_failed_queued_retraction_does_not_widen_the_skip_finish_admission(tmp_path, monkeypatch):
    manager, client = _cast_client(tmp_path, monkeypatch)
    posted: list[str] = []

    async def post(url, **kwargs):
        posted.append(unquote(url))
        if "/theater/retract" in url:
            # The best-effort queued retraction fails remotely; switching the current character
            # in the meantime must still be checked before the receipt can be marked skipped.
            manager.current_name = "新猫娘"
            return SimpleNamespace(
                status_code=503,
                is_success=False,
                content=b"{}",
                json=lambda: {"ok": False, "error": "memory unavailable"},
            )
        return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"ok": True})

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post)
    )
    body = {"story_id": _STORY_ID, "session_id": "cast_session", "revision": 0}
    with client:
        assert client.post(
            f"{_BASE}/session/start", json={"story_id": _STORY_ID, "session_id": "cast_session"}
        ).status_code == 200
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
        queued_receipt = {
            "receipt_id": ended["end_receipt_id"],
            "story_id": _STORY_ID,
            "session_id": "cast_session",
            "character_id": _CURRENT_ID,
            "catgirl_name": "测试猫娘",
            "pending_retractions": [
                {
                    "archive_request_id": "theater_archive_queued_failing",
                    "archive_attempt": 1,
                    "archive_through_revision": 1,
                },
            ],
        }
        assert store.queue_retractions(queued_receipt) == 1
        skipped = client.post(f"{_BASE}/session/archive/skip", json=body)

    assert skipped.status_code == 409, skipped.text
    assert skipped.json()["reason"] == "numeric_end_receipt_character_mismatch"
    assert any(url.endswith("/theater/retract") for url in posted), posted
    assert _receipt_of(tmp_path, ended)["status"] == "pending"
    assert len(store.pending_retract_intents(character_id=_CURRENT_ID)) == 1


def test_confirmed_queued_retraction_from_another_story_does_not_widen_skip_admission(
    tmp_path, monkeypatch
):
    manager, client = _cast_client(tmp_path, monkeypatch)
    posted: list[str] = []

    async def post(url, **kwargs):
        posted.append(unquote(url))
        if "/theater/retract" in url:
            # This queued retraction belongs to another story/session. Even though memory
            # confirms it, switching to another character must still be checked for this skip.
            manager.current_name = "新猫娘"
            return SimpleNamespace(
                status_code=200,
                is_success=True,
                content=b"{}",
                json=lambda: {"ok": True},
            )
        return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"ok": True})

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post)
    )
    body = {"story_id": _STORY_ID, "session_id": "cast_session", "revision": 0}
    with client:
        assert client.post(
            f"{_BASE}/session/start",
            json={"story_id": _STORY_ID, "session_id": "cast_session"},
        ).status_code == 200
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
        queued_receipt = {
            "receipt_id": "theater_end_" + "b" * 40,
            "story_id": "other_story",
            "session_id": "other_session",
            "character_id": _CURRENT_ID,
            "catgirl_name": "测试猫娘",
            "pending_retractions": [
                {
                    "archive_request_id": "theater_archive_other_story",
                    "archive_attempt": 1,
                    "archive_through_revision": 1,
                },
            ],
        }
        assert store.queue_retractions(queued_receipt) == 1
        skipped = client.post(f"{_BASE}/session/archive/skip", json=body)

    assert skipped.status_code == 409, skipped.text
    assert skipped.json()["reason"] == "numeric_end_receipt_character_mismatch"
    assert any(url.endswith("/theater/retract") for url in posted), posted
    assert _receipt_of(tmp_path, ended)["status"] == "pending"
    assert store.pending_retract_intents(character_id=_CURRENT_ID) == []


def test_receipt_repair_for_an_ended_session_rechecks_character_admission(tmp_path, monkeypatch):
    import asyncio

    manager, client = _cast_client(tmp_path, monkeypatch)
    created: list[object] = []

    async def create_ended_receipt(config_manager, session):
        created.append(session)
        return {"ok": True, "end_receipt_id": "receipt_after_admission"}

    monkeypatch.setattr(numeric_theater_router, "_create_ended_receipt", create_ended_receipt)
    session = SimpleNamespace(
        session_id="ended_session",
        status="ended",
        catgirl_binding={"character_id": _CAST_ID, "catgirl_name": "新猫娘"},
    )

    class _Guard:
        async def __aenter__(self):
            return None

        async def __aexit__(self, exc_type, exc, tb):
            return False

    runtime = SimpleNamespace(
        story_session_guard=lambda: _Guard(),
        restore_session=lambda session_id: asyncio.sleep(0, result=SimpleNamespace(session=session)),
    )
    with client:
        _enable_casting(client, True, _CAST_ID)
        _enable_casting(client, False)
        options_path = numeric_v2_identity.numeric_v2_cast_options_path(manager)

        async def exercise():
            # A terminal turn released the character lock, then the player closed casting.
            # Repairing the ended receipt must refuse before create_or_get can publish a staged cold archive.
            with pytest.raises(ValueError, match="catgirl_changed_requires_new_session"):
                await numeric_theater_router._create_receipt_for_existing_ended_session(
                    manager, runtime, session
                )
            assert created == []
            options_path.write_text(
                json.dumps({"cast_enabled": True, "cast_character_id": _CAST_ID}), encoding="utf-8"
            )
            repaired = await numeric_theater_router._create_receipt_for_existing_ended_session(
                manager, runtime, session
            )
            assert repaired and repaired["end_receipt_id"] == "receipt_after_admission"
            assert created == [session]

        asyncio.run(exercise())


def test_archive_public_pending_is_conservative_when_pointer_read_fails(tmp_path, monkeypatch):
    import asyncio

    manager, client = _cast_client(tmp_path, monkeypatch)
    with client:
        _enable_casting(client, True, _CAST_ID)
        store = numeric_theater_router._archive_store(manager)
        receipt = {
            "receipt_id": "theater_end_" + "a" * 40,
            "session_id": "session_pointer",
            "story_id": _STORY_ID,
            "status": "written",
        }
        staged = store._staged_archive_path(receipt["receipt_id"])
        staged.parent.mkdir(parents=True, exist_ok=True)
        staged.write_text("{}", encoding="utf-8")
        pointer = store._session_path(receipt["session_id"])
        pointer.parent.mkdir(parents=True, exist_ok=True)
        pointer.write_text("{broken", encoding="utf-8")
        # An already durable summary must not turn the successful response into 400 just
        # because the pointer can no longer prove the cold archive was published.
        assert asyncio.run(
            numeric_theater_router._archive_public_pending(manager, receipt)
        ) is True
        # A readable pointer that explicitly names a successor receipt is genuinely superseded.
        pointer.write_text(json.dumps({"receipt_id": "receipt_successor"}), encoding="utf-8")
        assert asyncio.run(
            numeric_theater_router._archive_public_pending(manager, receipt)
        ) is False


def test_written_archive_retry_requires_the_cast_character_to_remain_admitted(tmp_path, monkeypatch):
    manager, client = _cast_client(tmp_path, monkeypatch)

    async def post(url, **kwargs):
        return SimpleNamespace(
            status_code=200,
            is_success=True,
            content=b"{}",
            json=lambda: {"status": "cached", "count": 1},
        )

    original_commit = numeric_theater_router.NumericV2ArchiveStore.acommit_staged_public_archive
    commit_calls = 0

    async def fail_first_commit(self, receipt):
        nonlocal commit_calls
        commit_calls += 1
        if commit_calls == 1:
            raise OSError("cold archive publish failed")
        return await original_commit(self, receipt)

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post)
    )
    monkeypatch.setattr(
        numeric_theater_router.NumericV2ArchiveStore,
        "acommit_staged_public_archive",
        fail_first_commit,
    )
    body = {"story_id": _STORY_ID, "session_id": "cast_session", "revision": 1}
    with client:
        _enable_casting(client, True)
        assert _start_cast_session(client).status_code == 200
        assert _submit_turn(client, "cast_turn_retry_commit_revoked").status_code == 200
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
        first = client.post(f"{_BASE}/session/archive", json=body)
        assert first.status_code == 502, first.text
        assert first.json()["archive_public_pending"] is True
        store = numeric_theater_router._archive_store(manager)
        assert store.has_staged_public_archive(ended["end_receipt_id"])
        # Closing the casting switch stops the cast character from being published, but keeps
        # the written summary, the pending flag and the staged copy retryable.
        _enable_casting(client, False)
        retried = client.post(f"{_BASE}/session/archive", json=body)

    assert retried.status_code == 409, retried.text
    assert retried.json()["reason"] == "catgirl_changed_requires_new_session"
    assert retried.json()["archive_status"] == "written"
    assert retried.json()["archive_public_pending"] is True
    assert commit_calls == 1
    assert _receipt_of(tmp_path, ended)["status"] == "written"
    assert store.has_staged_public_archive(ended["end_receipt_id"])
    assert not store._public_archive_path("cast_session").is_file()


def test_forget_maps_a_memory_identity_conflict_to_a_refreshable_conflict(tmp_path, monkeypatch):
    _manager, client = _cast_client(tmp_path, monkeypatch)
    posted: list[dict] = []
    responses = iter([
        SimpleNamespace(
            status_code=409,
            is_success=False,
            content=b"{}",
            json=lambda: {"error_code": "theater_character_identity_mismatch"},
        ),
        SimpleNamespace(
            status_code=500,
            is_success=False,
            content=b"{}",
            json=lambda: {"error": "service down"},
        ),
    ])

    async def post(url, **kwargs):
        payload = kwargs.get("json")
        posted.append(payload)
        # A cast forget is addressed by the character's name and must carry its ID so a
        # receiver can distinguish identity conflict from a service failure.
        assert payload.get("theater_character_id") == _CAST_ID
        assert unquote(url).endswith("/internal/memory/新猫娘/theater/forget")
        return next(responses)

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post)
    )
    with client:
        _enable_casting(client, True, _CAST_ID)
        conflict = client.post(
            f"{_BASE}/memory/forget",
            json={"story_id": _STORY_ID, "character_id": _CAST_ID},
        )
        failed = client.post(
            f"{_BASE}/memory/forget",
            json={"story_id": _STORY_ID, "character_id": _CAST_ID},
        )

    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["reason"] == "catgirl_changed_requires_refresh"
    # A genuine memory-service failure is still reported as a service failure.
    assert failed.status_code == 502, failed.text
    assert failed.json()["reason"] == "numeric_theater_memory_forget_failed"
    assert len(posted) == 2
