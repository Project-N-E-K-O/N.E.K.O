"""Verify casting a Numeric v2 Session to another installed character (#4548)."""  # noqa: DOCSTRING_CJK

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote

from fastapi.responses import JSONResponse
import pytest

from services.theater import numeric_v2_identity
from services.theater.llm_context import _load_character_profile
from services.theater.numeric_v2_actor import NumericV2Actor
from tests.unit.test_theater_numeric_v2_router import _client, _ConfigManager, _performance, numeric_theater_router
from utils.cloudsave_runtime import MaintenanceModeError, maintenance_error_payload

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


def _set_file_casting(manager: _CastConfigManager, enabled: bool) -> None:
    """Flip the switch the way the options route writes it, without going through a request."""

    path = numeric_v2_identity.numeric_v2_cast_options_path(manager)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"cast_enabled": enabled, "cast_character_id": _CAST_ID if enabled else ""}),
        encoding="utf-8",
    )


def _cast_client(tmp_path, monkeypatch):
    manager = _CastConfigManager(tmp_path)
    return manager, _client(tmp_path, monkeypatch, config_manager=manager)


def _cast_client_with_maintenance_handler(tmp_path, monkeypatch):
    manager = _CastConfigManager(tmp_path)
    client = _client(tmp_path, monkeypatch, config_manager=manager)

    async def handle_maintenance(_request, exc):
        return JSONResponse(status_code=409, content=maintenance_error_payload(exc))

    client.app.add_exception_handler(MaintenanceModeError, handle_maintenance)
    return manager, client


def _maintenance_blocked(*args, **kwargs):
    raise MaintenanceModeError(
        "applying_snapshot",
        operation="save",
        target="theater/numeric_v2/cast_options",
    )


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


def test_cast_options_report_the_switch_off_without_reading_candidates(tmp_path, monkeypatch):
    _, client = _cast_client(tmp_path, monkeypatch)
    with client:
        listed = client.get(f"{_BASE}/cast/options")
    assert listed.status_code == 200, listed.text
    assert listed.json() == {
        "ok": True,
        "enabled": False,
        "character_id": "",
        "characters": [],
    }


def test_cast_switch_state_never_reads_the_roster_and_off_options_skip_a_broken_roster(tmp_path, monkeypatch):
    manager = _FileBackedCastConfigManager(tmp_path)
    client = _client(tmp_path, monkeypatch, config_manager=manager)
    with client:
        # Switched off: the page only needs the switch config, even when the roster cannot be read.
        state = client.get(f"{_BASE}/cast/state")
        assert state.status_code == 200, state.text
        assert state.json() == {"ok": True, "enabled": False, "character_id": ""}
        listed = client.get(f"{_BASE}/cast/options")
        assert listed.status_code == 200, listed.text
        assert listed.json() == {
            "ok": True,
            "enabled": False,
            "character_id": "",
            "characters": [],
        }
        assert manager.authoritative_calls == 0

        # Switched on: the switch state still names the remembered id without validating the roster.
        _enable_file_casting(manager)
        state = client.get(f"{_BASE}/cast/state")
        assert state.status_code == 200, state.text
        assert state.json() == {"ok": True, "enabled": True, "character_id": _CAST_ID}
        assert manager.authoritative_calls == 0

        # Only the candidate roster read touches the roster and surfaces its failure.
        listed = client.get(f"{_BASE}/cast/options")
        assert listed.status_code == 500, listed.text
        assert listed.json() == {"ok": False, "reason": "numeric_cast_options_unavailable"}
        assert manager.authoritative_calls == 1


def test_cast_state_reports_unreadable_switch_instead_of_confirmed_off(tmp_path, monkeypatch):
    manager = _FileBackedCastConfigManager(tmp_path)
    client = _client(tmp_path, monkeypatch, config_manager=manager)
    path = numeric_v2_identity.numeric_v2_cast_options_path(manager)
    with client:
        _enable_file_casting(manager)
        path.write_text("{not json", encoding="utf-8")
        state = client.get(f"{_BASE}/cast/state")
        assert state.status_code == 500, state.text
        assert state.json() == {"ok": False, "reason": "numeric_cast_state_unavailable"}
        assert manager.authoritative_calls == 0
        # Server-side admission keeps treating an unreadable switch as off.
        assert numeric_v2_identity.numeric_v2_cast_enabled(manager) is False
        assert numeric_v2_identity.numeric_v2_cast_state(manager) == {
            "enabled": False,
            "character_id": "",
        }

        # A parsed but malformed file is not an explicit off switch either.
        for malformed in ("[]", json.dumps({"cast_character_id": _CAST_ID})):
            path.write_text(malformed, encoding="utf-8")
            state = client.get(f"{_BASE}/cast/state")
            assert state.status_code == 500, state.text
            assert state.json() == {"ok": False, "reason": "numeric_cast_state_unavailable"}

        # Explicitly closed and never configured still report a confirmed off switch.
        path.write_text(
            json.dumps({"cast_enabled": False, "cast_character_id": ""}),
            encoding="utf-8",
        )
        state = client.get(f"{_BASE}/cast/state")
        assert state.status_code == 200, state.text
        assert state.json() == {"ok": True, "enabled": False, "character_id": ""}
        path.unlink()
        state = client.get(f"{_BASE}/cast/state")
        assert state.status_code == 200, state.text
        assert state.json() == {"ok": True, "enabled": False, "character_id": ""}
        assert manager.authoritative_calls == 0


def test_story_list_confirms_current_character_path_when_cast_switch_is_unreadable(tmp_path, monkeypatch):
    manager, client = _cast_client(tmp_path, monkeypatch)
    path = numeric_v2_identity.numeric_v2_cast_options_path(manager)
    with client:
        _enable_file_casting(manager)
        path.write_text("{not json", encoding="utf-8")
        state = client.get(f"{_BASE}/cast/state")
        assert state.status_code == 500, state.text
        assert state.json() == {"ok": False, "reason": "numeric_cast_state_unavailable"}

        listed = client.get(f"{_BASE}/stories")
        assert listed.status_code == 200, listed.text
        assert listed.json()["character_id"] == _CURRENT_ID
        assert listed.json()["current_character"] is True

        # A non-current cast request is still rejected; an unreadable switch never opens that path.
        cast_list = client.get(f"{_BASE}/stories", params={"character_id": _CAST_ID})
        assert cast_list.status_code == 409, cast_list.text
        assert cast_list.json()["reason"] == "catgirl_changed_requires_new_session"

        started = client.post(
            f"{_BASE}/session/start",
            json={"story_id": _STORY_ID, "session_id": "current_under_unreadable_switch", "character_id": _CURRENT_ID},
        )
        assert started.status_code == 200, started.text
        assert started.json()["participants"]["catgirl_name"] == "测试猫娘"


def test_cast_options_reports_unreadable_switch_instead_of_confirmed_off(tmp_path, monkeypatch):
    manager = _FileBackedCastConfigManager(tmp_path)
    client = _client(tmp_path, monkeypatch, config_manager=manager)
    path = numeric_v2_identity.numeric_v2_cast_options_path(manager)
    with client:
        _enable_file_casting(manager)
        path.write_text("{not json", encoding="utf-8")
        listed = client.get(f"{_BASE}/cast/options")
        assert listed.status_code == 500, listed.text
        assert listed.json() == {"ok": False, "reason": "numeric_cast_options_unavailable"}
        assert manager.authoritative_calls == 0
        # The tolerant helper keeps treating malformed switch files as off for server-side admission.
        assert numeric_v2_identity.numeric_v2_cast_view(manager) == {
            "enabled": False,
            "character_id": "",
            "characters": [],
        }

        for malformed in ("[]", json.dumps({"cast_character_id": _CAST_ID})):
            path.write_text(malformed, encoding="utf-8")
            listed = client.get(f"{_BASE}/cast/options")
            assert listed.status_code == 500, listed.text
            assert listed.json() == {"ok": False, "reason": "numeric_cast_options_unavailable"}

        # Explicitly closed and never configured still report a confirmed off switch without a roster read.
        path.write_text(
            json.dumps({"cast_enabled": False, "cast_character_id": ""}),
            encoding="utf-8",
        )
        listed = client.get(f"{_BASE}/cast/options")
        assert listed.status_code == 200, listed.text
        assert listed.json() == {
            "ok": True,
            "enabled": False,
            "character_id": "",
            "characters": [],
        }
        path.unlink()
        listed = client.get(f"{_BASE}/cast/options")
        assert listed.status_code == 200, listed.text
        assert listed.json() == {
            "ok": True,
            "enabled": False,
            "character_id": "",
            "characters": [],
        }
        assert manager.authoritative_calls == 0


def test_cast_options_get_preserves_maintenance_mode_for_the_common_handler(tmp_path, monkeypatch):
    manager, client = _cast_client_with_maintenance_handler(tmp_path, monkeypatch)
    _enable_file_casting(manager)
    monkeypatch.setattr(manager, "load_characters", _maintenance_blocked)
    with client:
        listed = client.get(f"{_BASE}/cast/options")
    assert listed.status_code == 409, listed.text
    assert listed.json()["code"] == "CLOUDSAVE_WRITE_FENCE_ACTIVE"


def test_cast_options_post_preserves_maintenance_mode_for_the_common_handler(tmp_path, monkeypatch):
    manager, client = _cast_client_with_maintenance_handler(tmp_path, monkeypatch)
    monkeypatch.setattr(manager, "load_characters", _maintenance_blocked)
    with client:
        saved = client.post(f"{_BASE}/cast/options", json={"enabled": True, "character_id": _CAST_ID})
    assert saved.status_code == 409, saved.text
    assert saved.json()["code"] == "CLOUDSAVE_WRITE_FENCE_ACTIVE"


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
        # The page reconciles an ended receipt against the Session's own cast, so the payload must name it
        # even when another window has since switched the remembered cast.
        assert active.json()["session"]["character_id"] == _CAST_ID
        restored = client.get(f"{_BASE}/session/cast_session", params={"story_id": _STORY_ID})
        assert restored.status_code == 200, restored.text
        submitted = _submit_turn(client, "cast_turn_1")
        assert submitted.status_code == 200, submitted.text

        # Story and archive lists resolve the requested character while the default stays current.
        cast_list = client.get(f"{_BASE}/stories", params={"character_id": _CAST_ID})
        assert cast_list.status_code == 200, cast_list.text
        assert cast_list.json()["character_id"] == _CAST_ID
        assert cast_list.json()["current_character"] is False
        current_list = client.get(f"{_BASE}/stories")
        assert current_list.json()["character_id"] == _CURRENT_ID
        assert current_list.json()["current_character"] is True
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


def test_an_opening_that_loses_the_switch_while_generating_never_lands(tmp_path, monkeypatch):
    manager, client = _cast_client(tmp_path, monkeypatch)
    generate_opening = numeric_theater_router.generate_validated_opening

    async def opening_after_the_switch_goes_off(**kwargs):
        # Another window switches to the cast character and turns casting off while the opening
        # generates. Resolving the selected id now accepts it as the *current* character, and that
        # path never consults the switch, so the commit would otherwise store a cast Session.
        manager.current_name = "新猫娘"
        _set_file_casting(manager, False)
        return await generate_opening(**kwargs)

    monkeypatch.setattr(
        numeric_theater_router,
        "generate_validated_opening",
        opening_after_the_switch_goes_off,
    )
    with client:
        _enable_casting(client, True)
        blocked = _start_cast_session(client, "cast_session_lost_switch")
        assert blocked.status_code == 409
        assert blocked.json()["reason"] == "catgirl_changed_requires_new_session"
    stored = tmp_path / "theater" / "numeric_v2" / "sessions" / "cast_session_lost_switch.json"
    assert not stored.exists()


def test_uninstalled_character_is_refused_even_with_casting_on(tmp_path, monkeypatch):
    _, client = _cast_client(tmp_path, monkeypatch)
    with client:
        _enable_casting(client, True)
        blocked = _start_cast_session(client, "ghost", "character_" + "9" * 32)
        assert blocked.status_code == 409
        assert blocked.json()["reason"] == "catgirl_changed_requires_new_session"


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


def test_cast_archive_defers_cold_archive_publication_when_switch_turns_off_during_memory_write(tmp_path, monkeypatch):
    """A confirmed hot-memory write settles as written, but cold publication re-checks admission."""

    manager, client = _cast_client(tmp_path, monkeypatch)
    store = numeric_theater_router.NumericV2ArchiveStore(tmp_path / "theater")
    posted: list[str] = []

    async def post(url, **kwargs):
        posted.append(unquote(url))
        if "/cache/" in url:
            # Switching casting off while /cache is in flight stops further requests, not this write.
            options_path = numeric_v2_identity.numeric_v2_cast_options_path(manager)
            settings = json.loads(options_path.read_text(encoding="utf-8"))
            settings["cast_enabled"] = False
            options_path.write_text(json.dumps(settings), encoding="utf-8")
        return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"status": "cached", "count": 1})

    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post))
    with client:
        _enable_casting(client, True)
        assert _start_cast_session(client).status_code == 200
        ended = client.post(
            f"{_BASE}/session/end",
            json={"story_id": _STORY_ID, "session_id": "cast_session", "base_revision": 0, "base_lifecycle_revision": 0},
        ).json()
        payload = {
            "story_id": _STORY_ID,
            "session_id": "cast_session",
            "revision": 0,
            "end_receipt_id": ended["end_receipt_id"],
            "archive_request_id": ended["archive_request_id"],
        }
        blocked = client.post(f"{_BASE}/session/archive", json=payload)

        assert blocked.status_code == 409, blocked.text
        body = blocked.json()
        assert body["reason"] == "catgirl_changed_requires_new_session"
        assert body["archive_status"] == "written"
        assert body["archive_public_pending"] is True
        assert posted and "/cache/新猫娘" in posted[0]
        assert store.load(payload["end_receipt_id"])["status"] == "written"
        assert store.has_staged_public_archive(payload["end_receipt_id"])
        assert not store.has_valid_public_archive(session_id="cast_session", story_id=_STORY_ID)

        # The written receipt keeps the same cold-publication admission as a retry: re-enable and publish.
        _enable_casting(client, True)
        retried = client.post(f"{_BASE}/session/archive", json=payload)
        assert retried.status_code == 200, retried.text
        retried_body = retried.json()
        assert retried_body["status"] == "already_written"
        assert retried_body["archive_status"] == "written"
        assert retried_body["archive_public_pending"] is False
        assert len(posted) == 1, "cold-archive retry must publish the staged copy without rewriting memory"
        assert store.has_valid_public_archive(session_id="cast_session", story_id=_STORY_ID)


def test_a_cast_session_does_not_speak_through_the_cast_characters_player(tmp_path, monkeypatch):
    """A cast Session stays read-only even if another window makes its character current."""

    manager = _CastConfigManager(tmp_path)
    client = _client(tmp_path, monkeypatch, config_manager=manager, opening_text="（她抬起眼睛）你回来了。（她让开门口）先进来吧。")
    bridge_calls: list[str] = []

    async def capture_speech(*args, **kwargs):
        bridge_calls.append(str(kwargs.get("character_name") or ""))
        return {"audio_queued": True, "speech_id": "speech-cast"}

    monkeypatch.setattr(numeric_theater_router, "speak_committed_line", capture_speech)
    with client:
        _enable_casting(client, True)
        assert _start_cast_session(client).status_code == 200
        stored = json.loads(
            (tmp_path / "theater" / "numeric_v2" / "sessions" / "cast_session.json").read_text(encoding="utf-8")
        )
        assert stored["session"]["cast_admitted"] is True
        # Another window switches the current character to the cast character. A name comparison
        # alone would now match both sides, so the saved admission mode must skip before the bridge.
        manager.current_name = "新猫娘"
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
        assert spoken.json()["skipped"] == "character_changed"
        assert "audio_queued" not in spoken.json()
        assert bridge_calls == []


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
    writes: list[tuple[str, dict]] = []

    async def post(url, **kwargs):
        writes.append((unquote(url), kwargs.get("json") or {}))
        if url.endswith("/theater/retract"):
            return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"ok": True})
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
    urls = [url for url, _payload in writes]
    assert urls and urls[0].endswith("/theater/retract"), urls
    assert len(writes) == 2 and urls[1].endswith("/cache/测试猫娘"), urls
    assert all("theater_character_id" not in payload for _url, payload in writes), writes
    assert _receipt_of(tmp_path, ended)["status"] == "written"


def test_rename_after_current_character_admission_carries_id_credential(tmp_path, monkeypatch):
    """Current-character path renamed between admission and archive: both calls carry the id."""

    manager = _RenamableCurrentManager(tmp_path)
    client = _client(tmp_path, monkeypatch, config_manager=manager)
    writes: list[tuple[str, dict]] = []

    async def post(url, **kwargs):
        writes.append((unquote(url), kwargs.get("json") or {}))
        if url.endswith("/theater/retract"):
            return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"ok": True})
        return SimpleNamespace(
            is_success=True, content=b"{}", json=lambda: {"status": "cached", "count": 1}
        )

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post)
    )
    original_pending = numeric_theater_router.NumericV2ArchiveStore.pending_retract_intents

    def pending_then_rename(store, **kwargs):
        manager.current_name = "改名猫娘"
        return original_pending(store, **kwargs)

    with client:
        ended = _end_current_session(client, "renamed_current_turn")
        _carry_a_pending_retraction(tmp_path, ended)
        monkeypatch.setattr(
            numeric_theater_router.NumericV2ArchiveStore,
            "pending_retract_intents",
            pending_then_rename,
        )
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
    retracts = [(url, payload) for url, payload in writes if url.endswith("/theater/retract")]
    caches = [(url, payload) for url, payload in writes if "/cache/" in url]
    assert retracts and retracts[0][0].endswith("/internal/memory/改名猫娘/theater/retract"), retracts
    assert retracts[0][1].get("theater_character_id") == _CURRENT_ID, retracts
    assert caches and caches[0][0].endswith("/cache/改名猫娘"), caches
    assert caches[0][1].get("theater_character_id") == _CURRENT_ID, caches
    assert _receipt_of(tmp_path, ended)["status"] == "written"


def test_rename_after_current_character_admission_carries_id_credential_for_skip(tmp_path, monkeypatch):
    """Skip archive after a rename behind admission: the retraction also carries the id."""

    manager = _RenamableCurrentManager(tmp_path)
    client = _client(tmp_path, monkeypatch, config_manager=manager)
    posted: list[tuple[str, dict]] = []

    async def post(url, **kwargs):
        posted.append((unquote(url), kwargs.get("json") or {}))
        return SimpleNamespace(is_success=True, content=b"{}", json=lambda: {"ok": True})

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post)
    )
    original_pending = numeric_theater_router.NumericV2ArchiveStore.pending_retract_intents

    def pending_then_rename(store, **kwargs):
        manager.current_name = "改名猫娘"
        return original_pending(store, **kwargs)

    with client:
        ended = _end_current_session(client, "renamed_skip_turn")
        _carry_a_pending_retraction(tmp_path, ended)
        monkeypatch.setattr(
            numeric_theater_router.NumericV2ArchiveStore,
            "pending_retract_intents",
            pending_then_rename,
        )
        skipped = client.post(
            f"{_BASE}/session/archive/skip",
            json={
                "story_id": _STORY_ID,
                "session_id": "current_session",
                "revision": 1,
                "end_receipt_id": ended["end_receipt_id"],
            },
        )

    assert skipped.status_code == 200, skipped.text
    retracts = [(url, payload) for url, payload in posted if url.endswith("/theater/retract")]
    assert retracts and retracts[0][0].endswith("/internal/memory/改名猫娘/theater/retract"), posted
    assert retracts[0][1].get("theater_character_id") == _CURRENT_ID, retracts


def test_rename_after_current_character_admission_carries_id_credential_for_forget(tmp_path, monkeypatch):
    """Forget after a rename behind admission: the final forget request carries the id."""

    manager = _RenamableCurrentManager(tmp_path)
    client = _client(tmp_path, monkeypatch, config_manager=manager)
    posted: list[tuple[str, dict]] = []

    async def post(url, **kwargs):
        posted.append((unquote(url), kwargs.get("json") or {}))
        return SimpleNamespace(
            is_success=True,
            content=b"{}",
            json=lambda: {"ok": True, "forget_marker": "renamed_forget_marker"},
        )

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client", lambda: SimpleNamespace(post=post)
    )
    original_pending = numeric_theater_router.NumericV2ArchiveStore.pending_retract_intents

    def pending_then_rename(store, **kwargs):
        manager.current_name = "改名猫娘"
        return original_pending(store, **kwargs)

    with client:
        monkeypatch.setattr(
            numeric_theater_router.NumericV2ArchiveStore,
            "pending_retract_intents",
            pending_then_rename,
        )
        forgotten = client.post(
            f"{_BASE}/memory/forget",
            json={"story_id": _STORY_ID, "character_id": _CURRENT_ID},
        )

    assert forgotten.status_code == 200, forgotten.text
    forgets = [(url, payload) for url, payload in posted if url.endswith("/theater/forget")]
    assert forgets and forgets[0][0].endswith("/internal/memory/改名猫娘/theater/forget"), posted
    assert forgets[0][1].get("theater_character_id") == _CURRENT_ID, forgets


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


def test_forget_maps_a_memory_identity_conflict_to_a_refreshable_conflict(tmp_path, monkeypatch):
    _manager, client = _cast_client(tmp_path, monkeypatch)
    posted: list[tuple[str, dict]] = []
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
        posted.append((unquote(url), kwargs.get("json")))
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
    for url, payload in posted:
        assert url.endswith("/internal/memory/新猫娘/theater/forget")
        assert payload.get("theater_character_id") == _CAST_ID


def test_cast_binding_rejects_name_reassigned_between_index_and_card_read(tmp_path):
    class RenameRaceManager(_ConfigManager):
        def __init__(self, root: Path):
            super().__init__(root)
            self.calls = 0
            self.other_id = "character_" + "3" * 32

        def load_characters(self, *, require_authoritative=False) -> dict:
            self.calls += 1
            if self.calls == 1:
                cards = {
                    "测试猫娘": _cast_card("测试猫娘", _CURRENT_ID, "安静而认真。"),
                    "旧名": _cast_card("旧名", _CAST_ID, "活泼而坦率。"),
                }
            else:
                cards = {
                    "测试猫娘": _cast_card("测试猫娘", _CURRENT_ID, "安静而认真。"),
                    # The first snapshot's target renamed; its old name now belongs to another id.
                    "旧名": _cast_card("旧名", self.other_id, "继任者人设。"),
                    "新名": _cast_card("新名", _CAST_ID, "活泼而坦率。"),
                }
            return {"当前猫娘": "测试猫娘", "猫娘": cards, "主人": {"昵称": "哥哥"}}

    manager = RenameRaceManager(tmp_path)
    with pytest.raises(ValueError, match="theater_cast_character_unavailable"):
        numeric_v2_identity.numeric_v2_cast_binding(manager, _CAST_ID)
    assert manager.calls == 2


def test_persona_supplement_skips_non_list_facts_without_dropping_valid_sections(tmp_path):
    manager = _CastConfigManager(tmp_path)
    persona_dir = tmp_path / "memory" / "测试猫娘"
    persona_dir.mkdir(parents=True)
    (persona_dir / "persona.json").write_text(
        json.dumps(
            {
                "neko": {"facts": 1},
                "relationship": {"facts": [{"text": "[爱好] 喜欢收集旧车票。"}]},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    profile = _load_character_profile(manager, "测试猫娘")
    assert "安静而认真" in profile
    assert "喜欢收集旧车票" in profile


def test_turn_profile_read_holds_character_lock_without_spanning_model_call(tmp_path, monkeypatch):
    from services.theater import numeric_v2_workflow

    manager, client = _cast_client(tmp_path, monkeypatch)

    class TrackingLock:
        def __init__(self):
            self.depth = 0

        @property
        def held(self) -> bool:
            return self.depth > 0

        async def __aenter__(self):
            self.depth += 1
            return self

        async def __aexit__(self, *_args):
            self.depth -= 1
            return False

    lock = TrackingLock()
    profile_held: list[bool] = []
    opening_held: list[bool] = []
    model_held: list[bool] = []
    original_profile = NumericV2Actor._character_profile

    def recording_profile(self):
        profile_held.append(lock.held)
        return original_profile(self)

    async def recording_opening(self, *_args, **_kwargs):
        opening_held.append(lock.held)
        return _performance("开场。", opening=True)

    async def recording_turn(self, *_args, **_kwargs):
        model_held.append(lock.held)
        return _performance("我在听。")

    monkeypatch.setattr(numeric_v2_workflow, "character_config_mutation_lock", lock)
    monkeypatch.setattr(NumericV2Actor, "_character_profile", recording_profile)
    monkeypatch.setattr(NumericV2Actor, "generate_opening", recording_opening)
    monkeypatch.setattr(NumericV2Actor, "generate_turn", recording_turn)
    with client:
        _enable_casting(client, True)
        assert _start_cast_session(client).status_code == 200
        assert profile_held and all(profile_held), f"开场前的人设读取必须持锁：{profile_held}"
        assert opening_held == [False], f"开场模型调用期间不得持生命周期锁：{opening_held}"
        profile_held.clear()
        model_held.clear()
        assert _submit_turn(client, "lock_profile_turn").status_code == 200

    assert profile_held, "回合应在生命周期锁内读取角色卡与补充人设"
    assert all(profile_held), f"所有生成前人设读取都必须持锁：{profile_held}"
    assert model_held == [False], f"模型生成调用期间不得持生命周期锁：{model_held}"
