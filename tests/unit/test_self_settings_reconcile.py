# -*- coding: utf-8 -*-
"""Two-phase self-settings ledger and startup reconciliation.

A change is recorded as ``in_progress`` before the setting is written and promoted to
``applied`` afterwards. These tests simulate a process dying at each point (a
``BaseException`` that no ``except Exception`` handler swallows) and check what the next
start does with the row it left behind.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
from types import SimpleNamespace
from typing import Any

import pytest

from main_logic.self_settings import (
    SETTING_SPECS,
    SelfSettingsLedger,
    configure_host,
    ledger as ledger_mod,
    reconcile,
    service,
)
from main_logic.self_settings.ledger import get_process_owner_id
from main_logic.self_settings.reconcile import reconcile_self_settings_ledger
from utils.config_manager import get_reserved, set_reserved
from utils.recent_file import write_recent_payload

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
DEAD_OWNER = "dead-proc"
NEXT_OWNER = "next-proc"
CATGIRLS = "\u732b\u5a18"
CURRENT_CATGIRL = "\u5f53\u524d\u732b\u5a18"
USER_KEY = "\u4e3b\u4eba"
PROFILE_NAME = "\u6863\u6848\u540d"


class _SimulatedCrash(BaseException):
    """Stands in for the process dying: nothing that catches ``Exception`` sees it."""


async def _crash_async(*_a: Any, **_kw: Any) -> Any:
    raise _SimulatedCrash()


def _crash_sync(*_a: Any, **_kw: Any) -> Any:
    raise _SimulatedCrash()


class _FakeWebSocket:
    async def send_json(self, payload: dict[str, Any]) -> None:
        del payload


class _FakeManager:
    def __init__(self, name: str = "Lanlan") -> None:
        self.lanlan_name = name
        self.user_language = "zh-CN"
        self.websocket = _FakeWebSocket()
        self.is_active = False
        self.is_starting = False
        self.session: Any = None
        self._reload_pending = False

    def submit_proactive_callback(self, payload: dict[str, Any]) -> None:
        del payload

    async def end_session(self, **kwargs: Any) -> None:
        del kwargs

    def set_user_language(self, lang: str) -> None:
        self.user_language = lang


class _FakeConfigManager:
    def __init__(self, root: Path) -> None:
        self.app_docs_dir = root
        self.memory_dir = root / "memory"
        self.memory_dir.mkdir(parents=True, exist_ok=True)
        self.characters: dict[str, Any] = {
            USER_KEY: {PROFILE_NAME: "XiaoMing"},
            CURRENT_CATGIRL: "Lanlan",
            CATGIRLS: {
                "Lanlan": {
                    PROFILE_NAME: "Lanlan",
                    "_reserved": {"voice_id": "voice-default"},
                }
            },
        }
        self.valid_voices = {"voice-default", "voice-warm"}

    async def aload_characters(self) -> dict[str, Any]:
        return copy.deepcopy(self.characters)

    async def asave_characters(self, data: dict[str, Any]) -> None:
        self.characters = copy.deepcopy(data)

    def validate_voice_id(self, voice_id: str) -> bool:
        return voice_id in self.valid_voices

    def voice_id_to_storage_value(self, voice_id: str) -> str:
        return voice_id


class _FakePrefs:
    def __init__(self) -> None:
        self.revision = 1
        self.settings: dict[str, Any] = {
            "proactiveChatEnabled": True,
            "proactiveVisionEnabled": True,
            "proactiveVisionChatEnabled": True,
            "proactiveChatInterval": 15,
            "proactiveVisionInterval": 10,
            "subtitleEnabled": False,
            "focusModeEnabled": False,
            "noiseReductionEnabled": True,
            "independentAsrEnabled": False,
            "independentAsrProviderPreference": "auto",
            "autoMemoryRecallEnabled": True,
        }
        self.ui_language: str | None = None
        self.screenshot_local_save = False

    def snapshot(self) -> SimpleNamespace:
        return SimpleNamespace(revision=self.revision, settings=dict(self.settings))

    def save_versioned(
        self,
        fields: dict[str, Any],
        *,
        expected_revision: int | None = None,
        audit_origin: str = "user",
    ) -> SimpleNamespace:
        del audit_origin
        if expected_revision is not None and expected_revision != self.revision:
            return SimpleNamespace(
                success=False, conflict=True, previous=self.snapshot(), snapshot=self.snapshot()
            )
        prev = self.snapshot()
        self.settings.update(fields)
        self.revision += 1
        return SimpleNamespace(success=True, conflict=False, previous=prev, snapshot=self.snapshot())


def _locale_file(cm: _FakeConfigManager) -> Path:
    return cm.memory_dir / "Lanlan" / "prompt_locale.json"


def _read_locale(cm: _FakeConfigManager) -> str | None:
    try:
        payload = json.loads(_locale_file(cm).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    return payload.get("language")


@pytest.fixture(autouse=True)
def _fresh_reconcile_scheduler():
    """Start every test without a background reconciliation left by an earlier test.

    The scheduler keeps its task in module globals and returns a still-pending task
    instead of starting a new one, so a task created on another test's event loop
    would otherwise be handed to this test.
    """
    reconcile._reconcile_task = None
    reconcile._reconcile_stop = None
    yield
    reconcile._reconcile_task = None
    reconcile._reconcile_stop = None


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    service.reset_host_for_tests()
    # recent.json lock files live under the temp dir: keep them inside this test's own tree.
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path / "tmp"))
    cm = _FakeConfigManager(tmp_path)
    prefs = _FakePrefs()
    mgr = _FakeManager()
    sm = {"Lanlan": mgr}
    ledger = SelfSettingsLedger(tmp_path / "self_settings_ledger.db")
    ledger_mod.set_default_ledger(ledger)
    ui_lock = asyncio.Lock()

    async def _aload_snap():
        return prefs.snapshot()

    async def _aload_ui():
        return prefs.ui_language

    async def _asave_ui(lang: str | None) -> bool:
        prefs.ui_language = lang
        return True

    async def _broadcast(*_a: Any, **_kw: Any) -> None:
        return None

    async def _persist_ui(normalized: str) -> dict[str, Any]:
        prefs.ui_language = normalized
        path = _locale_file(cm)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"language": normalized}), encoding="utf-8")
        return {
            "success": True,
            "language": normalized,
            "character_name": "Lanlan",
            "conversation_sync": {"success": True, "language": normalized, "previous_language": None},
        }

    async def _read_char_lang(_name: str) -> str | None:
        return _read_locale(cm)

    async def _apply_char_lang(_name: str, language: str, **_kw: Any) -> dict[str, Any]:
        previous = _read_locale(cm)
        path = _locale_file(cm)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"language": language}), encoding="utf-8")
        return {"success": True, "language": language, "previous_language": previous}

    async def _init_one(_name: str, **_kw: Any) -> None:
        return None

    async def _init_char_data() -> None:
        return None

    async def _refresh_voice(*_a: Any, **_kw: Any) -> dict[str, Any]:
        return {"success": True}

    async def _noop_clear(_cm: Any, _name: str, *, expected_generation: Any = None) -> None:
        del expected_generation

    monkeypatch.setattr(service, "aload_global_conversation_settings_snapshot", _aload_snap)
    monkeypatch.setattr(service, "save_global_conversation_settings_versioned", prefs.save_versioned)
    monkeypatch.setattr(service, "aload_ui_language_override", _aload_ui)
    monkeypatch.setattr(service, "asave_ui_language_override", _asave_ui)
    monkeypatch.setattr(service, "is_local_save_enabled", lambda: prefs.screenshot_local_save)
    monkeypatch.setattr(
        service, "set_local_save_enabled", lambda val: setattr(prefs, "screenshot_local_save", bool(val))
    )
    monkeypatch.setattr(service, "is_remote_backend_deployment", lambda: False)
    monkeypatch.setattr(service, "get_global_language_full", lambda: "zh-CN")
    # The fake config manager has no cloudsave root, so the write fence is a no-op here.
    monkeypatch.setattr("utils.cloudsave_runtime.assert_cloudsave_writable", lambda *a, **k: None)

    from utils import chat_avatar_connections

    monkeypatch.setattr(
        chat_avatar_connections, "notify_conversation_settings_changed", _broadcast, raising=False
    )
    configure_host(
        get_config_manager=lambda: cm,
        get_session_manager=lambda: sm,
        get_init_one_catgirl=lambda: _init_one,
        get_initialize_character_data=lambda: _init_char_data,
        ui_language_sync_lock=lambda: ui_lock,
        persist_ui_language_and_sync=_persist_ui,
        apply_character_language_preference=_apply_char_lang,
        read_character_language_preference=_read_char_lang,
        refresh_character_voice=_refresh_voice,
        is_voice_session_starting=lambda _n, _c, _sm: False,
        clear_character_recent_history=_noop_clear,
    )
    yield SimpleNamespace(cm=cm, prefs=prefs, mgr=mgr, sm=sm, ledger=ledger, tmp_path=tmp_path)
    ledger_mod.set_default_ledger(None)
    service.reset_host_for_tests()


async def _reconcile(
    env: Any,
    *,
    owner: str = NEXT_OWNER,
    ready: bool = True,
    sm: Any = None,
    startup_wall_ts: float | None = None,
    wait_stub: Any = None,
) -> dict[str, int]:
    async def _ready(*, stop_event: Any = None) -> bool:
        del stop_event
        return ready

    return await reconcile_self_settings_ledger(
        config_manager=env.cm,
        ledger=env.ledger,
        session_manager=sm if sm is not None else env.sm,
        current_owner_id=owner,
        startup_wall_ts=startup_wall_ts if startup_wall_ts is not None else time.time() + 60.0,
        wait_for_memory_ready=wait_stub or _ready,
    )


async def _begin(env: Any, key: str, **overrides: Any) -> dict[str, Any]:
    spec = SETTING_SPECS[key]
    kwargs: dict[str, Any] = {
        "character_name": "Lanlan",
        "setting_key": key,
        "target_scope": "global",
        "risk": spec.risk.value,
        "via": "tool",
        "old_value": None,
        "new_value": None,
        "owner_id": DEAD_OWNER,
    }
    kwargs.update(overrides)
    return await env.ledger.begin_change(**kwargs)


async def _internal(env: Any, status: str) -> list[dict[str, Any]]:
    return await env.ledger.list_changes(status=status, include_internal=True)


def _persona_override(preset: str = "p") -> dict[str, Any]:
    return {"preset_id": preset, "source": "self_settings"}


def _character(env: Any) -> dict[str, Any]:
    return env.cm.characters[CATGIRLS]["Lanlan"]


def _set_persona(env: Any, override: dict[str, Any] | None, *, uid: str | None = "uid-1") -> None:
    char = _character(env)
    reserved = char.setdefault("_reserved", {})
    if override is None:
        reserved.pop("persona_override", None)
    else:
        set_reserved(char, "persona_override", override)
    if uid is not None:
        set_reserved(char, "character_uid", uid)


def _recent_path(env: Any) -> Path:
    return env.cm.memory_dir / "Lanlan" / "recent.json"


_RECENT_PAYLOAD = [{"type": "human", "data": {"content": "hello"}}]


def _seed_recent(env: Any) -> Path:
    path = _recent_path(env)
    write_recent_payload(path, _RECENT_PAYLOAD)
    return path


def _recent_content(env: Any) -> Any:
    return json.loads(_recent_path(env).read_text(encoding="utf-8"))


def _recent_sha256(env: Any) -> str:
    path = _recent_path(env)
    if not path.exists():
        return ""
    raw = path.read_text(encoding="utf-8")
    if not raw.strip() or json.loads(raw) == []:
        return ""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


async def _begin_persona(
    env: Any,
    *,
    finalize: bool = False,
    uid: str | None = "uid-1",
    recent_baseline_sha256: str | None = None,
    use_current_recent_sha: bool = True,
) -> str:
    override = _persona_override()
    meta: dict[str, Any] = {
        "previous_persona_override": None,
        "committed_persona_override": override,
    }
    if uid is not None:
        meta["character_uid"] = uid
    sha = _recent_sha256(env) if (use_current_recent_sha and recent_baseline_sha256 is None) else recent_baseline_sha256
    row = await _begin(
        env,
        "character.persona_preset",
        target_scope="character:Lanlan",
        new_value="p",
        restarts_session=True,
        clears_recent_history=True,
        metadata=meta,
        pending_recent_clear=True,
        recent_baseline_sha256=sha,
    )
    if finalize:
        await env.ledger.finalize_change(row["change_id"])
    return row["change_id"]


# ---------------------------------------------------------------------------
# 1. The clean-start probe is cheap and creates nothing
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_clean_start_does_not_create_the_ledger_file(tmp_path: Path) -> None:
    db = tmp_path / "never_created.db"
    ledger = SelfSettingsLedger(db)
    assert await ledger.has_pending_reconciliation() is False
    assert await ledger.list_pending_reconciliation() == []
    summary = await reconcile_self_settings_ledger(
        config_manager=object(), ledger=ledger, current_owner_id=NEXT_OWNER
    )
    assert summary["checked"] == 0
    assert not db.exists()


@pytest.mark.asyncio
async def test_clean_ledger_with_only_public_rows_is_skipped(env: Any) -> None:
    await env.ledger.record_change(
        character_name="Lanlan",
        setting_key="subtitleEnabled",
        target_scope="global",
        risk="low",
        via="tool",
        old_value=False,
        new_value=True,
    )
    assert await env.ledger.has_pending_reconciliation() is False
    summary = await _reconcile(env)
    assert summary["checked"] == 0


# ---------------------------------------------------------------------------
# 2. Internal rows are invisible and can never be undone
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_internal_rows_are_hidden_and_not_undoable(env: Any) -> None:
    in_progress = await _begin(env, "subtitleEnabled", old_value=False, new_value=True)
    abandoned = await _begin(env, "subtitleEnabled", old_value=True, new_value=False)
    assert await env.ledger.mark_abandoned(abandoned["change_id"], reason="test") is True
    public = await env.ledger.record_change(
        character_name="Lanlan",
        setting_key="screenshot.local_save_enabled",
        target_scope="global",
        risk="low",
        via="tool",
        old_value=False,
        new_value=True,
    )

    listed = await env.ledger.list_changes()
    assert [r["change_id"] for r in listed] == [public["change_id"]]
    assert await env.ledger.list_changes(status="in_progress") == []
    assert await env.ledger.list_changes(status="abandoned") == []
    exposed = await env.ledger.list_changes(include_internal=True)
    assert {r["change_id"] for r in exposed} == {
        public["change_id"],
        in_progress["change_id"],
        abandoned["change_id"],
    }
    assert await env.ledger.latest_revertible_change(setting_key="subtitleEnabled") is None
    assert (
        await env.ledger.latest_recent_applied_change(
            "Lanlan", "subtitleEnabled", within_seconds=3600
        )
        is None
    )
    assert await env.ledger.has_recent_applied_change("Lanlan", "subtitleEnabled", within_seconds=3600) is False
    for cid in (in_progress["change_id"], abandoned["change_id"]):
        res = await service.rollback_change(cid, force=True, session_manager=env.sm, ledger=env.ledger)
        assert res["success"] is False
        assert res["status_code"] == 409
        assert res["code"] == "already_reverted"


# ---------------------------------------------------------------------------
# 3. Older ledger files migrate in place
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_legacy_schema_migrates_without_losing_rows(tmp_path: Path) -> None:
    db = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db))
    conn.execute(
        """
        CREATE TABLE setting_changes (
            change_id TEXT PRIMARY KEY,
            lanlan_name TEXT NOT NULL,
            setting_key TEXT NOT NULL,
            target_scope TEXT NOT NULL,
            risk TEXT NOT NULL,
            via TEXT NOT NULL,
            old_value_json TEXT NOT NULL,
            new_value_json TEXT NOT NULL,
            restarts_session INTEGER NOT NULL DEFAULT 0,
            clears_recent_history INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'applied',
            reverted_by_change_id TEXT,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "INSERT INTO setting_changes VALUES "
        "('old-1','Lanlan','subtitleEnabled','global','low','tool','false','true',0,0,'applied',NULL,"
        "'2026-01-01T00:00:00.000000Z')"
    )
    conn.commit()
    conn.close()

    ledger = SelfSettingsLedger(db)
    rows = await ledger.list_changes()
    assert [r["change_id"] for r in rows] == ["old-1"]
    assert rows[0]["metadata"] is None

    conn = sqlite3.connect(str(db))
    columns = {r[1] for r in conn.execute("PRAGMA table_info(setting_changes)")}
    indexes = {r[1] for r in conn.execute("SELECT * FROM sqlite_master WHERE type='index'")}
    conn.close()
    assert {"metadata_json", "reverts_change_id", "pending_recent_clear", "owner_id", "applied_at", "recent_baseline_sha256"} <= columns
    assert "idx_setting_changes_pending_reconcile" in indexes

    row = await ledger.begin_change(
        character_name="Lanlan",
        setting_key="subtitleEnabled",
        target_scope="global",
        risk="low",
        via="tool",
        old_value=False,
        new_value=True,
        owner_id=DEAD_OWNER,
    )
    assert await ledger.has_pending_reconciliation(exclude_owner_id=NEXT_OWNER) is True
    await ledger.finalize_change(row["change_id"])
    assert await ledger.has_pending_reconciliation(exclude_owner_id=NEXT_OWNER) is False
    assert len(await ledger.list_changes()) == 2


# ---------------------------------------------------------------------------
# 4/5. A crash before and after the setting is written, for every storage
# ---------------------------------------------------------------------------


def _p1() -> str:
    from utils.persona_presets import list_persona_presets

    return list_persona_presets()[0]["preset_id"]


def _scenario(env: Any, monkeypatch: pytest.MonkeyPatch, name: str):
    """Return ``(setting_key, target, crash_before_write, disk_is_new)`` for one storage."""
    if name == "conversation":
        return (
            "subtitleEnabled",
            True,
            lambda: monkeypatch.setattr(service, "save_global_conversation_settings_versioned", _crash_sync),
            lambda: env.prefs.settings["subtitleEnabled"] is True,
        )
    if name == "proactive_mode":
        from main_logic.self_settings.registry import infer_proactive_mode

        return (
            "proactive.mode",
            "off",
            lambda: monkeypatch.setattr(service, "save_global_conversation_settings_versioned", _crash_sync),
            lambda: infer_proactive_mode(env.prefs.settings) == "off",
        )
    if name == "screenshot":
        return (
            "screenshot.local_save_enabled",
            True,
            lambda: monkeypatch.setattr(service, "set_local_save_enabled", _crash_sync),
            lambda: env.prefs.screenshot_local_save is True,
        )
    if name == "ui_language":
        return (
            "ui.language",
            "ja",
            lambda: configure_host(persist_ui_language_and_sync=_crash_async),
            lambda: env.prefs.ui_language == "ja",
        )
    if name in ("character_language", "character_language_unset"):
        if name == "character_language":
            path = _locale_file(env.cm)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"language": "zh-CN"}), encoding="utf-8")
        return (
            "character.language_preference",
            "ja",
            lambda: configure_host(apply_character_language_preference=_crash_async),
            lambda: _read_locale(env.cm) == "ja",
        )
    if name == "voice":
        return (
            "character.voice_id",
            "voice-warm",
            lambda: monkeypatch.setattr(env.cm, "asave_characters", _crash_async),
            lambda: get_reserved(_character(env), "voice_id", default="") == "voice-warm",
        )
    if name == "user_profile":
        return (
            "user.profile",
            {"hobby": "sailing"},
            lambda: monkeypatch.setattr(env.cm, "asave_characters", _crash_async),
            lambda: env.cm.characters[USER_KEY].get("hobby") == "sailing",
        )
    if name == "user_rename":
        return (
            "user.rename",
            "NewName",
            lambda: monkeypatch.setattr(env.cm, "asave_characters", _crash_async),
            lambda: env.cm.characters[USER_KEY][PROFILE_NAME] == "NewName",
        )
    if name == "persona_preset":
        return (
            "character.persona_preset",
            _p1(),
            lambda: monkeypatch.setattr(env.cm, "asave_characters", _crash_async),
            lambda: get_reserved(_character(env), "persona_override", default=None) is not None,
        )
    raise AssertionError(name)


ALL_STORAGES = (
    "conversation",
    "proactive_mode",
    "screenshot",
    "ui_language",
    "character_language",
    "character_language_unset",
    "voice",
    "user_profile",
    "user_rename",
    "persona_preset",
)


async def _apply(env: Any, key: str, target: Any) -> dict[str, Any]:
    return await service._apply_setting_mutation(
        SETTING_SPECS[key],
        target,
        character_name="Lanlan",
        lang="en",
        via="tool",
        session_manager=env.sm,
        ledger=env.ledger,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ALL_STORAGES)
async def test_crash_before_the_write_drops_the_row(
    env: Any, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    key, target, crash_before_write, disk_is_new = _scenario(env, monkeypatch, name)
    if name == "persona_preset":
        _seed_recent(env)
    crash_before_write()
    with pytest.raises(_SimulatedCrash):
        await _apply(env, key, target)
    assert disk_is_new() is False
    # The crashed process left an in-progress row, hidden from every public view.
    assert await env.ledger.list_changes() == []
    assert len(await _internal(env, "in_progress")) == 1

    summary = await _reconcile(env)
    assert summary["checked"] == 1
    assert summary["aborted"] == 1
    assert summary["applied"] == 0 and summary["abandoned"] == 0
    assert await env.ledger.list_pending_reconciliation() == []
    assert await env.ledger.list_changes(include_internal=True) == []
    assert disk_is_new() is False
    if name == "persona_preset":
        assert _recent_content(env) == _RECENT_PAYLOAD


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ALL_STORAGES)
async def test_restart_after_a_post_write_crash_makes_the_change_visible_and_undoable(
    env: Any, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    key, target, _crash_before_write, disk_is_new = _scenario(env, monkeypatch, name)
    if name == "persona_preset":
        _seed_recent(env)
    real_finalize = env.ledger.finalize_change
    monkeypatch.setattr(env.ledger, "finalize_change", _crash_async)
    with pytest.raises(_SimulatedCrash):
        await _apply(env, key, target)
    monkeypatch.setattr(env.ledger, "finalize_change", real_finalize)
    assert disk_is_new() is True
    # Hidden from every public view until the next start settles it.
    assert await env.ledger.list_changes() == []
    assert len(await _internal(env, "in_progress")) == 1

    summary = await _reconcile(env)
    assert summary["checked"] == 1
    assert summary["applied"] == 1
    assert summary["aborted"] == 0 and summary["abandoned"] == 0
    rows = await env.ledger.list_changes()
    assert len(rows) == 1 and rows[0]["status"] == "applied"
    assert await env.ledger.list_pending_reconciliation() == []
    if name == "persona_preset":
        # The history the interrupted change owed a clear of is cleared now.
        assert _recent_content(env) == []

    rollback = await service.rollback_change(
        rows[0]["change_id"], force=True, session_manager=env.sm, ledger=env.ledger
    )
    assert rollback["success"] is True, rollback
    assert disk_is_new() is False
    assert (await env.ledger.get_change(rows[0]["change_id"]))["status"] == "reverted"


# ---------------------------------------------------------------------------
# 6. A crash in the middle of an undo
# ---------------------------------------------------------------------------


async def _crash_mid_rollback(env: Any, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str]:
    applied = await _apply(env, "subtitleEnabled", True)
    original_cid = applied["change"]["change_id"]
    real_finalize = env.ledger.finalize_change
    monkeypatch.setattr(env.ledger, "finalize_change", _crash_async)
    with pytest.raises(_SimulatedCrash):
        await service.rollback_change(original_cid, force=True, session_manager=env.sm, ledger=env.ledger)
    monkeypatch.setattr(env.ledger, "finalize_change", real_finalize)
    assert env.prefs.settings["subtitleEnabled"] is False
    in_progress = await _internal(env, "in_progress")
    assert len(in_progress) == 1
    assert (await env.ledger.get_change(original_cid))["status"] == "applied"
    return original_cid, in_progress[0]["change_id"]


@pytest.mark.asyncio
async def test_crash_mid_rollback_is_promoted_and_marks_the_target_reverted(
    env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    original_cid, rollback_cid = await _crash_mid_rollback(env, monkeypatch)
    summary = await _reconcile(env)
    assert summary["applied"] == 1
    target = await env.ledger.get_change(original_cid)
    assert target["status"] == "reverted"
    assert target["reverted_by_change_id"] == rollback_cid
    promoted = await env.ledger.get_change(rollback_cid)
    assert promoted["status"] == "applied" and promoted["via"] == "rollback"


@pytest.mark.asyncio
async def test_crash_mid_rollback_of_an_already_reverted_target_is_abandoned(
    env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    original_cid, rollback_cid = await _crash_mid_rollback(env, monkeypatch)
    assert await env.ledger.mark_reverted(original_cid, "someone-else") is True
    summary = await _reconcile(env)
    assert summary["abandoned"] == 1 and summary["applied"] == 0
    abandoned = await _internal(env, "abandoned")
    assert [r["change_id"] for r in abandoned] == [rollback_cid]
    assert abandoned[0]["metadata"]["abandoned_reason"] == "revert_target_already_reverted"
    assert (await env.ledger.get_change(original_cid))["reverted_by_change_id"] == "someone-else"


@pytest.mark.asyncio
async def test_a_second_undo_cannot_begin_while_one_is_in_progress(
    env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    original_cid, _ = await _crash_mid_rollback(env, monkeypatch)
    res = await service.rollback_change(original_cid, force=True, session_manager=env.sm, ledger=env.ledger)
    assert res["success"] is False and res["status_code"] == 409


# ---------------------------------------------------------------------------
# 7. The disk holds neither value
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_diverged_value_is_abandoned_and_stays_out_of_sight(env: Any) -> None:
    row = await _begin(env, "ui.language", old_value=None, new_value="ja")
    env.prefs.ui_language = "ko"
    summary = await _reconcile(env)
    assert summary["abandoned"] == 1 and summary["applied"] == 0 and summary["aborted"] == 0
    assert await env.ledger.list_changes() == []
    assert await env.ledger.latest_revertible_change() is None
    abandoned = await _internal(env, "abandoned")
    assert [r["change_id"] for r in abandoned] == [row["change_id"]]
    assert abandoned[0]["metadata"]["abandoned_reason"] == "diverged"
    assert env.prefs.ui_language == "ko"
    # A settled row is not looked at again.
    assert (await _reconcile(env))["checked"] == 0


@pytest.mark.asyncio
async def test_replaced_character_uid_mismatch_and_deleted_character_are_each_abandoned(env: Any) -> None:
    # (a) Same-named character still exists, but with a new UID -> abandoned via UID mismatch.
    _set_persona(env, _persona_override(), uid="uid-new")
    seeded = _seed_recent(env)
    stale_uid = await _begin_persona(env, uid="uid-old")
    summary_replaced = await _reconcile(env)
    assert summary_replaced["abandoned"] == 1
    assert [r["change_id"] for r in await _internal(env, "abandoned")] == [stale_uid]
    assert await env.ledger.list_pending_reconciliation() == []
    assert json.loads(seeded.read_text(encoding="utf-8")) == _RECENT_PAYLOAD

    # (b) Character removed altogether -> abandoned via missing character.
    del env.cm.characters[CATGIRLS]["Lanlan"]
    gone = await _begin_persona(env, uid="uid-new", use_current_recent_sha=False, recent_baseline_sha256="deadbeef")
    summary_deleted = await _reconcile(env)
    assert summary_deleted["abandoned"] == 1
    assert {r["change_id"] for r in await _internal(env, "abandoned")} == {stale_uid, gone}
    assert await env.ledger.list_pending_reconciliation() == []
    assert json.loads(seeded.read_text(encoding="utf-8")) == _RECENT_PAYLOAD


@pytest.mark.asyncio
async def test_a_change_that_wrote_nothing_is_dropped_but_an_undo_of_it_is_promoted(env: Any) -> None:
    forward = await _begin(env, "subtitleEnabled", old_value=False, new_value=False)
    summary = await _reconcile(env)
    assert summary["aborted"] == 1
    assert await env.ledger.get_change(forward["change_id"]) is None

    target = await env.ledger.record_change(
        character_name="Lanlan",
        setting_key="subtitleEnabled",
        target_scope="global",
        risk="low",
        via="tool",
        old_value=False,
        new_value=False,
    )
    undo = await _begin(
        env,
        "subtitleEnabled",
        via="rollback",
        old_value=False,
        new_value=False,
        reverts_change_id=target["change_id"],
    )
    summary = await _reconcile(env)
    assert summary["applied"] == 1
    assert (await env.ledger.get_change(undo["change_id"]))["status"] == "applied"
    assert (await env.ledger.get_change(target["change_id"]))["status"] == "reverted"


# ---------------------------------------------------------------------------
# 8. Persona preset: the recent history a crash skipped is cleared once memory is up
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("finalize", [False, True], ids=["in_progress", "applied"])
async def test_persona_crash_recovery_clears_recent_history_after_memory_is_ready(
    env: Any, finalize: bool
) -> None:
    _set_persona(env, _persona_override())
    _seed_recent(env)
    cid = await _begin_persona(env, finalize=finalize)
    waited: list[bool] = []

    async def _ready(*, stop_event: Any = None) -> bool:
        del stop_event
        waited.append(True)
        return True

    summary = await _reconcile(env, wait_stub=_ready)
    assert waited == [True]
    assert summary["recent_cleared"] == 1
    assert _recent_content(env) == []
    assert await env.ledger.list_pending_reconciliation() == []
    row = await env.ledger.get_change(cid)
    assert row["status"] == "applied"
    assert row["metadata"]["recent_clear_recovery"] == "cleared"


@pytest.mark.asyncio
async def test_persona_recovery_covers_a_revert_to_no_preset(env: Any) -> None:
    _set_persona(env, None)
    _seed_recent(env)
    row = await _begin(
        env,
        "character.persona_preset",
        via="rollback",
        target_scope="character:Lanlan",
        old_value="p",
        new_value=None,
        metadata={
            "previous_persona_override": _persona_override(),
            "committed_persona_override": None,
            "character_uid": "uid-1",
        },
        pending_recent_clear=True,
        recent_baseline_sha256=_recent_sha256(env),
    )
    summary = await _reconcile(env)
    assert summary["applied"] == 1 and summary["recent_cleared"] == 1
    assert _recent_content(env) == []
    assert (await env.ledger.get_change(row["change_id"]))["status"] == "applied"


@pytest.mark.asyncio
async def test_persona_recovery_waits_for_memory_and_retries_next_start(env: Any) -> None:
    _set_persona(env, _persona_override())
    _seed_recent(env)
    await _begin_persona(env)
    summary = await _reconcile(env, ready=False)
    assert summary["applied"] == 1 and summary["deferred"] == 1 and summary["recent_cleared"] == 0
    assert _recent_content(env) == _RECENT_PAYLOAD
    pending = await env.ledger.list_pending_reconciliation()
    assert len(pending) == 1 and pending[0]["pending_recent_clear"] is True

    summary = await _reconcile(env, owner="third-proc")
    assert summary["recent_cleared"] == 1
    assert _recent_content(env) == []


@pytest.mark.asyncio
async def test_persona_recovery_with_nothing_to_clear_just_drops_the_flag(env: Any) -> None:
    _set_persona(env, _persona_override())
    await _begin_persona(env)  # no recent.json at all
    summary = await _reconcile(env)
    assert summary["applied"] == 1 and summary["recent_skipped"] == 1
    assert not _recent_path(env).exists()
    assert await env.ledger.list_pending_reconciliation() == []


# ---------------------------------------------------------------------------
# 9. ...but never over a conversation that began after the process started
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", ["is_active", "is_starting"])
async def test_persona_recovery_leaves_history_alone_while_a_session_is_live(env: Any, flag: str) -> None:
    _set_persona(env, _persona_override())
    _seed_recent(env)
    cid = await _begin_persona(env)
    live = _FakeManager()
    setattr(live, flag, True)
    summary = await _reconcile(env, sm={"Lanlan": live})
    assert summary["recent_cleared"] == 0 and summary["recent_skipped"] == 1
    assert _recent_content(env) == _RECENT_PAYLOAD
    assert await env.ledger.list_pending_reconciliation() == []
    assert (await env.ledger.get_change(cid))["metadata"]["recent_clear_recovery"] == "session_active"


@pytest.mark.asyncio
async def test_persona_recovery_leaves_history_written_after_startup_alone(env: Any) -> None:
    _set_persona(env, _persona_override())
    path = _seed_recent(env)
    cid = await _begin_persona(env)
    started_before_the_write = os.stat(path).st_mtime - 100.0
    summary = await _reconcile(env, startup_wall_ts=started_before_the_write)
    assert summary["recent_cleared"] == 0 and summary["recent_skipped"] == 1
    assert _recent_content(env) == _RECENT_PAYLOAD
    assert (await env.ledger.get_change(cid))["metadata"]["recent_clear_recovery"] == (
        "new_conversation_detected"
    )


@pytest.mark.asyncio
async def test_persona_recovery_leaves_history_that_changes_while_waiting_alone(env: Any) -> None:
    _set_persona(env, _persona_override())
    _seed_recent(env)
    cid = await _begin_persona(env)
    newer = [{"type": "human", "data": {"content": "a new conversation"}}]

    async def _conversation_starts(*, stop_event: Any = None) -> bool:
        del stop_event
        write_recent_payload(_recent_path(env), newer)
        return True

    summary = await _reconcile(env, wait_stub=_conversation_starts)
    assert summary["recent_cleared"] == 0 and summary["recent_skipped"] == 1
    assert _recent_content(env) == newer
    assert (await env.ledger.get_change(cid))["metadata"]["recent_clear_recovery"] == "recent_modified"


@pytest.mark.asyncio
async def test_persona_recovery_notices_a_rewrite_of_identical_content(env: Any) -> None:
    _set_persona(env, _persona_override())
    _seed_recent(env)
    cid = await _begin_persona(env)

    async def _same_bytes_rewritten(*, stop_event: Any = None) -> bool:
        del stop_event
        write_recent_payload(_recent_path(env), _RECENT_PAYLOAD)
        return True

    summary = await _reconcile(env, wait_stub=_same_bytes_rewritten)
    assert summary["recent_cleared"] == 0
    assert _recent_content(env) == _RECENT_PAYLOAD
    assert (await env.ledger.get_change(cid))["metadata"]["recent_clear_recovery"] == "recent_modified"


@pytest.mark.asyncio
async def test_persona_recovery_leaves_history_when_the_persona_changes_while_waiting(env: Any) -> None:
    _set_persona(env, _persona_override())
    _seed_recent(env)
    cid = await _begin_persona(env)

    async def _user_picks_another_persona(*, stop_event: Any = None) -> bool:
        del stop_event
        _set_persona(env, _persona_override("other"))
        return True

    summary = await _reconcile(env, wait_stub=_user_picks_another_persona)
    assert summary["recent_cleared"] == 0 and summary["recent_skipped"] == 1
    assert _recent_content(env) == _RECENT_PAYLOAD
    assert (await env.ledger.get_change(cid))["metadata"]["recent_clear_recovery"] == "persona_changed"


@pytest.mark.asyncio
async def test_persona_recovery_leaves_history_when_the_character_is_replaced_while_waiting(
    env: Any,
) -> None:
    _set_persona(env, _persona_override())
    _seed_recent(env)
    cid = await _begin_persona(env)

    async def _character_recreated(*, stop_event: Any = None) -> bool:
        del stop_event
        _set_persona(env, _persona_override(), uid="uid-2")
        return True

    summary = await _reconcile(env, wait_stub=_character_recreated)
    assert summary["recent_cleared"] == 0
    assert _recent_content(env) == _RECENT_PAYLOAD
    assert (await env.ledger.get_change(cid))["metadata"]["recent_clear_recovery"] == "character_changed"


@pytest.mark.asyncio
async def test_persona_recovery_is_deferred_during_cloud_maintenance(
    env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from utils.cloudsave_runtime import MaintenanceModeError

    def _fenced(*_a: Any, **_kw: Any) -> None:
        raise MaintenanceModeError("maintenance", operation="save")

    monkeypatch.setattr("utils.cloudsave_runtime.assert_cloudsave_writable", _fenced)
    _set_persona(env, _persona_override())
    _seed_recent(env)
    await _begin_persona(env)
    summary = await _reconcile(env)
    assert summary["deferred"] == 1 and summary["recent_cleared"] == 0
    assert _recent_content(env) == _RECENT_PAYLOAD
    pending = await env.ledger.list_pending_reconciliation()
    assert len(pending) == 1 and pending[0]["pending_recent_clear"] is True


# ---------------------------------------------------------------------------
# 10. A change this very process is still making is never touched
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_rows_of_the_running_process_are_left_alone(env: Any) -> None:
    mine = await _begin(env, "subtitleEnabled", old_value=False, new_value=True, owner_id=None)
    assert (await env.ledger.list_pending_reconciliation())[0]["owner_id"] == get_process_owner_id()
    assert await env.ledger.has_pending_reconciliation(exclude_owner_id=get_process_owner_id()) is False
    summary = await _reconcile(env, owner=get_process_owner_id())
    assert summary["checked"] == 0
    assert [r["change_id"] for r in await _internal(env, "in_progress")] == [mine["change_id"]]
    # Another process (a later start) does settle it.
    summary = await _reconcile(env, owner=NEXT_OWNER)
    assert summary["checked"] == 1 and summary["aborted"] == 1


# ---------------------------------------------------------------------------
# 11. Wiring: detached, de-duplicated, and stopped at shutdown
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_schedule_is_detached_deduplicated_and_closable(
    env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    async def _slow(**_kw: Any) -> dict[str, int]:
        started.set()
        await release.wait()
        return {"checked": 0}

    monkeypatch.setattr(reconcile, "reconcile_self_settings_ledger", _slow)
    try:
        first = reconcile.schedule_self_settings_reconciliation(env.cm, ledger=env.ledger)
        assert first is not None and not first.done()
        assert reconcile.schedule_self_settings_reconciliation(env.cm, ledger=env.ledger) is first
        await asyncio.wait_for(started.wait(), timeout=2.0)
        await reconcile.aclose_self_settings_reconciliation()
        assert first.done() and first.cancelled()
        assert reconcile._reconcile_task is None and reconcile._reconcile_stop is None
    finally:
        release.set()
        await reconcile.aclose_self_settings_reconciliation()


def test_schedule_without_a_running_loop_does_nothing() -> None:
    assert reconcile.schedule_self_settings_reconciliation(object()) is None


@pytest.mark.asyncio
async def test_a_failing_reconciliation_never_escapes_the_background_task(
    env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _boom(**_kw: Any) -> dict[str, int]:
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(reconcile, "reconcile_self_settings_ledger", _boom)
    task = reconcile.schedule_self_settings_reconciliation(env.cm, ledger=env.ledger)
    assert task is not None
    await asyncio.wait_for(task, timeout=2.0)
    assert task.exception() is None
    await reconcile.aclose_self_settings_reconciliation()


def test_main_server_schedules_after_the_storage_gate_and_stops_before_the_http_pools() -> None:
    source = (REPO_ROOT / "app" / "main_server" / "__init__.py").read_text(encoding="utf-8")
    assert source.count("schedule_self_settings_reconciliation(_config_manager)") == 2
    barrier = source.index("async def release_storage_startup_barrier")
    startup = source.index("async def on_startup")
    shutdown = source.index("async def on_shutdown")
    first = source.index("schedule_self_settings_reconciliation(_config_manager)")
    second = source.index("schedule_self_settings_reconciliation(_config_manager)", first + 1)
    assert barrier < first < startup < second < shutdown
    # The storage gate returns early in on_startup; scheduling sits after that return.
    assert source.index("blocking_reason", startup) < second
    close = source.index("aclose_self_settings_reconciliation,", shutdown)
    assert close < source.index("aclose_internal_http_client,", shutdown)
    # It is a lazy, function-local import: nothing is imported at module load.
    assert "\nfrom main_logic.self_settings.reconcile import" not in source


# ---------------------------------------------------------------------------
# 12. Review-hardening invariants (strict reads, provenance, UI sync, admission, CAS)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_latest_recent_applied_uses_completion_time_and_reconcile_preserves_created_at(
    env: Any,
) -> None:
    row = await _begin(env, "subtitleEnabled", old_value=False, new_value=True)
    # Backdate created_at outside a 60s window while finalizing right now.
    conn = sqlite3.connect(str(env.ledger.resolve_db_path()))
    conn.execute(
        "UPDATE setting_changes SET created_at = '2026-01-01T00:00:00.000000Z' WHERE change_id = ?",
        (row["change_id"],),
    )
    conn.commit()
    conn.close()

    await env.ledger.finalize_change(row["change_id"])
    recent = await env.ledger.latest_recent_applied_change(
        "Lanlan", "subtitleEnabled", within_seconds=60.0
    )
    assert recent is not None and recent["change_id"] == row["change_id"]

    # Startup reconciliation promotes with stamp_applied_at=False so an old crash leftover
    # does not masquerade as a fresh change right after restart.
    old_crash = await _begin(env, "focusModeEnabled", old_value=False, new_value=True)
    conn = sqlite3.connect(str(env.ledger.resolve_db_path()))
    conn.execute(
        "UPDATE setting_changes SET created_at = '2026-01-01T00:00:00.000000Z' WHERE change_id = ?",
        (old_crash["change_id"],),
    )
    conn.commit()
    conn.close()
    env.prefs.settings["focusModeEnabled"] = True
    assert (await _reconcile(env))["applied"] == 1
    assert (
        await env.ledger.latest_recent_applied_change("Lanlan", "focusModeEnabled", within_seconds=60.0)
        is None
    )


@pytest.mark.asyncio
async def test_corrupt_preference_screenshot_locale_and_characters_defer_instead_of_dropping_intent(
    env: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from utils import preferences as prefs_mod, screenshot_store

    # 1. Corrupt user_preferences.json -> strict conversation & UI readers raise -> deferred.
    bad_prefs = tmp_path / "user_preferences.json"
    bad_prefs.write_text("{corrupt", encoding="utf-8")
    monkeypatch.setattr(prefs_mod, "_get_active_preferences_path", lambda: str(bad_prefs))
    monkeypatch.setattr(
        service,
        "aload_global_conversation_settings_snapshot",
        prefs_mod.aload_global_conversation_settings_snapshot,
    )
    monkeypatch.setattr(service, "aload_ui_language_override", prefs_mod.aload_ui_language_override)
    conv_row = await _begin(env, "subtitleEnabled", old_value=False, new_value=True)
    ui_row = await _begin(env, "ui.language", old_value=None, new_value="ja")

    # 2. Corrupt screenshot_config.json -> strict screenshot reader raises -> deferred.
    bad_shot_cm = SimpleNamespace(
        load_json_config=lambda _fn: (_ for _ in ()).throw(json.JSONDecodeError("bad", "", 0))
    )
    monkeypatch.setattr("utils.config_manager.get_config_manager", lambda: bad_shot_cm)
    monkeypatch.setattr(service, "is_local_save_enabled", screenshot_store.is_local_save_enabled)
    shot_row = await _begin(env, "screenshot.local_save_enabled", old_value=False, new_value=True)

    # 3. Corrupt prompt_locale.json -> _read_locale_file_sync returns _UNREADABLE -> deferred.
    loc_path = _locale_file(env.cm)
    loc_path.parent.mkdir(parents=True, exist_ok=True)
    loc_path.write_text("{bad json", encoding="utf-8")
    char_lang_row = await _begin(
        env,
        "character.language_preference",
        target_scope="character:Lanlan",
        old_value="zh-CN",
        new_value="ja",
        metadata={"previous_explicit_durable": None},
    )

    # 4. Corrupt characters.json -> strict aload_characters raises -> deferred.
    orig_aload_chars = env.cm.aload_characters

    async def _corrupt_aload_chars(*, require_authoritative: bool = False) -> dict[str, Any]:
        if require_authoritative:
            raise json.JSONDecodeError("bad chars", "", 0)
        return await orig_aload_chars()

    monkeypatch.setattr(env.cm, "aload_characters", _corrupt_aload_chars)
    voice_row = await _begin(
        env,
        "character.voice_id",
        target_scope="character:Lanlan",
        old_value="voice-default",
        new_value="voice-warm",
    )

    summary = await _reconcile(env)
    assert summary["deferred"] == 5
    assert summary["aborted"] == 0 and summary["applied"] == 0 and summary["abandoned"] == 0
    remaining = {r["change_id"] for r in await _internal(env, "in_progress")}
    assert remaining == {
        conv_row["change_id"],
        ui_row["change_id"],
        shot_row["change_id"],
        char_lang_row["change_id"],
        voice_row["change_id"],
    }


@pytest.mark.asyncio
async def test_ui_language_split_write_promotes_ui_only_and_stays_cleanly_undoable(env: Any) -> None:
    # Seed Lanlan's durable locale to en-US, UI override is already ja-JP (crashed before char sync).
    loc_path = _locale_file(env.cm)
    loc_path.parent.mkdir(parents=True, exist_ok=True)
    loc_path.write_text(json.dumps({"language": "en-US"}), encoding="utf-8")
    set_reserved(_character(env), "character_uid", "uid-1")
    env.prefs.ui_language = "ja-JP"

    row = await _begin(
        env,
        "ui.language",
        old_value="en-US",
        new_value="ja-JP",
        metadata={
            "synced_character_name": "Lanlan",
            "synced_character_language_from": "en-US",
            "synced_character_language_to": "ja-JP",
            "synced_character_uid": "uid-1",
        },
    )
    summary = await _reconcile(env)
    assert summary["applied"] == 1
    settled = await env.ledger.get_change(row["change_id"])
    assert settled is not None and settled["status"] == "applied"
    assert "synced_character_name" not in (settled["metadata"] or {})
    assert (settled["metadata"] or {}).get("partial_ui_only_recovered") is True

    # Ordinary (non-forced) undo now restores UI cleanly without hitting setting_drifted
    # and without mutating Lanlan's locale.
    rb = await service.rollback_change(
        row["change_id"], force=False, session_manager=env.sm, ledger=env.ledger
    )
    assert rb["success"] is True and rb["status_code"] == 200
    assert env.prefs.ui_language == "en-US"
    assert _read_locale(env.cm) == "en-US"


@pytest.mark.asyncio
async def test_ui_language_persist_hook_jsonresponse_failed_rollback_retains_in_progress_row(
    env: Any,
) -> None:
    from fastapi.responses import JSONResponse

    env.prefs.ui_language = "en-US"
    loc_path = _locale_file(env.cm)
    loc_path.parent.mkdir(parents=True, exist_ok=True)
    loc_path.write_text(json.dumps({"language": "en-US"}), encoding="utf-8")
    set_reserved(_character(env), "character_uid", "uid-1")

    async def _split_persist(normalized: str) -> JSONResponse:
        # UI persisted to normalized, character sync failed, and UI rollback also failed.
        env.prefs.ui_language = normalized
        return JSONResponse(
            {
                "success": False,
                "error": "sync failed and rollback failed",
                "ui_language": normalized,
                "ui_language_rollback_succeeded": False,
                "partial_persistence": True,
            },
            status_code=500,
        )

    configure_host(persist_ui_language_and_sync=_split_persist)
    gen_before = service.get_settings_write_generation("Lanlan")
    res = await _apply(env, "ui.language", "ja")
    assert res["success"] is False
    assert service.get_settings_write_generation("Lanlan") == gen_before + 1
    leftovers = await _internal(env, "in_progress")
    assert len(leftovers) == 1
    # Startup reconciliation settles the split UI write cleanly as UI-only.
    summary = await _reconcile(env)
    assert summary["applied"] == 1
    settled = await env.ledger.get_change(leftovers[0]["change_id"])
    assert settled is not None and settled["status"] == "applied"
    assert (settled["metadata"] or {}).get("partial_ui_only_recovered") is True

    # Conversely, when the hook confirms rollback_succeeded=True, the in_progress row IS aborted.
    env.prefs.ui_language = "en-US"

    async def _rolled_back_persist(_normalized: str) -> JSONResponse:
        return JSONResponse(
            {
                "success": False,
                "error": "sync failed",
                "ui_language": "en-US",
                "ui_language_rollback_succeeded": True,
            },
            status_code=500,
        )

    configure_host(persist_ui_language_and_sync=_rolled_back_persist)
    res2 = await _apply(env, "ui.language", "ja")
    assert res2["success"] is False
    assert await _internal(env, "in_progress") == []


@pytest.mark.asyncio
async def test_corrupt_utf8_recent_file_defers_only_that_character(env: Any) -> None:
    # Add a second character with a healthy recent.json.
    env.cm.characters[CATGIRLS]["Mimi"] = {PROFILE_NAME: "Mimi", "_reserved": {}}
    set_reserved(env.cm.characters[CATGIRLS]["Mimi"], "persona_override", _persona_override())
    set_reserved(env.cm.characters[CATGIRLS]["Mimi"], "character_uid", "uid-mimi")
    _set_persona(env, _persona_override())

    bad_path = _recent_path(env)
    bad_path.parent.mkdir(parents=True, exist_ok=True)
    bad_path.write_bytes(b"\xff\xfe\xfd")

    good_path = env.cm.memory_dir / "Mimi" / "recent.json"
    write_recent_payload(good_path, _RECENT_PAYLOAD)
    good_sha = hashlib.sha256(good_path.read_text(encoding="utf-8").encode("utf-8")).hexdigest()

    await _begin(
        env,
        "character.persona_preset",
        character_name="Lanlan",
        target_scope="character:Lanlan",
        new_value="p",
        metadata={"previous_persona_override": None, "committed_persona_override": _persona_override(), "character_uid": "uid-1"},
        pending_recent_clear=True,
        recent_baseline_sha256="deadbeef",
    )
    await _begin(
        env,
        "character.persona_preset",
        character_name="Mimi",
        target_scope="character:Mimi",
        new_value="p",
        metadata={"previous_persona_override": None, "committed_persona_override": _persona_override(), "character_uid": "uid-mimi"},
        pending_recent_clear=True,
        recent_baseline_sha256=good_sha,
    )
    summary = await _reconcile(env)
    assert summary["deferred"] == 1
    assert summary["recent_cleared"] == 1
    assert json.loads(good_path.read_text(encoding="utf-8")) == []
    pending = await env.ledger.list_pending_reconciliation()
    assert [r["lanlan_name"] for r in pending] == ["Lanlan"]


@pytest.mark.asyncio
async def test_persona_provenance_protects_new_conversation_after_clear_flag_failure_or_deferral(
    env: Any,
) -> None:
    # Scenario: normal clear succeeded (or recovery deferred), flag stayed set, user completed
    # a brand-new conversation before restarting -> next startup MUST NOT wipe it.
    _set_persona(env, _persona_override())
    _seed_recent(env)
    cid = await _begin_persona(env, finalize=True)

    # Simulate user having a new conversation before next restart (even predating next startup_wall_ts).
    new_chat = [{"type": "human", "data": {"content": "brand new chat after preset"}}]
    write_recent_payload(_recent_path(env), new_chat)

    summary = await _reconcile(env)
    assert summary["recent_cleared"] == 0 and summary["recent_skipped"] == 1
    assert _recent_content(env) == new_chat
    assert await env.ledger.list_pending_reconciliation() == []
    assert (await env.ledger.get_change(cid))["metadata"]["recent_clear_recovery"] == (
        "recent_provenance_mismatch"
    )


@pytest.mark.asyncio
async def test_persona_recovery_serializes_with_session_admission_during_aload_characters(
    env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from main_logic.core.session_lifecycle import SessionOwnershipMixin

    class _RealBarrierMgr(SessionOwnershipMixin):
        def __init__(self) -> None:
            self.lock = asyncio.Lock()
            self.is_active = False
            self._starting_session_count = 0
            self.pending_input_data: list[Any] = []
            self.session = None
            self._init_session_lifecycle_state()

        @property
        def is_starting(self) -> bool:
            return self._starting_session_count > 0

    # (a) Session starts while aload_characters is awaiting -> _wait_session_handoff blocks
    #     until recovery finishes clearing recent.json, so session sees [] (never torn state).
    mgr = _RealBarrierMgr()
    _set_persona(env, _persona_override())
    _seed_recent(env)
    await _begin_persona(env, finalize=True)

    aload_entered = asyncio.Event()
    allow_aload = asyncio.Event()
    orig_aload = env.cm.aload_characters

    async def _slow_aload() -> dict[str, Any]:
        aload_entered.set()
        await allow_aload.wait()
        return await orig_aload()

    monkeypatch.setattr(env.cm, "aload_characters", _slow_aload)
    rec_task = asyncio.create_task(_reconcile(env, sm={"Lanlan": mgr}))
    await asyncio.wait_for(aload_entered.wait(), timeout=2.0)

    # Simulate start_session claiming admission and awaiting _wait_session_handoff.
    deadline = asyncio.get_running_loop().time() + 5.0
    op, token = mgr._claim_start_operation(None, "req-1", "text", deadline, advance_generation=False)
    handoff_done = asyncio.Event()

    async def _handoff() -> None:
        await mgr._wait_session_handoff(deadline)
        handoff_done.set()

    handoff_task = asyncio.create_task(_handoff())
    await asyncio.sleep(0.05)
    assert not handoff_done.is_set(), "start_session handoff must wait while recovery holds the barrier"

    allow_aload.set()
    summary = await asyncio.wait_for(rec_task, timeout=2.0)
    await asyncio.wait_for(handoff_task, timeout=2.0)
    mgr._finish_start_operation(op, token)
    assert summary["recent_cleared"] == 1
    assert _recent_content(env) == []

    # (b) Fallback without run_while_session_idle: session turning starting during aload_characters
    #     aborts the clear via the post-await / in-lock check.
    monkeypatch.setattr(env.cm, "aload_characters", orig_aload)
    _seed_recent(env)
    cid2 = await _begin_persona(env, finalize=True)
    plain_mgr = _FakeManager()

    async def _flip_starting_during_aload() -> dict[str, Any]:
        plain_mgr.is_starting = True
        return await orig_aload()

    monkeypatch.setattr(env.cm, "aload_characters", _flip_starting_during_aload)
    summary2 = await _reconcile(env, sm={"Lanlan": plain_mgr})
    assert summary2["recent_cleared"] == 0 and summary2["recent_skipped"] == 1
    assert _recent_content(env) == _RECENT_PAYLOAD
    assert (await env.ledger.get_change(cid2))["metadata"]["recent_clear_recovery"] == "session_active"


@pytest.mark.asyncio
async def test_turn_check_cas_retry_refreshes_in_progress_baseline_and_rechecks_staleness(
    env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. CAS retry on proactive.mode refreshes old_value in the in_progress row before retrying
    #    when a concurrent writer changes one switch between begin_change and the first save.
    env.prefs.settings["proactiveChatEnabled"] = True
    env.prefs.settings["proactiveVisionChatEnabled"] = True
    initial_rev = env.prefs.revision
    orig_begin = env.ledger.begin_change

    async def _begin_then_external_edit(**kw: Any) -> dict[str, Any]:
        row = await orig_begin(**kw)
        # Concurrent user turns off proactiveChatEnabled after begin_change recorded True.
        env.prefs.save_versioned({"proactiveChatEnabled": False})
        return row

    real_finalize = env.ledger.finalize_change
    monkeypatch.setattr(env.ledger, "begin_change", _begin_then_external_edit)
    monkeypatch.setattr(env.ledger, "finalize_change", _crash_async)
    with pytest.raises(_SimulatedCrash):
        await service._apply_setting_mutation(
            SETTING_SPECS["proactive.mode"],
            "off",
            character_name="Lanlan",
            lang="en",
            via="turn_check",
            cas_revision=initial_rev,
            turn_check_order=(100.0, 1),
            session_manager=env.sm,
            ledger=env.ledger,
        )
    monkeypatch.setattr(env.ledger, "begin_change", orig_begin)
    monkeypatch.setattr(env.ledger, "finalize_change", real_finalize)
    leftover = (await _internal(env, "in_progress"))[0]
    # Baseline MUST reflect proactiveChatEnabled=False (not True from before the user's edit!).
    assert isinstance(leftover["old_value"], dict)
    assert leftover["old_value"]["proactiveChatEnabled"] is False
    assert leftover["old_value"]["proactiveVisionChatEnabled"] is True

    # Reconcile and undo -> user's independent proactiveChatEnabled=False MUST stay False.
    assert (await _reconcile(env))["applied"] == 1
    rb = await service.rollback_change(
        leftover["change_id"], force=True, session_manager=env.sm, ledger=env.ledger
    )
    assert rb["success"] is True
    assert env.prefs.settings["proactiveChatEnabled"] is False
    assert env.prefs.settings["proactiveVisionChatEnabled"] is True

    # 1b. If refreshing the in_progress baseline fails before retry, do NOT dispatch the retry write.
    env.prefs.settings["proactiveChatEnabled"] = True
    env.prefs.settings["proactiveVisionChatEnabled"] = True
    rev_1b = env.prefs.revision
    orig_update = env.ledger.update_in_progress_values

    async def _boom_update(*_a: Any, **_kw: Any) -> bool:
        raise RuntimeError("sqlite locked")

    monkeypatch.setattr(env.ledger, "begin_change", _begin_then_external_edit)
    monkeypatch.setattr(env.ledger, "update_in_progress_values", _boom_update)
    res_1b = await service._apply_setting_mutation(
        SETTING_SPECS["proactive.mode"],
        "off",
        character_name="Lanlan",
        lang="en",
        via="turn_check",
        cas_revision=rev_1b,
        turn_check_order=(101.0, 1),
        session_manager=env.sm,
        ledger=env.ledger,
    )
    monkeypatch.setattr(env.ledger, "begin_change", orig_begin)
    monkeypatch.setattr(env.ledger, "update_in_progress_values", orig_update)
    assert res_1b == {"success": False, "error": "ledger_write_failed"}
    # Retry write was never dispatched: proactiveVisionChatEnabled stayed True.
    assert env.prefs.settings["proactiveVisionChatEnabled"] is True
    assert await _internal(env, "in_progress") == []

    # 2. Staleness flipping during begin_change aborts BEFORE dispatching conversation or screenshot write.
    for key, target in (("subtitleEnabled", True), ("screenshot.local_save_enabled", True)):
        stale_flag = {"v": False}

        async def _begin_then_stale(**kw: Any) -> dict[str, Any]:
            row = await orig_begin(**kw)
            stale_flag["v"] = True
            return row

        monkeypatch.setattr(env.ledger, "begin_change", _begin_then_stale)
        res = await service._apply_setting_mutation(
            SETTING_SPECS[key],
            target,
            character_name="Lanlan",
            lang="en",
            via="turn_check",
            abort_if_stale=lambda: stale_flag["v"],
            session_manager=env.sm,
            ledger=env.ledger,
        )
        monkeypatch.setattr(env.ledger, "begin_change", orig_begin)
        assert res["stale"] is True
        assert await _internal(env, "in_progress") == []
    assert env.prefs.settings["subtitleEnabled"] is False
    assert env.prefs.screenshot_local_save is False


@pytest.mark.asyncio
async def test_noise_reduction_runtime_hook_still_syncs_when_finalize_fails(
    env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    nr_calls: list[bool] = []

    async def _spy_nr(enabled: bool) -> None:
        nr_calls.append(enabled)

    async def _boom_finalize(*_a: Any, **_kw: Any) -> dict[str, Any]:
        raise RuntimeError("sqlite busy")

    configure_host(apply_noise_reduction_if_current=_spy_nr)
    monkeypatch.setattr(env.ledger, "finalize_change", _boom_finalize)
    res = await _apply(env, "noiseReductionEnabled", False)
    assert res == {"success": False, "error": "ledger_write_failed"}
    assert env.prefs.settings["noiseReductionEnabled"] is False
    assert nr_calls == [False]
