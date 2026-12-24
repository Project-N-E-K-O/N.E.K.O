"""Launch recovery of a character rename / delete the process died in the middle of.

The transactions are the real ones in ``characters_router/crud.py``. A death
is simulated by raising a ``BaseException`` that none of their handlers
catches from one of their own steps: the in-process rollback does not run,
and the disk is left exactly as a killed process would leave it.
"""

import asyncio
import errno
import importlib
import json
import os
import shutil
import sqlite3
import stat
import threading
from contextlib import ExitStack, closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from main_routers.shared_state import init_shared_state
from services import character_operation_journal as journal_module
from services.character_operation_journal import (
    BACKUP_ROOT_DIRNAME,
    JOURNAL_FILENAME,
    JOURNAL_SCHEMA,
    JOURNALED_DIR_TAG,
    MAX_RECOVERY_ATTEMPTS,
    OPERATION_RENAME,
    SET_ASIDE_DIR_PREFIX,
    CharacterOperationJournal,
    carry_pending_character_operations,
    recover_pending_character_operations,
)
from utils.cloudsave_runtime import bootstrap_local_cloudsave_environment
from utils.config_manager import ConfigManager, ensure_catgirl_character_id


class _ProcessKilled(BaseException):
    """Stands for the process dying: not an Exception, so no rollback handler runs."""


class _DummyRequest:
    def __init__(self, payload):
        self._payload = payload

    async def json(self):
        return self._payload


def _make_config_manager(tmp_root: Path):
    with patch.object(ConfigManager, "_get_documents_directory", return_value=tmp_root), patch.object(
        ConfigManager, "_get_standard_data_directory_candidates", return_value=[tmp_root],
    ), patch.object(
        ConfigManager, "get_legacy_app_root_candidates", return_value=[],
    ), patch.object(
        ConfigManager, "_get_project_root", return_value=tmp_root,
    ):
        config_manager = ConfigManager("N.E.K.O")
    config_manager._get_standard_data_directory_candidates = lambda: [tmp_root]
    config_manager.get_legacy_app_root_candidates = lambda: []
    config_manager.project_memory_dir = tmp_root / "memory" / "store"
    return config_manager


async def _noop(*_args, **_kwargs):
    return None


@pytest.fixture
def stage(tmp_path):
    """A real config manager on a temporary root, with the crud module bound to it."""
    cm = _make_config_manager(tmp_path)
    bootstrap_local_cloudsave_environment(cm)
    with patch("utils.config_manager._config_manager", cm):
        init_shared_state(
            role_state={},
            steamworks=None,
            templates=None,
            config_manager=cm,
            initialize_character_data=_noop,
            switch_current_catgirl_fast=_noop,
            init_one_catgirl=_noop,
            remove_one_catgirl=_noop,
        )
        crud = importlib.reload(importlib.import_module("main_routers.characters_router.crud"))
        with (
            patch.object(crud, "release_memory_server_character", AsyncMock(return_value=True)),
            patch.object(crud, "notify_memory_server_reload", AsyncMock(return_value=True)),
        ):
            yield SimpleNamespace(cm=cm, crud=crud, root=Path(cm.app_docs_dir))


def _add_character(cm, name: str, *, memory: str = "history") -> None:
    characters = cm.load_characters()
    entry = {"昵称": name}
    # Every stored card carries its immutable id (assigned at load in the app).
    ensure_catgirl_character_id(entry)
    characters.setdefault("猫娘", {})[name] = entry
    cm.save_characters(characters, bypass_write_fence=True)
    memory_dir = Path(cm.memory_dir) / name
    memory_dir.mkdir(parents=True, exist_ok=True)
    (memory_dir / "recent.json").write_text("[]", encoding="utf-8")
    (memory_dir / "facts.json").write_text(json.dumps({"note": memory}), encoding="utf-8")
    cm.card_faces_dir.mkdir(parents=True, exist_ok=True)
    (cm.card_faces_dir / f"{name}.png").write_bytes(b"face-of-" + name.encode())
    cm.card_face_meta_path(name).write_text(json.dumps({"owner": name}), encoding="utf-8")


def _roster_on_disk(cm) -> dict:
    path = Path(cm.get_runtime_config_path("characters.json"))
    return json.loads(path.read_text(encoding="utf-8"))


def _journal_dirs(cm) -> list[Path]:
    root = Path(cm.app_docs_dir) / BACKUP_ROOT_DIRNAME
    if not root.is_dir():
        return []
    return sorted(entry for entry in root.iterdir() if entry.is_dir() and JOURNALED_DIR_TAG in entry.name)


def _journal(cm) -> dict:
    (directory,) = _journal_dirs(cm)
    return json.loads((directory / JOURNAL_FILENAME).read_text(encoding="utf-8"))


def _tombstoned(cm) -> set[str]:
    state = cm.load_character_tombstones_state()
    return {str(entry.get("character_name")) for entry in state.get("tombstones") or []}


def _kill_on_save(cm, should_kill):
    original_save = cm.save_characters

    def save(data, character_json_path=None, *, bypass_write_fence=False):
        if not bypass_write_fence and should_kill(data.get("猫娘") or {}):
            raise _ProcessKilled
        return original_save(
            data, character_json_path=character_json_path, bypass_write_fence=bypass_write_fence,
        )

    return patch.object(cm, "save_characters", side_effect=save)


def _facts(cm, name: str) -> dict:
    return json.loads((Path(cm.memory_dir) / name / "facts.json").read_text(encoding="utf-8"))


# -- rename ---------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(("old_name", "new_name"), [("Yui", "YUI"), ("YUI", "Yui"), ("YUI", "Other")])
@pytest.mark.skipif(os.name != "nt", reason="Windows refuses to move a directory with an open SQLite handle")
async def test_locked_database_keeps_every_memory_file_on_failed_rename(stage, old_name, new_name):
    cm, crud = stage.cm, stage.crud
    _add_character(cm, old_name)
    source = Path(cm.memory_dir) / old_name
    (source / "cursors.json").write_text("{}", encoding="utf-8")
    (source / "persona.json").write_text("[]", encoding="utf-8")
    with closing(sqlite3.connect(source / "time_indexed.db")) as conn:
        conn.execute("CREATE TABLE notes (i INTEGER)")
        conn.commit()
        original = {p.name: p.read_bytes() for p in source.iterdir()}
        response = await crud.rename_catgirl(old_name, _DummyRequest({"new_name": new_name}))
        assert response.status_code == 500
        assert "WinError 32" in json.loads(response.body)["error"]
        assert _journal_dirs(cm) == []
        assert old_name in _roster_on_disk(cm)["猫娘"]
        assert {p.name: p.read_bytes() for p in source.iterdir()} == original
        assert not any(p.name == new_name for p in source.parent.iterdir())
        faces = {p.name for p in cm.card_faces_dir.iterdir()}
        assert {f"{old_name}.png", f"{old_name}.json"} <= faces
    assert recover_pending_character_operations(cm) == []
    assert {p.name: p.read_bytes() for p in source.iterdir()} == original


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "nt", reason="SQLite locks directory moves on Windows")
@pytest.mark.parametrize("new_name", ["NEKO", "Other", pytest.param(None, id="delete")])
async def test_database_opened_after_snapshot_prevents_partial_deletion(stage, new_name):
    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Keep")
    _add_character(cm, "Neko")
    source = Path(cm.memory_dir) / "Neko"
    db = source / "time_indexed.db"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE notes (i INTEGER)")
    original = {p.name: p.read_bytes() for p in source.iterdir()}
    operation = "rename_character_memory_storage" if new_name else "delete_character_memory_storage"
    mutate = getattr(crud, operation)
    with ExitStack() as stack:
        def open_before_mutation(*args, **kwargs):
            # The storage operation runs on a worker. The test closes this
            # otherwise idle handle on the event loop after rollback.
            stack.enter_context(closing(sqlite3.connect(db, check_same_thread=False)))
            return mutate(*args, **kwargs)

        stack.enter_context(patch.object(crud, operation, open_before_mutation))
        if new_name:
            response = await crud.rename_catgirl("Neko", _DummyRequest({"new_name": new_name}))
        else:
            response = await crud.delete_catgirl("Neko")
        assert "memory restore failed" in json.loads(response.body)["error"]
        assert {p.name: p.read_bytes() for p in source.iterdir()} == original
        assert {p.name for p in source.parent.iterdir()} == {"Keep", "Neko"}
        assert _journal(cm)["step"] == "rolling_back"
    assert [r["outcome"] for r in recover_pending_character_operations(cm)] == ["rolled_back"]
    assert {p.name: p.read_bytes() for p in source.iterdir()} == original


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(("old", "new"), [("Neko", "NEKO"), ("NEKO", "Neko")])
async def test_case_only_rollback_preserves_original_spelling(stage, old, new):
    cm, crud = stage.cm, stage.crud
    _add_character(cm, old)
    crud.notify_memory_server_reload.side_effect = [False, True]
    response = await crud.rename_catgirl(old, _DummyRequest({"new_name": new}))
    assert response.status_code == 500
    assert old in _roster_on_disk(cm)["猫娘"]
    assert old in {p.name for p in Path(cm.memory_dir).iterdir()}
    faces = {p.name for p in cm.card_faces_dir.iterdir()}
    assert {f"{old}.png", f"{old}.json"} <= faces
    assert (cm.card_faces_dir / f"{old}.png").read_bytes() == b"face-of-" + old.encode()
    assert _journal_dirs(cm) == []


@pytest.mark.unit
@pytest.mark.asyncio
async def test_failed_live_restore_keeps_original_and_retries_at_launch(stage):
    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Old")
    source = Path(cm.memory_dir) / "Old"
    real_copy = shutil.copytree

    def fail_restore(src, dst, **kwargs):
        if BACKUP_ROOT_DIRNAME in Path(src).parts:
            Path(dst).mkdir(parents=True, exist_ok=True)
            raise OSError("incomplete restore")
        return real_copy(src, dst, **kwargs)

    with (
        patch.object(shutil, "copytree", fail_restore),
        patch.object(crud, "rename_character_memory_storage", side_effect=OSError("busy")),
    ):
        response = await crud.rename_catgirl("Old", _DummyRequest({"new_name": "New"}))
    assert "incomplete restore" in json.loads(response.body)["error"]
    assert _facts(cm, "Old") == {"note": "history"}
    assert _journal(cm)["step"] == "rolling_back"
    assert _journal(cm)["deferred"]
    (cm.card_faces_dir / "Old.png").write_bytes(b"newer face")
    (source / "newer.txt").write_text("after rollback", encoding="utf-8")
    assert [r["outcome"] for r in recover_pending_character_operations(cm)] == ["rolled_back"]
    assert _facts(cm, "Old") == {"note": "history"}
    assert (cm.card_faces_dir / "Old.png").read_bytes() == b"newer face"
    assert (source / "newer.txt").read_text(encoding="utf-8") == "after rollback"
    assert _journal_dirs(cm) == []


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("round_trip", [False, True])
async def test_deferred_rollback_does_not_undo_a_subsequent_rename(stage, round_trip):
    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Old")
    with (
        patch.object(crud, "rename_character_memory_storage", side_effect=OSError("busy")),
        patch.object(crud, "_restore_snapshot_paths", side_effect=OSError("still busy")),
    ):
        response = await crud.rename_catgirl("Old", _DummyRequest({"new_name": "New"}))
    assert "memory restore failed" in json.loads(response.body)["error"]
    name = "Third" if round_trip else "New"
    assert (await crud.rename_catgirl("Old", _DummyRequest({"new_name": name})))["success"]
    if round_trip:
        assert (await crud.rename_catgirl(name, _DummyRequest({"new_name": "Old"})))["success"]
        name = "Old"
    (Path(cm.memory_dir) / name / "facts.json").write_text('{"note":"newer"}', encoding="utf-8")
    (cm.card_faces_dir / f"{name}.png").write_bytes(b"newer")
    assert [r["outcome"] for r in recover_pending_character_operations(cm)] == ["abandoned"]
    assert name in _roster_on_disk(cm)["猫娘"]
    assert _facts(cm, name) == {"note": "newer"}
    assert (cm.card_faces_dir / f"{name}.png").read_bytes() == b"newer"
    assert _journal_dirs(cm), "the previous backup is kept for manual recovery"


async def _fail_rename_roster_rollback(stage, *, restore_files, old="Old", new="New"):
    cm, crud = stage.cm, stage.crud
    save = cm.save_characters

    def fail_rollback(characters, **kwargs):
        if kwargs.get("bypass_write_fence"):
            raise OSError("roster busy")
        return save(characters, **kwargs)

    with ExitStack() as stack:
        stack.enter_context(patch.object(crud, "notify_memory_server_reload", AsyncMock(return_value=False)))
        stack.enter_context(patch.object(cm, "save_characters", fail_rollback))
        if not restore_files:
            stack.enter_context(patch.object(crud, "_restore_snapshot_paths", side_effect=OSError("memory busy")))
        response = await crud.rename_catgirl(old, _DummyRequest({"new_name": new}))
    assert "characters restore failed" in json.loads(response.body)["error"]
    assert _journal(cm)["roster_restored"] is False
    assert new in _roster_on_disk(cm)["猫娘"]


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("asset", ["memory", "face", "metadata", "unchanged"])
async def test_case_only_pending_rollback_checks_active_spelling(stage, asset):
    cm = stage.cm
    _add_character(cm, "YUI")
    memory = Path(cm.memory_dir)
    if not (memory / "Yui").exists():
        pytest.skip("case-only rename must refer to one entry")
    await _fail_rename_roster_rollback(stage, restore_files=False, old="YUI", new="Yui")
    paths = [item["target"]["path"] for item in _journal(cm)["records"]]
    assert "memory/YUI" in paths and "memory/Yui" not in paths
    if asset == "unchanged":
        assert recover_pending_character_operations(cm)[0]["outcome"] == "rolled_back"
        assert "YUI" in _roster_on_disk(cm)["猫娘"]
        assert "YUI" in os.listdir(memory)
        assert _facts(cm, "YUI") == {"note": "history"}
        return
    target = {
        "memory": memory / "Yui" / "facts.json",
        "face": cm.card_faces_dir / "Yui.png",
        "metadata": cm.card_face_meta_path("Yui"),
    }[asset]
    target.write_bytes(b"x" * len(target.read_bytes()))
    later = target.read_bytes()
    assert recover_pending_character_operations(cm)[0]["outcome"] == "abandoned"
    assert "Yui" in _roster_on_disk(cm)["猫娘"]
    assert target.read_bytes() == later
    assert _journal_dirs(cm)


async def _fail_file_rollback(stage, operation):
    cm, crud = stage.cm, stage.crud
    with (
        patch.object(crud, "notify_memory_server_reload", AsyncMock(return_value=False)),
        patch.object(crud, "_restore_snapshot_paths", side_effect=OSError("memory busy")),
    ):
        if operation == "rename":
            response = await crud.rename_catgirl("Old", _DummyRequest({"new_name": "New"}))
        else:
            response = await crud.delete_catgirl("Old")
    assert "memory restore failed" in json.loads(response.body)["error"]
    assert "Old" in _roster_on_disk(cm)["猫娘"]


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["rename", "delete"])
async def test_writes_at_unfence_are_not_part_of_pending_snapshot(stage, operation):
    from utils.character_memory import is_character_write_fenced

    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Keep")
    _add_character(cm, "Old")
    later = Path(cm.memory_dir) / "Old" / "later.json"
    unfence = crud.unfence_character_runtime_writes

    def resume_writer(*names):
        unfence(*names)
        if "Old" in names and not is_character_write_fenced("Old"):
            later.parent.mkdir(exist_ok=True)
            later.write_bytes(b"new decision")

    with patch.object(crud, "unfence_character_runtime_writes", resume_writer):
        await _fail_file_rollback(stage, operation)
    assert later.is_file()
    assert recover_pending_character_operations(cm)[0]["outcome"] == "abandoned"
    assert later.read_bytes() == b"new decision"


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("changed", [False, True])
async def test_retry_after_publication_before_progress_write(stage, changed):
    cm = stage.cm
    _add_character(cm, "Old")
    await _fail_file_rollback(stage, "rename")
    restore = journal_module.restore_character_path
    card = cm.card_faces_dir / "Old.png"

    def publish_and_die(target, backup, **kwargs):
        restore(target, backup, **kwargs)
        if target == card:
            raise _ProcessKilled()

    with patch.object(journal_module, "restore_character_path", publish_and_die), pytest.raises(_ProcessKilled):
        recover_pending_character_operations(cm)
    assert card.read_bytes() == b"face-of-Old"
    assert (Path(cm.memory_dir) / "New").exists()
    if changed:
        card.write_bytes(b"face-edited")
        assert recover_pending_character_operations(cm)[0]["outcome"] == "abandoned"
        assert card.read_bytes() == b"face-edited"
    else:
        assert recover_pending_character_operations(cm)[0]["outcome"] == "rolled_back"
        assert not (Path(cm.memory_dir) / "New").exists()
        assert _facts(cm, "Old") == {"note": "history"}


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["rename", "delete"])
@pytest.mark.parametrize("asset", ["memory", "face", "empty"])
async def test_pending_rollback_checks_writes_after_roster_returns(stage, operation, asset):
    cm = stage.cm
    _add_character(cm, "Keep")
    _add_character(cm, "Old")
    await _fail_file_rollback(stage, operation)
    old = Path(cm.memory_dir) / "Old"
    assert not old.exists()
    if asset in ("empty", "memory"):
        old.mkdir()
    if asset == "empty":
        assert recover_pending_character_operations(cm)[0]["outcome"] == "rolled_back"
        assert _facts(cm, "Old") == {"note": "history"}
        return
    target = old / "facts.json" if asset == "memory" else cm.card_faces_dir / "Old.png"
    target.write_bytes(b"saved after rollback")
    assert recover_pending_character_operations(cm)[0]["outcome"] == "abandoned"
    assert "Old" in _roster_on_disk(cm)["猫娘"]
    assert target.read_bytes() == b"saved after rollback"
    assert _journal_dirs(cm)


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("later", ["none", "edit", "round_trip", "memory", "face"])
async def test_failed_roster_restore_checks_the_rename_that_was_saved(stage, later):
    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Old")
    await _fail_rename_roster_rollback(stage, restore_files=later in ("memory", "face"))
    if later in ("memory", "face"):
        new_path = (Path(cm.memory_dir) / "New" / "facts.json" if later == "memory"
                    else cm.card_faces_dir / "New.png")
        new_path.parent.mkdir(parents=True, exist_ok=True)
        new_path.write_bytes(b"saved under New")
        assert recover_pending_character_operations(cm)[0]["outcome"] == "abandoned"
        assert "New" in _roster_on_disk(cm)["猫娘"]
        assert new_path.read_bytes() == b"saved under New"
        assert _journal_dirs(cm)
        return
    if later != "round_trip":
        if later == "edit":
            with patch.object(crud, "_refresh_catgirl_context_after_profile_change", AsyncMock(
                return_value={"session_restarted": False},
            )):
                await crud.update_catgirl("New", _DummyRequest({"昵称": "edited"}))
            assert _roster_on_disk(cm)["猫娘"]["New"]["昵称"] == "edited"
        assert recover_pending_character_operations(cm)[0]["outcome"] == "rolled_back"
        restored = _roster_on_disk(cm)["猫娘"]["Old"]
        assert restored["昵称"] == ("edited" if later == "edit" else "Old")
        assert "rename_events" not in restored["_reserved"].get("ai_context", {})
        assert _facts(cm, "Old") == {"note": "history"}
        return

    for source, target in [("New", "Third"), ("Third", "New")]:
        assert (await crud.rename_catgirl(source, _DummyRequest({"new_name": target})))["success"]
    (Path(cm.memory_dir) / "New" / "facts.json").write_text('{"note":"newer"}', encoding="utf-8")
    (cm.card_faces_dir / "New.png").write_bytes(b"newer")
    assert recover_pending_character_operations(cm)[0]["outcome"] == "abandoned"
    assert "New" in _roster_on_disk(cm)["猫娘"]
    assert _facts(cm, "New") == {"note": "newer"}
    assert (cm.card_faces_dir / "New.png").read_bytes() == b"newer"
    assert _journal_dirs(cm)


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("changed", [False, True])
async def test_published_merge_target_checks_later_writes_before_roster_rollback(stage, changed):
    cm = stage.cm
    _add_character(cm, "Old")
    new = Path(cm.memory_dir) / "New"
    new.mkdir()
    note = new / "extra.txt"
    note.write_bytes(b"prior")
    await _fail_rename_roster_rollback(stage, restore_files=True)
    record = next(item for item in _journal(cm)["records"] if item["target"]["path"] == "memory/New")
    assert record["published"] and record["backup"]
    if changed:
        note.write_bytes(b"later")  # same size
    report, = recover_pending_character_operations(cm)
    assert report["outcome"] == ("abandoned" if changed else "rolled_back")
    assert ("New" if changed else "Old") in _roster_on_disk(cm)["猫娘"]
    assert note.read_bytes() == (b"later" if changed else b"prior")
    assert bool(_journal_dirs(cm)) == changed


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["delete", "rename"])
@pytest.mark.parametrize("persistent", [False, True])
async def test_busy_rollback_journal_does_not_block_live_restore(stage, operation, persistent):
    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Old")
    _add_character(cm, "Keep")
    write = journal_module._write_journal
    failures = 0
    busy = False

    async def fail_reload(**_kwargs):
        nonlocal busy
        busy = True
        return False

    def fail_write(directory, payload):
        nonlocal failures
        if busy and (persistent or failures < 2):
            failures += 1
            raise PermissionError("journal busy")
        write(directory, payload)

    with (
        patch.object(crud, "notify_memory_server_reload", fail_reload),
        patch.object(journal_module, "_write_journal", fail_write),
    ):
        if operation == "rename":
            response = await crud.rename_catgirl("Old", _DummyRequest({"new_name": "New"}))
        else:
            response = await crud.delete_catgirl("Old")
    assert failures >= 2
    assert "memory restore failed" not in json.loads(response.body)["error"]
    assert "Old" in _roster_on_disk(cm)["猫娘"]
    assert _facts(cm, "Old") == {"note": "history"}
    assert (cm.card_faces_dir / "Old.png").read_bytes() == b"face-of-Old"
    assert not (Path(cm.memory_dir) / "New").exists()
    (Path(cm.memory_dir) / "Old" / "facts.json").write_bytes(b"later")
    recover_pending_character_operations(cm)
    assert (Path(cm.memory_dir) / "Old" / "facts.json").read_bytes() == b"later"


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("content", ["empty", "persona", "learned", "invalid"])
async def test_startup_only_memory_does_not_block_deferred_rename(stage, content):
    from memory import ensure_character_dir
    from memory.persona import PersonaManager

    cm = stage.cm
    _add_character(cm, "Old")
    await _fail_rename_roster_rollback(stage, restore_files=True)
    new = Path(ensure_character_dir(cm.memory_dir, "New"))
    persona = new / "persona.json"
    if content == "empty":
        (new / "cache").mkdir()
    elif content == "invalid":
        persona.write_bytes(b"broken")
    else:
        data = await PersonaManager().aensure_persona("New")
        if content == "learned":
            data["neko"]["facts"].append({"text": "saved after rename"})
            persona.write_text(json.dumps(data), encoding="utf-8")
        before = persona.read_bytes()
    report, = recover_pending_character_operations(cm)
    if content in ("learned", "invalid"):
        assert report["outcome"] == "abandoned"
        assert "New" in _roster_on_disk(cm)["猫娘"] and persona.exists()
        return
    assert report["outcome"] == "rolled_back"
    assert "Old" in _roster_on_disk(cm)["猫娘"]
    assert _facts(cm, "Old") == {"note": "history"}
    assert not new.exists()
    if content == "persona":
        kept, = (stage.root / BACKUP_ROOT_DIRNAME).glob("set-aside-*/memory/New/persona.json")
        assert kept.read_bytes() == before


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("asset", ["memory", "face"])
async def test_unpublished_new_writes_stay_with_active_name(stage, asset):
    cm = stage.cm
    _add_character(cm, "Old")
    await _fail_rename_roster_rollback(stage, restore_files=False)
    target = Path(cm.memory_dir) / "New" / "facts.json" if asset == "memory" else cm.card_faces_dir / "New.png"
    target.write_bytes(b"x" * len(target.read_bytes()))
    later = target.read_bytes()
    assert recover_pending_character_operations(cm)[0]["outcome"] == "abandoned"
    assert "New" in _roster_on_disk(cm)["猫娘"]
    assert target.read_bytes() == later
    assert _journal_dirs(cm)


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["corrupt", "missing", "busy", "copy_failed"])
async def test_damaged_live_index_does_not_block_deferred_delete(stage, state):
    from services.theater.numeric_v2_store import _read_story_session_slots, _write_story_session_slots

    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Old")
    _add_character(cm, "Keep")
    index = stage.root / "theater" / "numeric_v2" / "story_sessions.json"
    index.parent.mkdir(parents=True, exist_ok=True)
    owner = _roster_on_disk(cm)["猫娘"]["Old"]["_reserved"]["character_id"]
    _write_story_session_slots(index, {"story": {owner: "original", "keep": "another"}})
    save = cm.save_characters

    def fail_roster(data, **kwargs):
        if kwargs.get("bypass_write_fence"):
            raise OSError("roster busy")
        return save(data, **kwargs)

    with (
        patch.object(crud, "notify_memory_server_reload", AsyncMock(return_value=False)),
        patch.object(crud, "_restore_snapshot_paths", side_effect=OSError("memory busy")),
        patch.object(cm, "save_characters", fail_roster),
    ):
        await crud.delete_catgirl("Old")
    assert "Old" not in _roster_on_disk(cm)["猫娘"]
    if state == "missing":
        index.unlink(missing_ok=True)
    elif state in ("corrupt", "copy_failed"):
        index.write_bytes(b"broken")
        if state == "copy_failed":
            copy = shutil.copy2

            def busy_copy(source, dest, **kwargs):
                if source == index:
                    raise PermissionError("cannot preserve corrupt index")
                return copy(source, dest, **kwargs)

            with patch.object(shutil, "copy2", busy_copy):
                assert recover_pending_character_operations(cm)[0]["outcome"] == "failed"
            assert index.read_bytes() == b"broken"
    else:
        _write_story_session_slots(index, {"story": {"keep": "newer"}})
        before = index.read_bytes()
        read = Path.read_text

        def busy(path, **kwargs):
            if path == index:
                raise PermissionError("index busy")
            return read(path, **kwargs)

        with patch.object(Path, "read_text", busy):
            assert recover_pending_character_operations(cm)[0]["outcome"] == "failed"
        assert index.read_bytes() == before
    assert recover_pending_character_operations(cm)[0]["outcome"] == "rolled_back"
    assert "Old" in _roster_on_disk(cm)["猫娘"]
    expected = {owner: "original"}
    if state == "busy":
        expected["keep"] = "newer"
    assert _read_story_session_slots(index) == {"story": expected}
    if state in ("corrupt", "copy_failed"):
        kept, = (stage.root / BACKUP_ROOT_DIRNAME).glob("set-aside-*/theater/numeric_v2/story_sessions.json")
        assert kept.read_bytes() == b"broken"


@pytest.mark.unit
def test_failed_publish_and_put_back_keep_rescue_copy_after_retry(tmp_path):
    cm, journal, root = _interrupted_rename(tmp_path)
    live = root / "memory" / "Old"
    live.mkdir()
    (live / "facts.json").write_bytes(b"unique live copy")
    rename = os.rename

    def fail_both(src, dst):
        if Path(dst) == live:
            raise PermissionError("busy")
        rename(src, dst)

    with patch.object(os, "rename", fail_both):
        assert recover_pending_character_operations(cm)[0]["outcome"] == "failed"
    assert not live.exists()
    assert recover_pending_character_operations(cm)[0]["outcome"] == "rolled_back"
    assert (live / "facts.json").read_bytes() == b"old"
    saved, = journal.path.parent.glob("set-aside-*/memory/Old/facts.json")
    assert saved.read_bytes() == b"unique live copy"


@pytest.mark.unit
def test_cross_device_discard_does_not_delay_launch(tmp_path):
    cm, journal, root = _interrupted_rename(tmp_path)
    rename = os.rename

    def cross_device(src, dst):
        if Path(src) == root / "memory" / "New" and journal.path in Path(dst).parents:
            raise OSError(errno.EXDEV, "cross volume")
        rename(src, dst)

    with patch.object(os, "rename", cross_device):
        assert recover_pending_character_operations(cm)[0]["outcome"] == "rolled_back"
    assert not (root / "memory" / "New").exists()
    assert (root / "memory" / "Old" / "facts.json").read_bytes() == b"old"


@pytest.mark.unit
@pytest.mark.skipif(os.name != "nt", reason="Windows read-only attribute prevents unlink")
def test_read_only_scratch_cleanup(tmp_path):
    cm, journal, root = _interrupted_rename(tmp_path)
    live = root / "memory" / "Old"
    live.mkdir()
    (live / "old.txt").write_bytes(b"old")
    (live / "old.txt").chmod(stat.S_IREAD)
    assert recover_pending_character_operations(cm)[0]["outcome"] == "rolled_back"
    assert not journal.path.exists()
    assert not list(live.parent.glob(".neko_restore_*"))


async def _start_character_story(stage):
    from services.theater.numeric_v2_registry import NumericV2PackageRegistry
    from services.theater.numeric_v2_runtime import NumericV2Engine, NumericV2Runtime
    from tests.unit.test_theater_numeric_v2_contract import numeric_v2_story

    cm = stage.cm
    _add_character(cm, "Keep")
    _add_character(cm, "Old")
    owner = cm.load_characters()["猫娘"]["Old"]["_reserved"]["character_id"]
    story = numeric_v2_story()
    registry = NumericV2PackageRegistry(stage.root / "theater" / "numeric_v2" / "packages")
    registry.import_package(story)
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(story), stage.root / "theater")
    session_id = "pending_rollback"
    binding = {
        "character_id": owner, "catgirl_id": f"catgirl:{owner}", "catgirl_name": "Old",
        "player_address": "player", "profile_revision": "characters:test", "profile_hash": "sha256:test",
    }
    opening = {
        "narration": "Opening", "dialogue": [{"speaker_id": "active_catgirl", "text": "Hi"}],
        "suggested_inputs": [],
    }
    original = await runtime.start_session(session_id=session_id, catgirl_binding=binding, opening_performance=opening)
    return registry, runtime, original, binding, opening


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["rename", "delete"])
@pytest.mark.parametrize("reinstall", [False, True])
async def test_story_deleted_after_failed_character_rollback_stays_deleted(stage, operation, reinstall):
    from services.theater.numeric_v2_maintenance import delete_numeric_v2_story_transactionally
    from services.theater.numeric_v2_store import _read_story_session_slots
    from tests.unit.test_theater_numeric_v2_contract import numeric_v2_story

    registry, runtime, original, _, _ = await _start_character_story(stage)
    story_id = original.session.story_package_id
    session_id = original.session.session_id
    index = registry.root.parent / "story_sessions.json"
    await _fail_file_rollback(stage, operation)
    # A failed delete can already have removed the session before deferral.
    deleted = await delete_numeric_v2_story_transactionally(stage.root / "theater", registry, story_id)
    assert deleted == (1 if operation == "rename" else 0)
    assert await runtime.restore_session(session_id) is None
    assert story_id not in _read_story_session_slots(index)
    if reinstall:
        registry.import_package(numeric_v2_story())
    result = recover_pending_character_operations(stage.cm)
    assert await runtime.restore_session(session_id) is None
    assert story_id not in _read_story_session_slots(index)
    assert result[0]["outcome"] == "abandoned"
    assert _facts(stage.cm, "Old") == {"note": "history"}
    assert (stage.cm.card_faces_dir / "Old.png").read_bytes() == b"face-of-Old"
    assert "Old" in _roster_on_disk(stage.cm)["猫娘"]
    assert _journal_dirs(stage.cm)


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("later", ["none", "delete", "forget"])
@pytest.mark.parametrize("kind", [
    "public_archive", "end_receipt", "staged_archive", "quarantined_session", "quarantined_archive",
    "damaged_session", "damaged_archive",
])
async def test_pending_cold_archive_after_session_and_index_restored(stage, later, kind):
    from services.theater.numeric_v2_archive import NumericV2ArchiveStore, quarantined_file_name
    from services.theater.numeric_v2_maintenance import delete_numeric_v2_story_transactionally

    registry, runtime, original, binding, _ = await _start_character_story(stage)
    theater = stage.root / "theater"
    store = NumericV2ArchiveStore(theater)
    story_id, owner = original.session.story_package_id, binding["character_id"]
    if later == "none":
        # The first startup can put the character's own earlier marker
        # back before it manages to publish the remaining archive.
        store.record_forget_marker(story_id, owner, "prior")
    if kind in ("quarantined_session", "damaged_session"):
        source = runtime.store._path(original.session.session_id)
        archive = store.session_quarantine_root / quarantined_file_name("duplicate", source.name)
        archive.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, archive)
    elif kind in ("public_archive", "quarantined_archive", "damaged_archive"):
        store.write_public_archive(title="Opening", session=original.session, ending=None)
        archive = store._public_archive_path(original.session.session_id)
        if kind != "public_archive":
            store.public_archive_quarantine_root.mkdir(parents=True, exist_ok=True)
            archive = archive.rename(
                store.public_archive_quarantine_root / quarantined_file_name("invalid", archive.name)
            )
    else:
        receipt = store.create_or_get(original.session)
        archive = store._receipt_path(receipt["receipt_id"])
        if kind == "staged_archive":
            store.stage_public_archive(receipt=receipt, title="Opening", session=original.session, ending=None)
            archive = store._staged_archive_path(receipt["receipt_id"])
    if kind.startswith("damaged_"):
        archive.write_bytes(b"{broken")
    before = archive.read_bytes()
    await _fail_file_rollback(stage, "delete")
    restore = journal_module.restore_character_path

    def archive_busy(target, backup, **kwargs):
        if target == archive:
            raise PermissionError("archive busy")
        restore(target, backup, **kwargs)

    with patch.object(journal_module, "restore_character_path", archive_busy):
        assert recover_pending_character_operations(stage.cm)[0]["outcome"] == "failed"
    assert not archive.exists()
    assert await runtime.restore_session(original.session.session_id) == original
    pending = [item for item in _journal(stage.cm)["records"] if item["backup"] and not item.get("done")]
    assert [Path(item["target"]["path"]).name for item in pending] == [archive.name]
    if later == "none":
        assert store.forget_marker(story_id, owner) == "prior"
        store.record_forget_marker(story_id, "other", "different character")
        assert recover_pending_character_operations(stage.cm)[0]["outcome"] == "rolled_back"
        assert archive.read_bytes() == before
    else:
        if later == "delete":
            await delete_numeric_v2_story_transactionally(theater, registry, story_id)
        else:
            pending = store.prepare_forget(
                story_id=story_id, character_id=owner, legacy_catgirl_name="Old", session=original.session,
            )
            store.record_forget_marker(story_id, owner, "later")
            store.delete_forget_files(pending)
            store.complete_forget(story_id, owner)
        assert recover_pending_character_operations(stage.cm)[0]["outcome"] == "abandoned"
        assert not archive.exists()
        assert _journal_dirs(stage.cm)
        if later == "forget":
            assert store.forget_marker(story_id, owner) == "later"


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["session", "archive"])
@pytest.mark.parametrize("association", [
    "unknown", "linked", "legacy", "wrong_character", "wrong_story", "owner_wrong_story", "filename_wrong_story",
])
async def test_quarantine_story_alone_cannot_prove_ownership(stage, kind, association):
    from services.theater.numeric_v2_archive import NumericV2ArchiveStore, quarantined_file_name

    _, _, original, owner, _ = await _start_character_story(stage)
    store = NumericV2ArchiveStore(stage.root / "theater")
    other = _roster_on_disk(stage.cm)["猫娘"]["Keep"]["_reserved"]["character_id"]
    story = original.session.story_package_id
    story_id = "unrelated" if association.endswith("wrong_story") else story
    session_id = "unknown" if association in ("unknown", "legacy") else original.session.session_id
    binding = {"character_id": other} if association == "wrong_character" else {}
    filename = "unknown.json"
    if association == "legacy":
        binding = {"catgirl_name": "Old"}
    elif association in ("owner_wrong_story", "filename_wrong_story"):
        binding = {"character_id": owner["character_id"]}
        if association == "filename_wrong_story":
            filename = f"{session_id}.json" if kind == "session" else store._public_archive_path(session_id).name
            session_id = ""
    if kind == "session":
        root = store.session_quarantine_root
        payload = {"session": {
            "session_id": session_id, "story_package_id": story_id, "catgirl_binding": binding,
        }}
    else:
        root = store.public_archive_quarantine_root
        payload = {"session_id": session_id, "story_id": story_id, **binding}
    root.mkdir(parents=True, exist_ok=True)
    archive = root / quarantined_file_name("invalid", filename)
    data = json.dumps(payload).encode()
    archive.write_bytes(data)
    await _fail_file_rollback(stage, "delete")
    assert not archive.exists()
    store.record_forget_marker(story, other, "later")
    result = recover_pending_character_operations(stage.cm)[0]["outcome"]
    if association in ("linked", "legacy"):
        assert result == "rolled_back"
        assert archive.read_bytes() == data
    else:
        assert result == "abandoned"
        assert not archive.exists()
        directory, = _journal_dirs(stage.cm)
        assert next(directory.rglob(archive.name)).read_bytes() == data


@pytest.mark.unit
@pytest.mark.asyncio
async def test_unattributable_quarantine_keeps_backup_for_manual_recovery(stage):
    from services.theater.numeric_v2_archive import NumericV2ArchiveStore, quarantined_file_name

    _, runtime, original, _, _ = await _start_character_story(stage)
    store = NumericV2ArchiveStore(stage.root / "theater")
    unknown = store.session_quarantine_root / quarantined_file_name("invalid", "unknown.json")
    unknown.parent.mkdir(parents=True, exist_ok=True)
    unknown.write_bytes(b"{broken")
    await _fail_file_rollback(stage, "delete")
    assert recover_pending_character_operations(stage.cm)[0]["outcome"] == "abandoned"
    assert _facts(stage.cm, "Old") == {"note": "history"}
    assert (stage.cm.card_faces_dir / "Old.png").read_bytes() == b"face-of-Old"
    assert await runtime.restore_session(original.session.session_id) is None
    index = stage.root / "theater" / "numeric_v2" / "story_sessions.json"
    assert original.session.story_package_id not in json.loads(index.read_text(encoding="utf-8"))["stories"]
    assert not unknown.exists()
    directory, = _journal_dirs(stage.cm)
    assert next(directory.rglob(unknown.name)).read_bytes() == b"{broken"


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["missing_backup", "busy_memory", "new_memory"])
async def test_theater_conflict_preserves_independent_memory_guards(stage, change):
    from services.theater.numeric_v2_maintenance import delete_numeric_v2_story_transactionally

    registry, runtime, original, _, _ = await _start_character_story(stage)
    cm = stage.cm
    session = runtime.store._path(original.session.session_id)
    memory = Path(cm.memory_dir) / "Old"
    await _fail_file_rollback(stage, "delete")
    if change == "missing_backup":
        directory, = _journal_dirs(cm)
        next(directory.rglob(session.name)).unlink()
    else:
        await delete_numeric_v2_story_transactionally(stage.root / "theater", registry, original.session.story_package_id)
    if change == "busy_memory":
        restore = journal_module.restore_character_path

        def locked(target, backup, **kwargs):
            if target == memory:
                raise PermissionError("memory busy")
            return restore(target, backup, **kwargs)

        with patch.object(journal_module, "restore_character_path", locked):
            assert recover_pending_character_operations(cm)[0]["outcome"] == "failed"
        assert _journal(cm)["theater_conflict"]
    if change == "new_memory":
        memory.mkdir(parents=True, exist_ok=True)
        (memory / "facts.json").write_text('{"note":"later"}', encoding="utf-8")
    assert recover_pending_character_operations(cm)[0]["outcome"] == "abandoned"
    assert _facts(cm, "Old") == {"note": "later" if change == "new_memory" else "history"}
    assert not session.exists()
    assert _journal_dirs(cm)


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    "none", "source", "before_handover", "after_handover", "edited_copy", "missing_proof", "retry", "retry_reinstall",
    "other_busy", "this_busy",
])
async def test_carried_story_package_keeps_deletion_guard(stage, tmp_path, change, capsys):
    from launcher_core import runtime as launcher
    from services.theater.numeric_v2_maintenance import delete_numeric_v2_story_transactionally
    from services.theater.numeric_v2_registry import NumericV2PackageRegistry
    from tests.unit.test_theater_numeric_v2_contract import numeric_v2_story
    from utils.storage.migration import (
        create_pending_storage_migration,
        metadata_fingerprint,
        run_pending_storage_migration,
    )

    registry, _, original, _, _ = await _start_character_story(stage)
    await _fail_file_rollback(stage, "delete")
    story_id = original.session.story_package_id

    async def replace_package(root):
        packages = NumericV2PackageRegistry(root / "theater" / "numeric_v2" / "packages")
        await delete_numeric_v2_story_transactionally(root / "theater", packages, story_id)
        packages.import_package(numeric_v2_story())

    source = registry.package_path(story_id)
    if change == "source":
        old_stat = source.stat()
        await replace_package(stage.root)
        os.utime(source, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
    moved = tmp_path / "moved" / stage.root.name
    create_pending_storage_migration(stage.cm, source_root=stage.root, target_root=moved, selection_source="recommended")
    if change in ("other_busy", "this_busy"):
        other = source.with_name("other.json")
        other.write_bytes(b"{}")
        busy = other if change == "other_busy" else source

        def locked(path):
            if path == moved / busy.relative_to(stage.root):
                raise PermissionError("package busy")
            return metadata_fingerprint(path)

        with patch("utils.storage.migration.metadata_fingerprint", locked):
            result = run_pending_storage_migration(stage.cm)
        evidence = result["payload"]["copied_entries"]["theater"]
        assert evidence["story_package_fingerprints_incomplete"]
        assert set(evidence["story_package_fingerprints"]) == {source.name, other.name} - {busy.name}
    else:
        result = run_pending_storage_migration(stage.cm)
    assert result["completed"], result.get("error_code")
    copied = moved / source.relative_to(stage.root)
    assert copied.read_bytes() == source.read_bytes()
    assert copied.stat().st_mtime_ns == source.stat().st_mtime_ns
    assert metadata_fingerprint(copied) != metadata_fingerprint(source)
    if change == "before_handover":
        await replace_package(moved)
    elif change == "edited_copy":
        old_stat = copied.stat()
        copied.write_bytes(copied.read_bytes() + b" ")
        os.utime(copied, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
    if change == "missing_proof":
        result["payload"]["copied_entries"]["theater"].pop("story_package_fingerprints", None)
    if change in ("retry", "retry_reinstall"):
        with patch.object(journal_module, "_stage_marker", side_effect=OSError("journal busy")):
            launcher._carry_character_operation_journals(stage.cm, result)
        assert _journal_dirs(stage.cm)
        if change == "retry_reinstall":
            old_stat = copied.stat()
            await replace_package(moved)
            os.utime(copied, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
            assert copied.read_bytes() == source.read_bytes()
        with patch.object(launcher, "load_storage_migration", return_value=result["payload"]):
            launcher._carry_character_operation_journals(SimpleNamespace(app_docs_dir=moved), {})
    else:
        launcher._carry_character_operation_journals(stage.cm, result)
    assert not _journal_dirs(stage.cm)
    if change in ("other_busy", "this_busy"):
        assert "story package fingerprints" in capsys.readouterr().out
    if change == "after_handover":
        old_stat = copied.stat()
        await replace_package(moved)
        os.utime(copied, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
    cm = _make_config_manager(moved.parent)
    assert Path(cm.app_docs_dir) == moved
    session = copied.parent.parent / "sessions" / f"{original.session.session_id}.json"
    outcome = recover_pending_character_operations(cm)[0]["outcome"]
    if change in ("none", "retry", "other_busy"):
        assert outcome == "rolled_back"
        assert session.is_file()
        assert _facts(cm, "Old") == {"note": "history"}
        assert (cm.card_faces_dir / "Old.png").read_bytes() == b"face-of-Old"
    else:
        assert outcome == "abandoned"
        assert not session.exists()
        assert _journal_dirs(cm)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_pending_index_does_not_recreate_deleted_slot_for_already_restored_session(stage):
    from services.theater.numeric_v2_maintenance import delete_numeric_v2_story_transactionally
    from services.theater.numeric_v2_store import _read_story_session_slots

    registry, runtime, original, _, _ = await _start_character_story(stage)
    story_id = original.session.story_package_id
    session_id = original.session.session_id
    index = registry.root.parent / "story_sessions.json"
    restore = CharacterOperationJournal.restore_path

    def stop_at_index(journal, target, backup):
        if target == index:
            raise OSError("index busy")
        restore(journal, target, backup)

    with (
        patch.object(stage.crud, "notify_memory_server_reload", AsyncMock(return_value=False)),
        patch.object(CharacterOperationJournal, "restore_path", stop_at_index),
    ):
        response = await stage.crud.delete_catgirl("Old")
    assert "index busy" in json.loads(response.body)["error"]
    assert await runtime.restore_session(session_id) == original
    assert story_id not in _read_story_session_slots(index)
    assert await delete_numeric_v2_story_transactionally(stage.root / "theater", registry, story_id) == 1
    assert recover_pending_character_operations(stage.cm)[0]["outcome"] == "abandoned"
    assert story_id not in _read_story_session_slots(index)
    assert await runtime.restore_session(session_id) is None


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(("operation", "active_name"), [("rename", "Old"), ("rename", "New"), ("delete", "Old")])
@pytest.mark.parametrize("forget", [True, False])
async def test_pending_rollback_protects_theater_session_progress(stage, operation, active_name, forget):
    cm = stage.cm
    _, runtime, original, binding, opening = await _start_character_story(stage)
    session_id = original.session.session_id
    if active_name == "New":
        await _fail_rename_roster_rollback(stage, restore_files=False)
    else:
        await _fail_file_rollback(stage, operation)
    if forget:
        if operation == "delete":
            assert await runtime.restore_session(session_id) is None
            await runtime.start_session(session_id=session_id, catgirl_binding=binding, opening_performance=opening)
        updated = await runtime.forget_history_through_current_revision(session_id)
        assert updated.session.forgotten_through_revision > original.session.forgotten_through_revision
        assert recover_pending_character_operations(cm)[0]["outcome"] == "abandoned"
        assert "Old" in _roster_on_disk(cm)["猫娘"]
        assert _facts(cm, "Old") == {"note": "history"}
        assert (cm.card_faces_dir / "Old.png").read_bytes() == b"face-of-Old"
        assert await runtime.restore_session(session_id) == updated
    else:
        assert recover_pending_character_operations(cm)[0]["outcome"] == "rolled_back"
        assert "Old" in _roster_on_disk(cm)["猫娘"]
        assert await runtime.restore_session(session_id) == original


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("operation, active_name", [("rename", "Old"), ("rename", "New"), ("delete", "Old")])
@pytest.mark.parametrize("failure", ["locked", "archive", "snapshot", "persistent"])
async def test_theater_read_failure_does_not_delay_character_restore(stage, operation, active_name, failure):
    from services.theater.numeric_v2_archive import NumericV2ArchiveError
    from utils.storage import migration

    cm = stage.cm
    _, runtime, original, _, _ = await _start_character_story(stage)
    if active_name == "New":
        await _fail_rename_roster_rollback(stage, restore_files=False)
    else:
        await _fail_file_rollback(stage, operation)

    snapshot = migration.snapshot_runtime_entry

    def busy_session(path):
        if path.parent.name == "sessions":
            if failure == "snapshot":
                raise migration.StorageMigrationError("snapshot_failed", "busy session")
            if failure == "archive":
                raise NumericV2ArchiveError("busy archive")
            raise PermissionError("busy session")
        return snapshot(path)

    face = cm.card_faces_dir / "Old.png"
    with patch.object(migration, "snapshot_runtime_entry", busy_session):
        assert recover_pending_character_operations(cm)[0]["outcome"] == "failed"
        assert "theater_conflict" not in _journal(cm)
        assert "Old" in _roster_on_disk(cm)["猫娘"]
        assert _facts(cm, "Old") == {"note": "history"}
        assert face.read_bytes() == b"face-of-Old"
        (Path(cm.memory_dir) / "Old" / "facts.json").write_text('{"note":"later"}', encoding="utf-8")
        face.write_bytes(b"new face")
        if failure == "persistent":
            for _ in range(MAX_RECOVERY_ATTEMPTS - 1):
                recover_pending_character_operations(cm)

    if failure == "persistent":
        assert recover_pending_character_operations(cm)[0]["outcome"] == "abandoned"
        assert _journal(cm)["recovery_attempts"] == MAX_RECOVERY_ATTEMPTS
        (directory,) = _journal_dirs(cm)
        pending = [item for item in _journal(cm)["records"] if item["backup"] and not item.get("done")]
        assert any(Path(item["target"]["path"]).parent.name == "sessions" for item in pending)
        assert all((directory / item["backup"]).exists() for item in pending)
    else:
        assert recover_pending_character_operations(cm)[0]["outcome"] == "rolled_back"
        assert await runtime.restore_session(original.session.session_id) == original
    assert _facts(cm, "Old") == {"note": "later"}
    assert face.read_bytes() == b"new face"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_changed_new_name_memory_still_takes_priority_over_theater_conflict(stage):
    _, runtime, original, _, _ = await _start_character_story(stage)
    await _fail_rename_roster_rollback(stage, restore_files=False)
    updated = await runtime.forget_history_through_current_revision(original.session.session_id)
    facts = Path(stage.cm.memory_dir) / "New" / "facts.json"
    facts.write_text('{"note":"later"}', encoding="utf-8")
    assert recover_pending_character_operations(stage.cm)[0]["outcome"] == "abandoned"
    assert "New" in _roster_on_disk(stage.cm)["猫娘"]
    assert _facts(stage.cm, "New") == {"note": "later"}
    assert await runtime.restore_session(original.session.session_id) == updated


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("published", [False, True])
async def test_deferred_rename_keeps_shared_index_and_rescues_unchanged_memory(stage, published):
    from services.theater.numeric_v2_store import _write_story_session_slots

    cm = stage.cm
    _add_character(cm, "Old")
    index = stage.root / "theater" / "numeric_v2" / "story_sessions.json"
    assert not index.exists()
    await _fail_rename_roster_rollback(stage, restore_files=published)
    new = Path(cm.memory_dir) / "New"
    index.parent.mkdir(parents=True, exist_ok=True)
    _write_story_session_slots(index, {"story": {"other": "another-session"}})
    active = index.read_bytes()
    assert recover_pending_character_operations(cm)[0]["outcome"] == "rolled_back"
    assert "Old" in _roster_on_disk(cm)["猫娘"]
    assert _facts(cm, "Old") == {"note": "history"}
    assert not new.exists()
    assert index.read_bytes() == active
    if not published:
        kept, = (stage.root / BACKUP_ROOT_DIRNAME).glob("set-aside-*/memory/New/facts.json")
        assert json.loads(kept.read_text(encoding="utf-8")) == {"note": "history"}


@pytest.mark.unit
@pytest.mark.asyncio
async def test_deferred_delete_only_restores_missing_slots_of_this_character(stage):
    from services.theater.numeric_v2_store import _read_story_session_slots, _write_story_session_slots

    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Old")
    _add_character(cm, "Keep")
    owner = _roster_on_disk(cm)["猫娘"]["Old"]["_reserved"]["character_id"]
    index = stage.root / "theater" / "numeric_v2" / "story_sessions.json"
    index.parent.mkdir(parents=True, exist_ok=True)
    _write_story_session_slots(index, {
        "story": {owner: "original", "other": "prior"}, "removed": {"other": "prior"}, "new": {owner: "prior"},
    })
    with (
        patch.object(crud, "notify_memory_server_reload", AsyncMock(return_value=False)),
        patch.object(crud, "_restore_snapshot_paths", side_effect=OSError("memory busy")),
    ):
        response = await crud.delete_catgirl("Old")
    assert "memory restore failed" in json.loads(response.body)["error"]
    assert owner not in _read_story_session_slots(index).get("story", {})
    _write_story_session_slots(index, {"story": {"other": "later"}, "new": {owner: "latest"}})
    assert recover_pending_character_operations(cm)[0]["outcome"] == "rolled_back"
    assert _read_story_session_slots(index) == {
        "story": {owner: "original", "other": "later"}, "new": {owner: "latest"},
    }


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(("killed", "migrate"), [(False, False), (True, False), (False, True)])
async def test_restore_scratch_cleanup_resumes_without_replaying_rollback(stage, tmp_path, killed, migrate):
    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Old")
    live = Path(cm.memory_dir) / "Old"
    if migrate:
        Path(cm.project_memory_dir).mkdir(parents=True, exist_ok=True)
        live = live.rename(Path(cm.project_memory_dir) / "Old")
    remove = shutil.rmtree
    blocked = []

    def busy(path, *args, **kwargs):
        path = Path(path)
        if path.name.startswith(".neko_restore_") and (path / "old" / "facts.json").exists():
            blocked.append(path)
            if killed:
                raise _ProcessKilled
            if not kwargs.get("ignore_errors"):
                raise PermissionError("busy scratch")
            return
        return remove(path, *args, **kwargs)

    with (
        patch.object(crud, "rename_character_memory_storage", side_effect=OSError("rename failed")),
        patch.object(shutil, "rmtree", busy),
    ):
        if killed:
            with pytest.raises(_ProcessKilled):
                await crud.rename_catgirl("Old", _DummyRequest({"new_name": "New"}))
        else:
            await crud.rename_catgirl("Old", _DummyRequest({"new_name": "New"}))
    assert blocked[0].parent == live.parent and blocked[0].exists()
    unrelated = live.parent / ".neko_restore_unrelated"
    unrelated.mkdir()
    if not killed:
        (live / "facts.json").write_bytes(b"newer")
    if migrate:
        moved = tmp_path / "moved"
        assert carry_pending_character_operations(stage.root, moved) == 1
        cm = SimpleNamespace(app_docs_dir=moved, memory_dir=moved / "memory", project_memory_dir=cm.project_memory_dir)
    report, = recover_pending_character_operations(cm)
    assert report["outcome"] == ("rolled_back" if killed else "discarded")
    assert not blocked[0].exists()
    assert unrelated.is_dir()
    if not killed:
        assert (live / "facts.json").read_bytes() == b"newer"
    assert not _journal_dirs(cm)


@pytest.mark.unit
@pytest.mark.parametrize("failure", ["write", "rename", "touch", "touch_and_migrate"])
def test_first_defer_write_failure_keeps_live_memory_and_backup(tmp_path, failure):
    cm, journal, root = _interrupted_rename(tmp_path)
    journal.advance("rolling_back")
    old = root / "memory" / "Old"
    backup = journal.path / "00" / "Old"
    shutil.copytree(backup, old)
    touch = Path.touch

    def block_internal_note(path, *args, **kwargs):
        if path.parent == journal.path:
            raise PermissionError("journal directory read-only")
        return touch(path, *args, **kwargs)

    with ExitStack() as stack:
        stack.enter_context(patch.object(journal_module, "_write_journal", side_effect=OSError("no space")))
        if failure != "write":
            stack.enter_context(patch.object(journal_module, "_retire_directory", return_value=journal.path))
        if failure.startswith("touch"):
            stack.enter_context(patch.object(Path, "touch", block_internal_note))
        journal.defer_rollback([{"target": old, "backup": backup, "restored": True}], roster_restored=True)
    (old / "facts.json").write_bytes(b"newer")
    if failure == "touch_and_migrate":
        moved = tmp_path / "moved"
        shutil.copytree(root / "memory", moved / "memory")
        assert carry_pending_character_operations(root, moved) == 1
        cm.app_docs_dir = root = moved
        cm.memory_dir = root / "memory"
        old = cm.memory_dir / "Old"
    recover_pending_character_operations(cm)
    assert (old / "facts.json").read_bytes() == b"newer"
    assert list((root / BACKUP_ROOT_DIRNAME).glob("*/00/Old/facts.json"))


@pytest.mark.unit
@pytest.mark.asyncio
async def test_live_rollback_sync_failure_defers_without_replacing_published_card(stage):
    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Old")
    card = cm.card_faces_dir / "Old.png"
    flush = journal_module._flush_directory
    published = []
    rename = os.rename

    def move(src, dst):
        rename(src, dst)
        if Path(dst) == card and Path(src).name == "new":
            published.append(True)

    def fail_after_publish(path):
        if published and Path(path) == card.parent:
            raise OSError("card parent sync failed")
        flush(path)

    with (
        patch.object(crud, "notify_memory_server_reload", AsyncMock(return_value=False)),
        patch.object(os, "rename", move),
        patch.object(journal_module, "_flush_directory", fail_after_publish),
    ):
        response = await crud.rename_catgirl("Old", _DummyRequest({"new_name": "New"}))
    assert published
    assert "card parent sync failed" in json.loads(response.body)["error"]
    assert _journal(cm)["deferred"]
    card.write_bytes(b"later card")
    assert recover_pending_character_operations(cm)[0]["outcome"] == "rolled_back"
    assert card.read_bytes() == b"later card"


@pytest.mark.unit
@pytest.mark.parametrize("failure", ["flush", "done", "missing"])
def test_deferred_marker_survives_failed_flush_and_missing_fallback_note(tmp_path, failure):
    cm, journal, root = _interrupted_rename(tmp_path)
    journal.advance("rolling_back")
    old_dir = root / "memory" / "Old"
    new_dir = root / "memory" / "New"
    shutil.copytree(new_dir, old_dir)
    write = journal_module._write_journal

    def fail_done(directory, payload):
        if any(item.get("done") for item in payload["records"]):
            raise OSError("done write failed")
        write(directory, payload)

    with ExitStack() as stack:
        stack.enter_context(patch.object(journal_module, "_leave_deferred_note"))
        if failure != "done":
            stack.enter_context(patch.object(journal_module, "_flush_tree", side_effect=OSError("flush failed")))
        else:
            stack.enter_context(patch.object(journal_module, "_write_journal", fail_done))
        journal.defer_rollback(
            [{"target": old_dir, "backup": journal.path / "00" / "Old", "restored": True}],
            roster_restored=True,
        )
    marker = _read_journal(journal)
    assert marker["deferred"] and marker["roster_restored"]
    assert marker["schema"] != "neko.character-operation.v1", "legacy launchers must skip this retry"
    assert not any(item.get("done") for item in marker["records"])
    (new_dir / "later.txt").write_bytes(b"newer")
    if failure == "missing":
        old_dir.rename(tmp_path / "unpublished")
    else:
        (old_dir / "facts.json").write_bytes(b"new active memory")
    assert recover_pending_character_operations(cm)[0]["outcome"] == "rolled_back"
    expected = b"old" if failure == "missing" else b"new active memory"
    assert (old_dir / "facts.json").read_bytes() == expected
    kept = list((root / BACKUP_ROOT_DIRNAME).glob("set-aside-*/memory/New/later.txt"))
    assert len(kept) == 1 and kept[0].read_bytes() == b"newer"


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("cross_volume, killed", [(False, True), (True, True), (True, False)])
async def test_interrupted_delete_cleans_detached_memory_with_journal(stage, monkeypatch, cross_volume, killed):
    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Keep")
    _add_character(cm, "Gone")
    source = Path(cm.memory_dir) / "Gone"
    remove = shutil.rmtree
    rename = os.rename
    detached = []

    def move(src, dst):
        if cross_volume and Path(src) == source and BACKUP_ROOT_DIRNAME in Path(dst).parts:
            raise OSError(errno.EXDEV, "different volumes")
        return rename(src, dst)

    def stop_after_detach(path, *args, **kwargs):
        if (Path(path) / "old" / "facts.json").exists():
            detached.append(Path(path))
            if not killed:
                raise PermissionError("busy scratch")
            raise _ProcessKilled
        return remove(path, *args, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(os, "rename", move)
        scoped.setattr(shutil, "rmtree", stop_after_detach)
        if killed:
            with pytest.raises(_ProcessKilled):
                await crud.delete_catgirl("Gone")
            assert not source.exists()
        else:
            response = await crud.delete_catgirl("Gone")
            assert "busy scratch" in json.loads(response.body)["error"]
            assert _facts(cm, "Gone") == {"note": "history"}
            (source / "later").write_bytes(b"newer")
    assert detached[0].exists()
    reports = recover_pending_character_operations(cm)
    if killed:
        assert reports[0]["outcome"] == "rolled_back"
    else:
        assert (source / "later").read_bytes() == b"newer"
    assert _facts(cm, "Gone") == {"note": "history"}
    assert not detached[0].exists()
    assert not list(source.parent.glob(".neko_remove_*"))


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["delete", "rename", "merge"])
async def test_cross_volume_cleanup_survives_data_root_change(stage, monkeypatch, tmp_path, operation):
    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Keep")
    _add_character(cm, "Old")
    seed = Path(cm.project_memory_dir) / "Old"
    if operation == "merge":
        seed = seed / "nested"
    else:
        shutil.rmtree(Path(cm.memory_dir) / "Old")
    seed.mkdir(parents=True)
    (seed / "sample").write_bytes(b"seed")
    rename, remove = os.rename, shutil.rmtree
    detached = []

    def across_volumes(src, dst):
        if Path(src) == seed and Path(cm.project_memory_dir) not in Path(dst).parents:
            raise OSError(errno.EXDEV, "different volumes")
        rename(src, dst)

    def refuse_cleanup(path, *args, **kwargs):
        if Path(path).name.startswith(".neko_remove_") and (Path(path) / "old" / "sample").exists():
            detached.append(Path(path))
            raise PermissionError("busy scratch")
        return remove(path, *args, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(os, "rename", across_volumes)
        scoped.setattr(shutil, "rmtree", refuse_cleanup)
        if operation == "delete":
            response = await crud.delete_catgirl("Old")
        else:
            response = await crud.rename_catgirl("Old", _DummyRequest({"new_name": "New"}))
        assert "busy scratch" in json.loads(response.body)["error"]
        assert detached[0].exists()
        assert (seed / "sample").read_bytes() == b"seed"
        assert recover_pending_character_operations(cm)[0]["outcome"] == "failed"
    moved = tmp_path / "moved"
    assert carry_pending_character_operations(stage.root, moved) == 1
    (seed / "sample").write_bytes(b"newer")
    moved_cm = SimpleNamespace(
        app_docs_dir=moved, memory_dir=moved / "memory", project_memory_dir=cm.project_memory_dir,
    )
    assert recover_pending_character_operations(moved_cm)[0]["outcome"] == "discarded"
    assert not detached[0].exists()
    assert (seed / "sample").read_bytes() == b"newer"


@pytest.mark.unit
def test_unjournaled_delete_keeps_interrupted_cleanup_at_retry_path(stage):
    from utils import character_memory

    cm = stage.cm
    _add_character(cm, "Gone")
    source = Path(cm.memory_dir) / "Gone"
    with patch.object(shutil, "rmtree", side_effect=_ProcessKilled()), pytest.raises(_ProcessKilled):
        character_memory.delete_character_memory_storage(cm, "Gone")
    assert (source / "facts.json").is_file()
    assert source in character_memory.delete_character_memory_storage(cm, "Gone")
    assert not source.exists()


@pytest.mark.unit
@pytest.mark.parametrize("busy", [False, True])
def test_cross_volume_memory_move_detaches_source_before_cleanup(tmp_path, monkeypatch, busy):
    from utils.character_memory import _merge_directories

    source, target = tmp_path / "source", tmp_path / "target"
    source.mkdir()
    (source / "facts.json").write_bytes(b"original")
    rename = os.rename

    def cross_volume(src, dst):
        if Path(src) == source:
            if Path(dst) == target:
                raise OSError(errno.EXDEV, "different volumes")
            if busy:
                raise PermissionError("busy")
        rename(src, dst)

    monkeypatch.setattr(os, "rename", cross_volume)
    if busy:
        with pytest.raises(PermissionError, match="busy"):
            _merge_directories(source, target)
        assert (source / "facts.json").read_bytes() == b"original"
    else:
        assert _merge_directories(source, target)
        assert not source.exists()
    assert (target / "facts.json").read_bytes() == b"original"


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(("unchanged", "later_write"), [(True, True), (False, True), (False, False)])
async def test_locked_original_distinguishes_partial_move_from_later_writes(stage, unchanged, later_write):
    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Old")
    source = Path(cm.memory_dir) / "Old"
    facts = source / "facts.json"
    original = facts.read_bytes()
    rename = os.rename

    def block_source(src, dst):
        if Path(src) == source:
            if not unchanged:
                facts.write_bytes(b"x" * len(original))
            raise PermissionError("busy")
        rename(src, dst)

    with patch.object(os, "rename", block_source):
        response = await crud.rename_catgirl("Old", _DummyRequest({"new_name": "New"}))
    assert "memory restore failed" in json.loads(response.body)["error"]
    if later_write:
        facts.write_bytes(b"days of chat")
    report, = recover_pending_character_operations(cm)
    conflict = not unchanged and later_write
    assert report["outcome"] == ("abandoned" if conflict else "rolled_back")
    assert facts.read_bytes() == (b"days of chat" if later_write else original)
    if conflict:
        backup, = _journal_dirs(cm)[0].glob("*/Old/facts.json")
        assert backup.read_bytes() == original


@pytest.mark.unit
@pytest.mark.skipif(os.name != "posix", reason="POSIX cross-parent directory permissions")
@pytest.mark.parametrize("deferred", [False, True])
def test_read_only_character_memory_recovers_at_launch(tmp_path, deferred):
    cm, journal, root = _interrupted_rename(tmp_path)
    old, new = root / "memory" / "Old", root / "memory" / "New"
    backup = journal.path / "00" / "Old"
    backup.chmod(0o555)
    new.chmod(0o555)
    if deferred:
        journal_module._leave_deferred_note(journal.path)
    try:
        assert recover_pending_character_operations(cm)[0]["outcome"] == "rolled_back"
        assert (old / "facts.json").read_bytes() == b"old"
        assert stat.S_IMODE(old.stat().st_mode) == 0o555
        assert not new.exists() and not journal.path.exists()
        if deferred:
            (kept,) = journal.path.parent.glob("set-aside-*/memory/New")
            assert (kept / "facts.json").read_bytes() == b"old"
            assert stat.S_IMODE(kept.stat().st_mode) == 0o555
    finally:
        for path in (old, new, backup, *journal.path.parent.glob("set-aside-*/memory/New")):
            if path.is_dir():
                path.chmod(0o755)


@pytest.mark.unit
@pytest.mark.skipif(os.name != "posix", reason="POSIX cross-parent directory permissions")
@pytest.mark.parametrize("failure", [None, "publish", "mode", "both", "transient"])
def test_read_only_snapshot_preserves_modes_and_returns_displaced_memory(tmp_path, monkeypatch, failure):
    live, backup = tmp_path / "live", tmp_path / "backup"
    for path in (live, backup):
        path.mkdir()
        (path / "facts.json").write_text(path.name, encoding="utf-8")
        path.chmod(0o555)
    rename, chmod = os.rename, os.fchmod
    original = live.stat()
    transient = failure == "transient"

    def move(src, dst):
        # Exercise the retry even for test runners with elevated permissions.
        if not Path(src).stat().st_mode & stat.S_IWUSR:
            raise PermissionError("read only")
        if failure in ("publish", "both") and Path(src).name == "new":
            raise OSError("publish failed")
        return rename(src, dst)

    def restore_mode(fd, mode):
        nonlocal transient
        if transient and mode == 0o555 and live.exists():
            transient = False
            raise OSError("temporary mode failure")
        chmod(fd, mode)
        if mode == 0o555 and not live.exists():
            displaced = os.path.samestat(os.fstat(fd), original)
            if (failure == "mode" and displaced) or (failure == "both" and not displaced):
                raise OSError("mode failed")

    monkeypatch.setattr(os, "rename", move)
    monkeypatch.setattr(os, "fchmod", restore_mode)
    try:
        blocked = failure in ("publish", "both")
        if blocked:
            with pytest.raises(OSError, match="publish failed"):
                journal_module.restore_character_path(live, backup)
        else:
            journal_module.restore_character_path(live, backup)
        assert not transient
        assert (live / "facts.json").read_bytes() == (b"live" if blocked else b"backup")
        assert (backup / "facts.json").read_bytes() == b"backup"
        assert stat.S_IMODE(live.stat().st_mode) == stat.S_IMODE(backup.stat().st_mode) == 0o555
        assert not list(tmp_path.glob(".neko_restore_*"))
    finally:
        for path in (live, backup):
            if path.is_dir():
                path.chmod(0o755)


@pytest.mark.unit
@pytest.mark.skipif(os.name != "posix", reason="POSIX cross-parent directory permissions")
@pytest.mark.parametrize("deferred", [False, True])
def test_mode_error_after_detach_does_not_interrupt_recovery(tmp_path, deferred):
    from utils import file_utils

    cm, journal, root = _interrupted_rename(tmp_path)
    old, new = root / "memory" / "Old", root / "memory" / "New"
    source = old if deferred else new
    if deferred:
        journal_module._leave_deferred_note(journal.path)
        old.mkdir()
        (old / "facts.json").write_bytes(b"later")
    source.chmod(0o555)
    original = source.stat()
    move, chmod = (os.replace if deferred else os.rename), os.fchmod

    def require_write(src, dst):
        if Path(src) == source and not source.stat().st_mode & stat.S_IWUSR:
            raise PermissionError("read only")
        return move(src, dst)

    def fail_restore(fd, mode):
        if mode == 0o555 and os.path.samestat(os.fstat(fd), original):
            assert not source.exists()
            raise OSError(errno.EIO, "mode failed")
        chmod(fd, mode)

    with (
        patch.object(os, "replace" if deferred else "rename", require_write),
        patch.object(os, "fchmod", fail_restore),
        patch.object(file_utils.logger, "warning") as warning,
    ):
        if not deferred:
            journal.remove_memory_directory(new)
            assert not new.exists()
            assert (journal.path / "00" / "Old" / "facts.json").read_bytes() == b"old"
        assert recover_pending_character_operations(cm)[0]["outcome"] == "rolled_back"
        assert warning.called
    assert (old / "facts.json").read_bytes() == b"old"
    if deferred:
        (saved,) = journal.path.parent.glob("set-aside-*/memory/Old/facts.json")
        assert saved.read_bytes() == b"later"


@pytest.mark.unit
def test_publish_retries_a_windows_sharing_violation(tmp_path, monkeypatch):
    live, backup = tmp_path / "live", tmp_path / "backup"
    backup.mkdir()
    (backup / "facts.json").write_bytes(b"history")
    rename = os.rename
    attempts = []

    def busy_once(src, dst):
        if Path(dst) == live:
            attempts.append(src)
            if len(attempts) == 1:
                busy = PermissionError("busy")
                busy.winerror = 32
                raise busy
        rename(src, dst)

    monkeypatch.setattr(os, "rename", busy_once)
    journal_module.restore_character_path(live, backup)
    assert len(attempts) == 2
    assert (live / "facts.json").read_bytes() == b"history"


@pytest.mark.unit
def test_failed_publication_returns_set_aside_memory_to_active_path(tmp_path, monkeypatch):
    cm, journal, root = _interrupted_rename(tmp_path)
    journal_module._leave_deferred_note(journal.path)
    live = root / "memory" / "Old"
    live.mkdir()
    (live / "facts.json").write_bytes(b"current")
    rename = os.rename

    def fail_publish(src, dst):
        if Path(dst) == live and Path(src).name == "new":
            raise PermissionError("busy")
        rename(src, dst)

    monkeypatch.setattr(os, "rename", fail_publish)
    assert recover_pending_character_operations(cm)[0]["outcome"] == "failed"
    assert (live / "facts.json").read_bytes() == b"current"
    assert (journal.path / "00" / "Old" / "facts.json").read_bytes() == b"old"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cancel_during_reload_failure_waits_for_one_rollback(stage):
    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Old")
    entered = asyncio.Event()
    release = asyncio.Event()
    rollback = crud._rollback_character_operation
    calls = []

    async def pause_first(*args, **kwargs):
        calls.append(True)
        if len(calls) == 1:
            entered.set()
            await release.wait()
        return await rollback(*args, **kwargs)

    with (
        patch.object(crud, "notify_memory_server_reload", AsyncMock(return_value=False)),
        patch.object(crud, "_rollback_character_operation", pause_first),
    ):
        task = asyncio.create_task(crud.rename_catgirl("Old", _DummyRequest({"new_name": "New"})))
        await asyncio.wait_for(entered.wait(), timeout=10)
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert len(calls) == 1
    assert _facts(cm, "Old") == {"note": "history"}
    assert not _journal_dirs(cm)


@pytest.mark.unit
@pytest.mark.parametrize("can_note", [True, False])
def test_defer_write_failure_without_published_paths_requires_roster_evidence(tmp_path, can_note):
    cm, journal, root = _interrupted_rename(tmp_path)
    journal.advance("rolling_back")
    with ExitStack() as stack:
        stack.enter_context(patch.object(journal_module, "_write_journal", side_effect=OSError("no space")))
        if not can_note:
            stack.enter_context(patch.object(Path, "touch", side_effect=OSError("cannot create note")))
        journal.defer_rollback([], roster_restored=True)
    reports = recover_pending_character_operations(cm)
    if can_note:
        assert reports[0]["outcome"] == "rolled_back"
        assert (root / "memory" / "Old" / "facts.json").read_bytes() == b"old"
    else:
        assert reports == []
        assert not (root / "memory" / "Old").exists()
        assert list((root / BACKUP_ROOT_DIRNAME).glob("*/00/Old/facts.json"))


@pytest.mark.unit
def test_roster_only_marker_does_not_replace_new_active_memory(tmp_path):
    cm, journal, root = _interrupted_rename(tmp_path)
    journal.advance("rolling_back")
    with patch.object(journal_module, "_write_journal", side_effect=OSError("no space")):
        journal.defer_rollback([], roster_restored=True)
    live = root / "memory" / "Old"
    live.mkdir()
    (live / "facts.json").write_bytes(b"later")
    assert recover_pending_character_operations(cm)[0]["outcome"] == "abandoned"
    assert (live / "facts.json").read_bytes() == b"later"
    assert (journal.path / "00" / "Old" / "facts.json").read_bytes() == b"old"


@pytest.mark.unit
def test_launcher_discard_is_owned_by_journal_even_if_cleanup_is_interrupted(tmp_path):
    cm, journal, root = _interrupted_rename(tmp_path)
    remove = shutil.rmtree
    scratch = []

    def stop_after_move(path, *args, **kwargs):
        if (Path(path) / "old" / "facts.json").exists():
            scratch.append(Path(path))
            raise _ProcessKilled
        return remove(path, *args, **kwargs)

    with patch.object(shutil, "rmtree", stop_after_move), pytest.raises(_ProcessKilled):
        recover_pending_character_operations(cm)
    assert scratch[0].exists()
    assert recover_pending_character_operations(cm)[0]["outcome"] == "rolled_back"
    assert not scratch[0].exists()
    assert (root / "memory" / "Old" / "facts.json").read_bytes() == b"old"


@pytest.mark.unit
@pytest.mark.parametrize("put_back_fails", [False, True])
def test_failed_snapshot_publish_preserves_original_directory(tmp_path, monkeypatch, put_back_fails):
    live, backup = tmp_path / "live", tmp_path / "backup"
    for folder in (live, backup):
        folder.mkdir()
        (folder / "facts.json").write_text(folder.name, encoding="utf-8")
    rename = os.rename

    def block_publish(src, dst):
        if Path(dst) == live and (Path(src) / "facts.json").read_text(encoding="utf-8") == "backup":
            raise PermissionError("publish blocked")
        if Path(dst) == live and put_back_fails:
            raise PermissionError("put back blocked")
        rename(src, dst)

    monkeypatch.setattr(os, "rename", block_publish)
    with pytest.raises(OSError, match="publish blocked") as error:
        journal_module.restore_character_path(live, backup)
    assert (backup / "facts.json").read_text(encoding="utf-8") == "backup"
    if put_back_fails:
        assert "put back blocked" in str(error.value)
        kept, = tmp_path.glob(".neko_restore_*/old/facts.json")
        assert kept.read_text(encoding="utf-8") == "live"
    else:
        assert (live / "facts.json").read_text(encoding="utf-8") == "live"
        assert set(tmp_path.iterdir()) == {live, backup}


@pytest.mark.unit
@pytest.mark.asyncio
async def test_rename_killed_before_roster_write_is_rolled_back_at_launch(stage):
    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Old", memory="three years")

    with _kill_on_save(cm, lambda roster: "New" in roster), pytest.raises(_ProcessKilled):
        await crud.rename_catgirl("Old", _DummyRequest({"new_name": "New"}))

    # What a killed process leaves: the memory already under the new name,
    # the roster still on the old one.
    assert not (Path(cm.memory_dir) / "Old").exists()
    assert _facts(cm, "New") == {"note": "three years"}
    assert "Old" in _roster_on_disk(cm)["猫娘"]
    journal = _journal(cm)
    assert journal["operation"] == OPERATION_RENAME
    assert (journal["old_name"], journal["new_name"], journal["step"]) == ("Old", "New", "memory_renamed")

    reports = recover_pending_character_operations(cm)

    assert [report["outcome"] for report in reports] == ["rolled_back"]
    assert _facts(cm, "Old") == {"note": "three years"}
    assert not (Path(cm.memory_dir) / "New").exists()
    roster = _roster_on_disk(cm)["猫娘"]
    assert "Old" in roster and "New" not in roster
    assert (cm.card_faces_dir / "Old.png").read_bytes() == b"face-of-Old"
    assert not (cm.card_faces_dir / "New.png").exists()
    assert json.loads(cm.card_face_meta_path("Old").read_text(encoding="utf-8")) == {"owner": "Old"}
    assert _journal_dirs(cm) == []
    # A second launch finds nothing left to do.
    assert recover_pending_character_operations(cm) == []


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ("rename", "delete"))
async def test_another_character_under_the_same_name_is_never_touched(stage, operation):
    """The journal waits; meanwhile the name goes to a newly created character."""
    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Old", memory="three years")
    if operation == "rename":
        with _kill_on_save(cm, lambda roster: "New" in roster), pytest.raises(_ProcessKilled):
            await crud.rename_catgirl("Old", _DummyRequest({"new_name": "New"}))
    else:
        with _kill_on_save(cm, lambda roster: "Old" not in roster), pytest.raises(_ProcessKilled):
            await crud.delete_catgirl("Old")
    journaled_id = _journal(cm)["character_id"]

    # Somebody else now carries the name, with memory of her own.
    roster_path = Path(cm.get_runtime_config_path("characters.json"))
    characters = json.loads(roster_path.read_text(encoding="utf-8"))
    newcomer = {"昵称": "Old"}
    ensure_catgirl_character_id(newcomer)
    assert newcomer["_reserved"]["character_id"] != journaled_id
    characters["猫娘"]["Old"] = newcomer
    roster_path.write_text(json.dumps(characters, ensure_ascii=False), encoding="utf-8")
    her_memory = Path(cm.memory_dir) / "Old" / "facts.json"
    her_memory.parent.mkdir(parents=True, exist_ok=True)
    her_memory.write_text(json.dumps({"note": "the newcomer"}), encoding="utf-8")

    reports = recover_pending_character_operations(cm)

    assert [report["outcome"] for report in reports] == ["abandoned"]
    assert _facts(cm, "Old") == {"note": "the newcomer"}
    (directory,) = _journal_dirs(cm)
    assert any(directory.rglob("facts.json")), "the backup of the other character is kept"
    # And it stays that way on later launches.
    assert [report["outcome"] for report in recover_pending_character_operations(cm)] == ["abandoned"]
    assert _facts(cm, "Old") == {"note": "the newcomer"}


@pytest.mark.unit
@pytest.mark.asyncio
async def test_rename_killed_after_roster_write_is_completed_at_launch(stage):
    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Old", memory="three years")

    with (
        patch.object(crud, "update_numeric_v2_character_bindings", AsyncMock(side_effect=_ProcessKilled())),
        pytest.raises(_ProcessKilled),
    ):
        await crud.rename_catgirl("Old", _DummyRequest({"new_name": "New"}))

    assert "New" in _roster_on_disk(cm)["猫娘"]
    assert (cm.card_faces_dir / "Old.png").exists(), "the card had not been moved yet"
    assert _journal(cm)["step"] == "config_saved"

    reports = recover_pending_character_operations(cm)

    assert [report["outcome"] for report in reports] == ["completed"]
    roster = _roster_on_disk(cm)["猫娘"]
    assert "New" in roster and "Old" not in roster
    assert _facts(cm, "New") == {"note": "three years"}
    assert not (Path(cm.memory_dir) / "Old").exists()
    assert (cm.card_faces_dir / "New.png").read_bytes() == b"face-of-Old"
    assert not (cm.card_faces_dir / "Old.png").exists()
    assert json.loads(cm.card_face_meta_path("New").read_text(encoding="utf-8")) == {"owner": "Old"}
    assert not cm.card_face_meta_path("Old").exists()
    assert _journal_dirs(cm) == []


@pytest.mark.unit
@pytest.mark.asyncio
async def test_case_only_rename_killed_after_roster_write_is_completed_at_launch(stage):
    """Where the filesystem ignores case, memory/neko IS memory/Neko after the rename."""
    cm, crud = stage.cm, stage.crud
    _add_character(cm, "neko", memory="three years")

    with (
        patch.object(crud, "update_numeric_v2_character_bindings", AsyncMock(side_effect=_ProcessKilled())),
        pytest.raises(_ProcessKilled),
    ):
        await crud.rename_catgirl("neko", _DummyRequest({"new_name": "Neko"}))
    roster = _roster_on_disk(cm)["猫娘"]
    assert "Neko" in roster and "neko" not in roster
    assert _journal(cm)["step"] == "config_saved"

    reports = recover_pending_character_operations(cm)

    assert [report["outcome"] for report in reports] == ["completed"]
    assert _facts(cm, "Neko") == {"note": "three years"}
    assert "Neko" in [entry.name for entry in Path(cm.memory_dir).iterdir()]
    faces = [entry.name for entry in cm.card_faces_dir.iterdir()]
    assert "Neko.png" in faces and "neko.png" not in faces
    assert "Neko.json" in faces and "neko.json" not in faces
    assert _journal_dirs(cm) == []


@pytest.mark.unit
@pytest.mark.asyncio
async def test_rename_completed_at_launch_rebinds_theater_data(stage):
    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Old")
    (stage.root / "theater" / "numeric_v2").mkdir(parents=True)

    with (
        patch.object(crud, "update_numeric_v2_character_bindings", AsyncMock(side_effect=_ProcessKilled())),
        pytest.raises(_ProcessKilled),
    ):
        await crud.rename_catgirl("Old", _DummyRequest({"new_name": "New"}))
    character_id = _journal(cm)["character_id"]
    assert character_id

    rebind_sessions = AsyncMock(return_value=0)
    with (
        patch("services.theater.numeric_v2_store.update_numeric_v2_character_bindings", rebind_sessions),
        patch(
            "services.theater.numeric_v2_archive.NumericV2ArchiveStore.update_character_binding",
            return_value={},
        ) as rebind_archives,
    ):
        reports = recover_pending_character_operations(cm)

    assert [report["outcome"] for report in reports] == ["completed"]
    kwargs = rebind_sessions.await_args.kwargs
    assert kwargs["character_id"] == character_id
    assert kwargs["legacy_catgirl_name"] == "Old"
    assert kwargs["catgirl_binding"]["catgirl_name"] == "New"
    rebind_archives.assert_called_once_with(
        character_id=character_id, legacy_catgirl_name="Old", catgirl_name="New",
    )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_rename_killed_inside_its_own_rollback_is_rolled_back_at_launch(stage):
    """The roster already says "New", but the process had started undoing the rename."""
    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Before")
    _add_character(cm, "Old", memory="three years")
    _add_character(cm, "After")
    characters = cm.load_characters()
    characters["当前猫娘"] = "Old"
    cm.save_characters(characters, bypass_write_fence=True)
    entry_before = _roster_on_disk(cm)["猫娘"]["Old"]

    with (
        patch.object(crud, "notify_memory_server_reload", AsyncMock(return_value=False)),
        patch.object(crud, "_restore_snapshot_paths", side_effect=_ProcessKilled()),
        pytest.raises(_ProcessKilled),
    ):
        await crud.rename_catgirl("Old", _DummyRequest({"new_name": "New"}))

    on_disk = _roster_on_disk(cm)
    assert "New" in on_disk["猫娘"] and on_disk["当前猫娘"] == "New"
    assert (cm.card_faces_dir / "New.png").exists()
    assert _journal(cm)["step"] == "rolling_back"

    reports = recover_pending_character_operations(cm)

    assert [report["outcome"] for report in reports] == ["rolled_back"]
    on_disk = _roster_on_disk(cm)
    assert on_disk["当前猫娘"] == "Old"
    names = [name for name in on_disk["猫娘"] if name in ("Before", "Old", "After", "New")]
    assert names == ["Before", "Old", "After"], "the entry goes back to its old position"
    assert on_disk["猫娘"]["Old"] == entry_before, "without the rename event the rename had added"
    assert _facts(cm, "Old") == {"note": "three years"}
    assert not (Path(cm.memory_dir) / "New").exists()
    assert (cm.card_faces_dir / "Old.png").read_bytes() == b"face-of-Old"
    assert not (cm.card_faces_dir / "New.png").exists()
    assert _journal_dirs(cm) == []


@pytest.mark.unit
@pytest.mark.asyncio
async def test_rename_rollback_whose_note_never_reached_the_disk_is_still_rolled_back(stage):
    """Memory under neither name while its backup exists: completing the rename would drop the last copy."""
    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Old", memory="three years")
    real_advance = CharacterOperationJournal.advance

    def advance_that_cannot_note_the_rollback(self, step, records=None):
        if step != "rolling_back":
            real_advance(self, step, records)

    def killed_between_clearing_the_new_name_and_restoring_the_old(_records, _restore):
        # The old in-process restore could clear New before putting Old back.
        shutil.rmtree(Path(cm.memory_dir) / "New")
        raise _ProcessKilled

    with (
        patch.object(CharacterOperationJournal, "advance", advance_that_cannot_note_the_rollback),
        patch.object(crud, "notify_memory_server_reload", AsyncMock(return_value=False)),
        patch.object(crud, "_restore_snapshot_paths", killed_between_clearing_the_new_name_and_restoring_the_old),
        pytest.raises(_ProcessKilled),
    ):
        await crud.rename_catgirl("Old", _DummyRequest({"new_name": "New"}))
    assert "New" in _roster_on_disk(cm)["猫娘"]
    assert _journal(cm)["step"] != "rolling_back"
    assert not (Path(cm.memory_dir) / "Old").exists() and not (Path(cm.memory_dir) / "New").exists()

    reports = recover_pending_character_operations(cm)

    assert [report["outcome"] for report in reports] == ["rolled_back"]
    assert _facts(cm, "Old") == {"note": "three years"}
    roster = _roster_on_disk(cm)["猫娘"]
    assert "Old" in roster and "New" not in roster
    assert (cm.card_faces_dir / "Old.png").read_bytes() == b"face-of-Old"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_rollback_after_marker_write_failure_recovers_when_both_directories_exist(stage):
    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Old")
    write = journal_module._write_journal
    restore = crud._restore_snapshot_paths

    def fail_step(directory, payload):
        if payload.get("step") == "rolling_back":
            raise OSError("cannot replace journal")
        write(directory, payload)

    def stop_after_originals(records, restore_path):
        restore([record for record in records if record["backup"] is not None], restore_path)
        raise _ProcessKilled

    with (
        patch.object(journal_module, "_write_journal", fail_step),
        patch.object(crud, "notify_memory_server_reload", AsyncMock(return_value=False)),
        patch.object(crud, "_restore_snapshot_paths", stop_after_originals),
        pytest.raises(_ProcessKilled),
    ):
        await crud.rename_catgirl("Old", _DummyRequest({"new_name": "New"}))
    assert "New" in _roster_on_disk(cm)["猫娘"]
    assert _journal(cm)["step"] != "rolling_back"
    assert _facts(cm, "Old") == _facts(cm, "New")
    assert recover_pending_character_operations(cm)[0]["outcome"] == "rolled_back"
    assert "Old" in _roster_on_disk(cm)["猫娘"]
    assert _facts(cm, "Old") == {"note": "history"}
    assert not (Path(cm.memory_dir) / "New").exists()


# -- delete ---------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("delete_again", [False, True])
async def test_no_tombstone_and_failed_defer_write_preserve_roster_progress(stage, monkeypatch, delete_again):
    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Keep")
    _add_character(cm, "Old")
    monkeypatch.setattr(crud, "is_cloudsave_disabled_due_to_local_state_unavailable", lambda: True)
    write = journal_module._write_journal

    def fail_defer(directory, payload):
        if payload.get("deferred"):
            raise OSError("no space for progress")
        write(directory, payload)

    with (
        patch.object(crud, "notify_memory_server_reload", AsyncMock(return_value=False)),
        patch.object(crud, "_restore_snapshot_paths", side_effect=OSError("files busy")),
        patch.object(journal_module, "_write_journal", fail_defer),
    ):
        response = await crud.delete_catgirl("Old")
    assert "memory restore failed" in json.loads(response.body)["error"]
    assert "Old" in _roster_on_disk(cm)["猫娘"]
    assert not (Path(cm.memory_dir) / "Old").exists()
    assert "roster_restored" not in _journal(cm)
    if delete_again:
        assert (await crud.delete_catgirl("Old"))["success"]
        assert "Old" not in _tombstoned(cm)
        assert recover_pending_character_operations(cm)[0]["outcome"] == "abandoned"
        assert "Old" not in _roster_on_disk(cm)["猫娘"]
        assert not (Path(cm.memory_dir) / "Old").exists()
        assert not (cm.card_faces_dir / "Old.png").exists()
        assert _journal_dirs(cm)
    else:
        assert recover_pending_character_operations(cm)[0]["outcome"] == "rolled_back"
        assert _facts(cm, "Old") == {"note": "history"}
        assert (cm.card_faces_dir / "Old.png").read_bytes() == b"face-of-Old"


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("delete_again", [False, True])
async def test_unknown_roster_without_tombstones_keeps_a_guarded_retry(stage, monkeypatch, delete_again):
    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Keep")
    _add_character(cm, "Old")
    monkeypatch.setattr(crud, "is_cloudsave_disabled_due_to_local_state_unavailable", lambda: True)
    with (
        patch.object(cm, "save_characters", side_effect=OSError("roster busy")),
        patch.object(crud, "_restore_snapshot_paths", side_effect=OSError("files busy")),
        patch.object(journal_module._Recovery, "_read_characters", side_effect=journal_module._Undecidable()),
    ):
        response = await crud.delete_catgirl("Old")
    assert "characters restore failed" in json.loads(response.body)["error"]
    assert _journal(cm)["roster_unknown"]
    assert "Old" in _roster_on_disk(cm)["猫娘"]
    if delete_again:
        assert (await crud.delete_catgirl("Old"))["success"]
        assert recover_pending_character_operations(cm)[0]["outcome"] == "abandoned"
        assert "Old" not in _roster_on_disk(cm)["猫娘"]
        assert not (Path(cm.memory_dir) / "Old").exists()
    else:
        assert recover_pending_character_operations(cm)[0]["outcome"] == "rolled_back"
        assert _facts(cm, "Old") == {"note": "history"}


@pytest.mark.unit
@pytest.mark.asyncio
async def test_local_delete_without_tombstones_cannot_undo_a_later_delete(stage, monkeypatch):
    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Keep")
    _add_character(cm, "Old")
    monkeypatch.setattr(crud, "is_cloudsave_disabled_due_to_local_state_unavailable", lambda: True)
    with patch.object(cm, "save_characters", side_effect=OSError("roster busy")):
        response = await crud.delete_catgirl("Old")
    assert "characters restore failed" in json.loads(response.body)["error"]
    assert "Old" in _roster_on_disk(cm)["猫娘"]
    assert not _journal(cm)["tombstone_captured"]
    assert (await crud.delete_catgirl("Old"))["success"]
    assert "Old" not in _tombstoned(cm)
    assert recover_pending_character_operations(cm)[0]["outcome"] == "abandoned"
    assert "Old" not in _roster_on_disk(cm)["猫娘"]
    assert not (Path(cm.memory_dir) / "Old").exists()


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("new_deletion", [False, True])
async def test_legacy_delete_retry_recognizes_its_own_tombstone(stage, new_deletion):
    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Keep")
    _add_character(cm, "Old")
    with _kill_on_save(cm, lambda roster: "Old" not in roster), pytest.raises(_ProcessKilled):
        await crud.delete_catgirl("Old")
    marker = _journal(cm)
    marker.pop("tombstone_after", None)
    assert marker["schema"] == "neko.character-operation.v1"
    (_journal_dirs(cm)[0] / JOURNAL_FILENAME).write_text(json.dumps(marker), encoding="utf-8")
    with patch.object(journal_module, "restore_character_path", side_effect=OSError("busy")):
        assert recover_pending_character_operations(cm)[0]["outcome"] == "failed"
    if new_deletion:
        state = cm.load_character_tombstones_state()
        state["tombstones"][0]["deleted_at"] = "2030-01-01T00:00:00Z"
        cm.save_character_tombstones_state(state)
        assert recover_pending_character_operations(cm)[0]["outcome"] == "abandoned"
        assert cm.load_character_tombstones_state() == state
    else:
        assert recover_pending_character_operations(cm)[0]["outcome"] == "rolled_back"
        assert _facts(cm, "Old") == {"note": "history"}
        assert (cm.card_faces_dir / "Old.png").read_bytes() == b"face-of-Old"
        assert "Old" not in _tombstoned(cm)


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("later", ["rename", "delete", "delete_after_retry"])
async def test_failed_delete_does_not_recreate_character_after_a_later_operation(stage, later):
    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Keep")
    _add_character(cm, "Old")
    save = cm.save_characters

    def reject_roster(data, **kwargs):
        if later != "delete_after_retry" or kwargs.get("bypass_write_fence"):
            raise OSError("roster busy")
        return save(data, **kwargs)

    with (
        patch.object(cm, "save_characters", reject_roster),
        patch.object(crud, "notify_memory_server_reload", AsyncMock(return_value=False)),
    ):
        response = await crud.delete_catgirl("Old")
    assert "characters restore failed" in json.loads(response.body)["error"]
    assert _journal(cm)["roster_restored"] is False
    if later == "delete_after_retry":
        assert "Old" not in _roster_on_disk(cm)["猫娘"]
        with patch.object(journal_module._Recovery, "_restore_tombstone", side_effect=OSError("busy")):
            assert recover_pending_character_operations(cm)[0]["outcome"] == "failed"
    assert "Old" in _roster_on_disk(cm)["猫娘"]
    if later == "rename":
        assert (await crud.rename_catgirl("Old", _DummyRequest({"new_name": "Third"})))["success"]
    else:
        assert (await crud.delete_catgirl("Old"))["success"]
        assert "Old" in _tombstoned(cm)
    roster = _roster_on_disk(cm)
    tombstones = cm.load_character_tombstones_state()
    assert recover_pending_character_operations(cm)[0]["outcome"] == "abandoned"
    assert _roster_on_disk(cm) == roster
    assert cm.load_character_tombstones_state() == tombstones
    assert not (Path(cm.memory_dir) / "Old").exists()
    assert not (cm.card_faces_dir / "Old.png").exists()
    if later == "rename":
        assert _facts(cm, "Third") == {"note": "history"}


@pytest.mark.unit
@pytest.mark.asyncio
async def test_delete_killed_before_roster_write_is_rolled_back_at_launch(stage):
    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Keep")
    _add_character(cm, "Gone", memory="three years")

    with _kill_on_save(cm, lambda roster: "Gone" not in roster), pytest.raises(_ProcessKilled):
        await crud.delete_catgirl("Gone")

    # What a killed process leaves: memory and card removed, tombstone written,
    # the character still listed.
    assert not (Path(cm.memory_dir) / "Gone").exists()
    assert not (cm.card_faces_dir / "Gone.png").exists()
    assert "Gone" in _tombstoned(cm)
    assert "Gone" in _roster_on_disk(cm)["猫娘"]
    assert _journal(cm)["step"] == "tombstone_saved"

    reports = recover_pending_character_operations(cm)

    assert [report["outcome"] for report in reports] == ["rolled_back"]
    assert _facts(cm, "Gone") == {"note": "three years"}
    assert (cm.card_faces_dir / "Gone.png").read_bytes() == b"face-of-Gone"
    assert json.loads(cm.card_face_meta_path("Gone").read_text(encoding="utf-8")) == {"owner": "Gone"}
    assert "Gone" not in _tombstoned(cm)
    assert "Gone" in _roster_on_disk(cm)["猫娘"]
    assert _facts(cm, "Keep") == {"note": "history"}
    assert _journal_dirs(cm) == []


@pytest.mark.unit
@pytest.mark.asyncio
async def test_delete_killed_right_after_the_card_left_its_place_puts_the_card_back(stage):
    """The card is moved into the backup directory; the marker must already know where to."""
    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Gone", memory="three years")
    real_co_owner = crud._find_card_asset_co_owner_sync

    def killed_on_metadata(config_manager, name, asset_path, *, is_meta, **kwargs):
        if is_meta:
            raise _ProcessKilled
        return real_co_owner(config_manager, name, asset_path, is_meta=is_meta, **kwargs)

    with (
        patch.object(crud, "_find_card_asset_co_owner_sync", killed_on_metadata),
        pytest.raises(_ProcessKilled),
    ):
        await crud.delete_catgirl("Gone")
    assert not (cm.card_faces_dir / "Gone.png").exists()
    assert _journal(cm)["step"] == "memory_deleted"

    reports = recover_pending_character_operations(cm)

    assert [report["outcome"] for report in reports] == ["rolled_back"]
    assert (cm.card_faces_dir / "Gone.png").read_bytes() == b"face-of-Gone"
    assert _facts(cm, "Gone") == {"note": "three years"}
    assert _journal_dirs(cm) == []


@pytest.mark.unit
@pytest.mark.asyncio
async def test_delete_killed_while_copying_the_card_across_filesystems_keeps_the_card(stage):
    """Across filesystems the move is a copy; a half-written copy must never pass for the backup."""
    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Gone")
    face = cm.card_faces_dir / "Gone.png"
    real_replace, real_copy = os.replace, crud._copy_path_to_backup_sync

    def replace_across_filesystems(source, destination, *args, **kwargs):
        if Path(source) == face:
            raise OSError(errno.EXDEV, "cross-device link")
        return real_replace(source, destination, *args, **kwargs)

    def killed_mid_copy(source_path, backup_path):
        if Path(source_path) == face:
            Path(backup_path).write_bytes(b"face-")
            raise _ProcessKilled
        return real_copy(source_path, backup_path)

    with (
        patch.object(crud.os, "replace", replace_across_filesystems),
        patch.object(crud, "_copy_path_to_backup_sync", killed_mid_copy),
        pytest.raises(_ProcessKilled),
    ):
        await crud.delete_catgirl("Gone")
    assert face.read_bytes() == b"face-of-Gone", "the original was not removed yet"

    reports = recover_pending_character_operations(cm)

    assert [report["outcome"] for report in reports] == ["rolled_back"]
    assert face.read_bytes() == b"face-of-Gone"


@pytest.mark.unit
def test_card_copied_across_filesystems_is_on_disk_under_its_backup_name_before_the_original_goes(tmp_path, monkeypatch):
    from main_routers.characters_router import crud

    card = tmp_path / "card_faces" / "Gone.png"
    card.parent.mkdir()
    card.write_bytes(b"face")
    backup_root = tmp_path / "journal"
    backup = backup_root / "late_face" / "Gone.png"
    events = []
    real_replace = os.replace

    def replace(source, destination, *args, **kwargs):
        if Path(source) == card:
            raise OSError(errno.EXDEV, "cross-device link")
        events.append(("rename", Path(source).name, Path(destination).name))
        return real_replace(source, destination, *args, **kwargs)

    def flush(path, **kwargs):
        if fail_on == Path(path).name:
            raise OSError("flush refused")
        events.append(("flush", Path(path).name, card.exists()))

    monkeypatch.setattr(crud.os, "replace", replace)
    monkeypatch.setattr(crud, "_flush_backup_to_disk_sync", flush)
    monkeypatch.setattr(crud, "_find_card_asset_co_owner_sync", lambda *_args, **_kwargs: None)

    fail_on = "Gone.png"
    with pytest.raises(OSError, match="flush refused"):
        crud._unlink_unshared_card_asset_sync(
            SimpleNamespace(), "Gone", card, is_meta=False, backup_root=backup_root, snapshot_records=[],
        )
    assert card.read_bytes() == b"face", "the original stays until its backup is on disk under the final name"

    fail_on = None
    del events[:]
    records = []
    crud._unlink_unshared_card_asset_sync(
        SimpleNamespace(), "Gone", card, is_meta=False, backup_root=backup_root, snapshot_records=records,
    )
    assert events == [
        ("flush", "Gone.png.partial", True),
        ("rename", "Gone.png.partial", "Gone.png"),
        ("flush", "Gone.png", True),
    ]
    assert not card.exists() and backup.read_bytes() == b"face"
    assert records == [{"target": card, "backup": backup}]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_delete_rollback_at_launch_restores_memory_that_appeared_after_the_snapshot(stage):
    """A memory file written between the snapshot and its removal is backed up late."""
    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Gone")
    late_file = Path(cm.memory_dir) / "facts_Gone.json"
    real_snapshot = crud._snapshot_existing_paths

    def snapshot_then_late_write(targets, backup_root):
        records = real_snapshot(targets, backup_root)
        late_file.write_text("written late", encoding="utf-8")
        return records

    # Killed right after the memory is gone, before any later step rewrites the marker.
    with (
        patch.object(crud, "_snapshot_existing_paths", snapshot_then_late_write),
        patch.object(crud, "_find_card_asset_co_owner_sync", side_effect=_ProcessKilled()),
        pytest.raises(_ProcessKilled),
    ):
        await crud.delete_catgirl("Gone")
    assert not late_file.exists()
    assert _journal(cm)["step"] == "memory_deleted"

    reports = recover_pending_character_operations(cm)

    assert [report["outcome"] for report in reports] == ["rolled_back"]
    assert late_file.read_text(encoding="utf-8") == "written late"
    assert _facts(cm, "Gone") == {"note": "history"}


@pytest.mark.unit
@pytest.mark.asyncio
async def test_delete_rollback_at_launch_keeps_an_older_tombstone_of_the_same_name(stage):
    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Gone")
    older = {"character_name": "Gone", "deleted_at": "2026-01-01T00:00:00Z", "sequence_number": 1}
    other = {"character_name": "Other", "deleted_at": "2026-01-02T00:00:00Z", "sequence_number": 2}
    state = cm.load_character_tombstones_state()
    state["tombstones"] = [older, other]
    cm.save_character_tombstones_state(state)

    with _kill_on_save(cm, lambda roster: "Gone" not in roster), pytest.raises(_ProcessKilled):
        await crud.delete_catgirl("Gone")
    assert older not in cm.load_character_tombstones_state()["tombstones"]

    recover_pending_character_operations(cm)

    assert cm.load_character_tombstones_state()["tombstones"] == [older, other]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_delete_killed_after_roster_write_is_completed_at_launch(stage):
    from utils.config_manager.reserved_schema import ensure_character_uids, get_character_uid

    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Keep")
    _add_character(cm, "Gone")
    roster = cm.load_characters()
    ensure_character_uids(roster["猫娘"])
    uid = get_character_uid(roster["猫娘"]["Gone"])
    cm.save_characters(roster, bypass_write_fence=True)

    async def killed(_name):
        raise _ProcessKilled

    with patch.object(crud, "get_remove_one_catgirl", lambda: killed), pytest.raises(_ProcessKilled):
        await crud.delete_catgirl("Gone")
    assert "Gone" not in _roster_on_disk(cm)["猫娘"]
    assert _journal(cm)["step"] == "config_saved"

    sync_dir = Path(cm.app_docs_dir) / "chat_sync"
    sync_dir.mkdir(exist_ok=True)
    (sync_dir / "state.sqlite3").touch()
    assert _journal(cm)["character_uid"] == uid
    with patch("services.chat_sync.runtime.notify_local_character_deleted") as notify:
        reports = recover_pending_character_operations(cm)
        notify.assert_awaited_once_with(cm, uid)

    assert [report["outcome"] for report in reports] == ["completed"]
    assert "Gone" not in _roster_on_disk(cm)["猫娘"]
    assert not (Path(cm.memory_dir) / "Gone").exists()
    assert not (cm.card_faces_dir / "Gone.png").exists()
    assert "Gone" in _tombstoned(cm)
    assert _facts(cm, "Keep") == {"note": "history"}
    assert _journal_dirs(cm) == []


@pytest.mark.unit
@pytest.mark.asyncio
async def test_delete_killed_inside_its_own_rollback_is_rolled_back_at_launch(stage):
    """The roster no longer lists her, but the process had started undoing the delete."""
    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Before")
    _add_character(cm, "Gone", memory="three years")
    _add_character(cm, "After")
    entry_before = _roster_on_disk(cm)["猫娘"]["Gone"]

    with (
        patch.object(crud, "notify_memory_server_reload", AsyncMock(return_value=False)),
        patch.object(crud, "_restore_snapshot_paths", side_effect=_ProcessKilled()),
        pytest.raises(_ProcessKilled),
    ):
        await crud.delete_catgirl("Gone")
    assert "Gone" not in _roster_on_disk(cm)["猫娘"]
    assert _journal(cm)["step"] == "rolling_back"

    reports = recover_pending_character_operations(cm)

    assert [report["outcome"] for report in reports] == ["rolled_back"]
    roster = _roster_on_disk(cm)["猫娘"]
    assert [name for name in roster if name in ("Before", "Gone", "After")] == ["Before", "Gone", "After"]
    assert roster["Gone"] == entry_before
    assert _facts(cm, "Gone") == {"note": "three years"}
    assert (cm.card_faces_dir / "Gone.png").read_bytes() == b"face-of-Gone"
    assert "Gone" not in _tombstoned(cm)
    assert _journal_dirs(cm) == []


@pytest.mark.unit
@pytest.mark.asyncio
async def test_rescue_delete_finishes_its_rollback_before_cancellation_goes_up(stage):
    """Leaving the transaction drops the journal, so its rollback must not be cut short."""
    cm, crud = stage.cm, stage.crud
    characters = cm.load_characters()
    characters["猫娘"]["."] = {"昵称": "unsafe", "_reserved": {"character_id": "unsafe-delete-id"}}
    cm.save_characters(characters, bypass_write_fence=True)
    entered, release = threading.Event(), threading.Event()
    real_restore = crud._restore_snapshot_paths
    restored = []

    def slow_restore(records, restore_path):
        entered.set()
        assert release.wait(5)
        real_restore(records, restore_path)
        restored.append(True)

    reload_memory = AsyncMock(return_value=True)
    with (
        patch.object(crud, "purge_numeric_v2_character_data", AsyncMock(side_effect=RuntimeError("purge failed"))),
        patch.object(crud, "_restore_snapshot_paths", slow_restore),
        patch.object(crud, "notify_memory_server_reload", reload_memory),
    ):
        operation = asyncio.create_task(crud.delete_catgirl_by_body(_DummyRequest({"name": "."})))
        assert await asyncio.to_thread(entered.wait, 5)
        operation.cancel()
        await asyncio.sleep(0.05)
        assert not operation.done(), "the rollback is still putting files back"
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await operation

    assert restored == [True]
    assert reload_memory.await_count == 1, "the rollback ran to its last step"
    assert "." in _roster_on_disk(cm)["猫娘"]
    assert _journal_dirs(cm) == []


@pytest.mark.unit
@pytest.mark.asyncio
async def test_rescue_delete_cancelled_before_the_entry_is_removed_rolls_back(stage):
    """Leaving the transaction drops the journal with its backups: what was purged until then is put back first."""
    cm, crud = stage.cm, stage.crud
    characters = cm.load_characters()
    characters["猫娘"]["."] = {"昵称": "unsafe", "_reserved": {"character_id": "unsafe-delete-id"}}
    cm.save_characters(characters, bypass_write_fence=True)
    purging = asyncio.Event()
    real_restore = crud._restore_snapshot_paths
    restored_at_step = []

    async def purge(_plan):
        purging.set()
        await asyncio.sleep(3600)

    def restore(records, restore_path):
        restored_at_step.append(_journal(cm)["step"])
        real_restore(records, restore_path)

    reload_memory = AsyncMock(return_value=True)
    with (
        patch.object(crud, "purge_numeric_v2_character_data", purge),
        patch.object(crud, "_restore_snapshot_paths", restore),
        patch.object(crud, "notify_memory_server_reload", reload_memory),
    ):
        operation = asyncio.create_task(crud.delete_catgirl_by_body(_DummyRequest({"name": "."})))
        await asyncio.wait_for(purging.wait(), 5)
        operation.cancel()
        with pytest.raises(asyncio.CancelledError):
            await operation

    assert restored_at_step == ["rolling_back"], "rolled back while the journal was still there"
    assert reload_memory.await_count == 1, "the rollback ran to its last step"
    assert "." in _roster_on_disk(cm)["猫娘"]
    assert _journal_dirs(cm) == []


@pytest.mark.unit
@pytest.mark.asyncio
async def test_rename_killed_while_the_greeting_state_moves_is_finished_at_launch(stage):
    """That step runs inside the journal, so the launch that completes the rename redoes it."""
    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Old", memory="three years")

    with (
        patch.object(crud, "rename_new_character_greeting_pending", AsyncMock(side_effect=_ProcessKilled())),
        pytest.raises(_ProcessKilled),
    ):
        await crud.rename_catgirl("Old", _DummyRequest({"new_name": "New"}))
    assert "New" in _roster_on_disk(cm)["猫娘"]
    assert len(_journal_dirs(cm)) == 1

    moved = AsyncMock()
    with patch("utils.new_character_greeting_state.rename_pending", moved):
        reports = recover_pending_character_operations(cm)

    assert [report["outcome"] for report in reports] == ["completed"]
    moved.assert_awaited_once_with(cm, "Old", "New")
    assert _facts(cm, "New") == {"note": "three years"}
    assert _journal_dirs(cm) == []


@pytest.mark.unit
@pytest.mark.asyncio
async def test_delete_killed_while_the_greeting_state_is_dropped_is_finished_at_launch(stage):
    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Gone", memory="three years")

    with (
        patch.object(crud, "remove_new_character_greeting_pending", AsyncMock(side_effect=_ProcessKilled())),
        pytest.raises(_ProcessKilled),
    ):
        await crud.delete_catgirl("Gone")
    assert "Gone" not in _roster_on_disk(cm)["猫娘"]
    assert len(_journal_dirs(cm)) == 1

    dropped = AsyncMock()
    with patch("utils.new_character_greeting_state.remove_pending", dropped):
        reports = recover_pending_character_operations(cm)

    assert [report["outcome"] for report in reports] == ["completed"]
    dropped.assert_awaited_once_with(cm, "Gone")
    assert _journal_dirs(cm) == []


# -- outcomes reached inside the process leave nothing behind ---------------


@pytest.mark.unit
@pytest.mark.asyncio
async def test_finished_operations_leave_no_journal(stage):
    cm, crud = stage.cm, stage.crud
    _add_character(cm, "Old")
    _add_character(cm, "Failing")
    _add_character(cm, "Gone")

    renamed = await crud.rename_catgirl("Old", _DummyRequest({"new_name": "New"}))
    assert renamed["success"] is True
    assert _journal_dirs(cm) == []

    with patch.object(crud, "notify_memory_server_reload", AsyncMock(return_value=False)):
        failed = await crud.rename_catgirl("Failing", _DummyRequest({"new_name": "Never"}))
    assert failed.status_code == 500
    assert "Failing" in _roster_on_disk(cm)["猫娘"]
    assert _journal_dirs(cm) == [], "a rollback the process finished is not replayed at launch"

    deleted = await crud.delete_catgirl("Gone")
    assert deleted["success"] is True
    assert _journal_dirs(cm) == []
    assert recover_pending_character_operations(cm) == []


# -- recovery never makes things worse ---------------------------------------


def _interrupted_rename(tmp_path: Path):
    """A hand-made data root in the state of a rename killed after the memory move."""
    root = tmp_path / "data"
    config_dir = root / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "characters.json").write_text(
        json.dumps({"猫娘": {"Old": {"昵称": "Old"}}, "当前猫娘": "Old"}, ensure_ascii=False),
        encoding="utf-8",
    )
    cm = SimpleNamespace(
        app_docs_dir=root,
        memory_dir=root / "memory",
        project_memory_dir=None,
        get_runtime_config_path=lambda name: config_dir / name,
    )
    old_dir = root / "memory" / "Old"
    old_dir.mkdir(parents=True)
    (old_dir / "facts.json").write_text("old", encoding="utf-8")

    journal = CharacterOperationJournal(cm, "neko-rename-character-")
    backup = journal.path / "00" / "Old"
    shutil.copytree(old_dir, backup)
    records = [
        {"target": old_dir, "backup": backup},
        {"target": root / "memory" / "New", "backup": None},
    ]
    journal.begin(OPERATION_RENAME, records, old_name="Old", new_name="New", roster={"Old": {"昵称": "Old"}})
    old_dir.rename(root / "memory" / "New")
    return cm, journal, root


def _read_journal(journal: CharacterOperationJournal) -> dict:
    return json.loads((journal.path / JOURNAL_FILENAME).read_text(encoding="utf-8"))


@pytest.mark.unit
def test_hand_made_interrupted_rename_is_rolled_back(tmp_path):
    cm, journal, root = _interrupted_rename(tmp_path)

    reports = recover_pending_character_operations(cm)

    assert [report["outcome"] for report in reports] == ["rolled_back"]
    assert (root / "memory" / "Old" / "facts.json").read_text(encoding="utf-8") == "old"
    assert not (root / "memory" / "New").exists()
    assert not journal.path.exists()


@pytest.mark.unit
def test_missing_backup_removes_nothing(tmp_path):
    cm, journal, root = _interrupted_rename(tmp_path)
    shutil.rmtree(journal.path / "00")

    reports = recover_pending_character_operations(cm)

    assert [report["outcome"] for report in reports] == ["abandoned"]
    # The only copy left is the one under the new name: it must still be there.
    assert (root / "memory" / "New" / "facts.json").read_text(encoding="utf-8") == "old"
    assert journal.path.is_dir()
    # Later launches leave it alone as well.
    assert [report["outcome"] for report in recover_pending_character_operations(cm)] == ["abandoned"]
    assert (root / "memory" / "New" / "facts.json").exists()


@pytest.mark.unit
@pytest.mark.parametrize(
    "base, escaping",
    (
        ("data_root", "../outside"),
        ("data_root", "..\\outside"),
        ("data_root", "memory\\..\\..\\outside"),
        ("data_root", "\\outside"),
        ("data_root", "C:outside"),
        ("absolute", None),
    ),
)
def test_journal_target_outside_the_data_root_is_refused(tmp_path, base, escaping):
    cm, journal, root = _interrupted_rename(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep", encoding="utf-8")
    payload = _read_journal(journal)
    payload["records"].append(
        {"target": {"base": base, "path": escaping or str(outside)}, "backup": None},
    )
    (journal.path / JOURNAL_FILENAME).write_text(json.dumps(payload), encoding="utf-8")

    reports = recover_pending_character_operations(cm)

    assert [report["outcome"] for report in reports] == ["abandoned"]
    assert (outside / "keep.txt").read_text(encoding="utf-8") == "keep"
    assert (root / "memory" / "New" / "facts.json").exists(), "nothing is touched once a path is refused"


@pytest.mark.unit
@pytest.mark.parametrize("escaping", ("../outside.json", "..\\outside.json", "\\outside.json", "C:outside.json"))
def test_journal_backup_outside_the_journal_directory_is_refused(tmp_path, escaping):
    cm, journal, root = _interrupted_rename(tmp_path)
    # Something does exist where the "../" spellings point: without the check
    # it would be taken for the backup and put in place of the memory.
    planted = journal.path.parent / "outside.json"
    planted.mkdir()
    (planted / "facts.json").write_text("old", encoding="utf-8")  # the same shape as the real backup
    payload = _read_journal(journal)
    payload["records"][0]["backup"] = escaping
    (journal.path / JOURNAL_FILENAME).write_text(json.dumps(payload), encoding="utf-8")

    assert [report["outcome"] for report in recover_pending_character_operations(cm)] == ["abandoned"]
    assert (root / "memory" / "New" / "facts.json").exists()
    assert not (root / "memory" / "Old").exists()
    assert (planted / "facts.json").read_text(encoding="utf-8") == "old"


@pytest.mark.unit
@pytest.mark.parametrize("roster", ({"Old": {}, "New": {}}, {"Other": {}}))
def test_roster_that_matches_neither_outcome_is_left_alone(tmp_path, roster):
    cm, journal, root = _interrupted_rename(tmp_path)
    cm.get_runtime_config_path("characters.json").write_text(
        json.dumps({"猫娘": roster}, ensure_ascii=False), encoding="utf-8",
    )

    outcomes = [
        recover_pending_character_operations(cm)[0]["outcome"]
        for _ in range(MAX_RECOVERY_ATTEMPTS + 1)
    ]

    # Launches that cannot decide are counted: the journal does not stay ready
    # to act for as long as the roster happens to look ambiguous.
    assert outcomes == ["undecided"] * (MAX_RECOVERY_ATTEMPTS - 1) + ["abandoned"] * 2
    assert (root / "memory" / "New" / "facts.json").exists()
    assert not (root / "memory" / "Old").exists()
    assert _read_journal(journal)["state"] == "abandoned"

    # Once given up on, a roster that later looks decidable changes nothing.
    cm.get_runtime_config_path("characters.json").write_text(
        json.dumps({"猫娘": {"Old": {}}}, ensure_ascii=False), encoding="utf-8",
    )
    assert [report["outcome"] for report in recover_pending_character_operations(cm)] == ["abandoned"]
    assert (root / "memory" / "New" / "facts.json").exists()
    assert not (root / "memory" / "Old").exists()


@pytest.mark.unit
def test_unreadable_roster_is_left_alone(tmp_path):
    cm, journal, root = _interrupted_rename(tmp_path)
    cm.get_runtime_config_path("characters.json").write_text("{broken", encoding="utf-8")

    assert [report["outcome"] for report in recover_pending_character_operations(cm)] == ["undecided"]
    assert (root / "memory" / "New" / "facts.json").exists()
    assert journal.path.is_dir()


@pytest.mark.unit
def test_failed_recovery_is_retried_then_given_up(tmp_path, monkeypatch):
    cm, journal, root = _interrupted_rename(tmp_path)
    def refuse(*_args, **_kwargs):
        raise PermissionError("locked")

    monkeypatch.setattr(journal_module.shutil, "copytree", refuse)
    outcomes = [
        recover_pending_character_operations(cm)[0]["outcome"]
        for _ in range(MAX_RECOVERY_ATTEMPTS)
    ]
    assert outcomes == ["failed"] * (MAX_RECOVERY_ATTEMPTS - 1) + ["abandoned"]
    assert _read_journal(journal)["recovery_attempts"] == MAX_RECOVERY_ATTEMPTS

    # The lock is gone, but so much may have been written since that the old
    # backup is no longer put back without a person looking at it.
    monkeypatch.undo()
    assert [report["outcome"] for report in recover_pending_character_operations(cm)] == ["abandoned"]
    assert journal.path.is_dir()
    assert (journal.path / "00" / "Old" / "facts.json").read_text(encoding="utf-8") == "old"


@pytest.mark.unit
def test_retry_does_not_restore_a_record_twice(tmp_path, monkeypatch):
    cm, journal, root = _interrupted_rename(tmp_path)
    real_remove = journal_module._remove_path

    def fail_on_new(path, **kwargs):
        if Path(path).name == "New":
            raise PermissionError("locked")
        return real_remove(path, **kwargs)

    monkeypatch.setattr(journal_module, "_remove_path", fail_on_new)
    assert [report["outcome"] for report in recover_pending_character_operations(cm)] == ["failed"]
    assert (root / "memory" / "Old" / "facts.json").read_text(encoding="utf-8") == "old"

    # Something is written to the restored directory before the next launch.
    (root / "memory" / "Old" / "facts.json").write_text("newer", encoding="utf-8")
    monkeypatch.undo()
    assert [report["outcome"] for report in recover_pending_character_operations(cm)] == ["rolled_back"]

    assert (root / "memory" / "Old" / "facts.json").read_text(encoding="utf-8") == "newer"
    assert not (root / "memory" / "New").exists()


@pytest.mark.unit
def test_restored_files_are_flushed_before_their_record_is_marked_done(tmp_path, monkeypatch):
    """The done mark survives a power loss, so what it vouches for has to as well."""
    cm, journal, root = _interrupted_rename(tmp_path)
    events = []
    real_flush, real_write = journal_module._flush_file, journal_module.atomic_write_json
    restored = root / "memory" / "Old" / "facts.json"

    def flush(path):
        events.append(("flush", Path(path)))
        return real_flush(path)

    def write(path, payload, **kwargs):
        done = [bool(item.get("done")) for item in payload.get("records") or []]
        events.append(("marker", done))
        return real_write(path, payload, **kwargs)

    monkeypatch.setattr(journal_module, "_flush_file", flush)
    monkeypatch.setattr(journal_module, "atomic_write_json", write)

    assert [report["outcome"] for report in recover_pending_character_operations(cm)] == ["rolled_back"]

    first_done = next(index for index, event in enumerate(events) if event[0] == "marker" and any(event[1]))
    assert ("flush", restored) in events[:first_done]


@pytest.mark.unit
def test_retry_keeps_what_was_written_to_an_unrestored_target_in_between(tmp_path, monkeypatch):
    """A failed launch lets the application run; its writes are moved aside, never deleted."""
    cm, journal, root = _interrupted_rename(tmp_path)
    def refuse(*_args, **_kwargs):
        raise PermissionError("locked")

    monkeypatch.setattr(journal_module.shutil, "copytree", refuse)
    assert [report["outcome"] for report in recover_pending_character_operations(cm)] == ["failed"]
    monkeypatch.undo()

    # The application ran with the character under her old name and wrote for her.
    written = root / "memory" / "Old" / "recent.json"
    written.parent.mkdir(parents=True, exist_ok=True)
    written.write_text("written in between", encoding="utf-8")

    assert [report["outcome"] for report in recover_pending_character_operations(cm)] == ["rolled_back"]

    assert (root / "memory" / "Old" / "facts.json").read_text(encoding="utf-8") == "old"
    assert not (root / "memory" / "Old" / "recent.json").exists()
    kept = [entry for entry in (root / BACKUP_ROOT_DIRNAME).iterdir() if entry.name.startswith(SET_ASIDE_DIR_PREFIX)]
    assert len(kept) == 1
    assert (kept[0] / "memory" / "Old" / "recent.json").read_text(encoding="utf-8") == "written in between"
    # Not even what the operation created is deleted once a launch was deferred.
    assert not (root / "memory" / "New").exists()
    assert (kept[0] / "memory" / "New" / "facts.json").read_text(encoding="utf-8") == "old"
    # No later launch takes the kept directory for a journal.
    assert recover_pending_character_operations(cm) == []
    assert (kept[0] / "memory" / "Old" / "recent.json").exists()


@pytest.mark.unit
def test_first_decidable_launch_after_an_undecided_one_also_keeps_in_between_writes(tmp_path):
    cm, journal, root = _interrupted_rename(tmp_path)
    roster_path = cm.get_runtime_config_path("characters.json")
    original_roster = roster_path.read_text(encoding="utf-8")
    roster_path.write_text("{broken", encoding="utf-8")
    assert [report["outcome"] for report in recover_pending_character_operations(cm)] == ["undecided"]

    roster_path.write_text(original_roster, encoding="utf-8")
    written = root / "memory" / "Old" / "recent.json"
    written.parent.mkdir(parents=True, exist_ok=True)
    written.write_text("written in between", encoding="utf-8")

    assert [report["outcome"] for report in recover_pending_character_operations(cm)] == ["rolled_back"]
    kept = [entry for entry in (root / BACKUP_ROOT_DIRNAME).iterdir() if entry.name.startswith(SET_ASIDE_DIR_PREFIX)]
    assert (kept[0] / "memory" / "Old" / "recent.json").read_text(encoding="utf-8") == "written in between"
    assert (root / "memory" / "Old" / "facts.json").read_text(encoding="utf-8") == "old"


@pytest.mark.unit
def test_journal_that_cannot_record_the_attempt_is_not_acted_on(tmp_path, monkeypatch):
    """Otherwise the next launch would act as if the application had not run since."""
    cm, journal, root = _interrupted_rename(tmp_path)

    def refuse(*_args, **_kwargs):
        raise PermissionError("locked")

    monkeypatch.setattr(journal_module, "_write_journal", refuse)
    reports = recover_pending_character_operations(cm)
    monkeypatch.undo()

    assert [report["outcome"] for report in reports] == ["abandoned"]
    assert not journal.path.exists()
    assert (root / "memory" / "New" / "facts.json").exists() and not (root / "memory" / "Old").exists()
    kept = Path(reports[0]["path"])
    assert JOURNALED_DIR_TAG not in kept.name
    assert (kept / "00" / "Old" / "facts.json").read_text(encoding="utf-8") == "old"

    written = root / "memory" / "Old" / "recent.json"
    written.parent.mkdir(parents=True, exist_ok=True)
    written.write_text("written in between", encoding="utf-8")
    assert recover_pending_character_operations(cm) == []
    assert written.read_text(encoding="utf-8") == "written in between"
    assert (root / "memory" / "New" / "facts.json").exists()


@pytest.mark.unit
def test_backup_missing_some_of_its_files_is_refused(tmp_path):
    cm, journal, root = _interrupted_rename(tmp_path)
    backup = journal.path / "00" / "Old"
    (backup / "second.json").write_text("second", encoding="utf-8")
    fresh = CharacterOperationJournal(cm, "neko-rename-character-")
    shutil.copytree(backup, fresh.path / "00" / "Old")
    fresh.begin(
        OPERATION_RENAME,
        [
            {"target": root / "memory" / "Old", "backup": fresh.path / "00" / "Old"},
            {"target": root / "memory" / "New", "backup": None},
        ],
        old_name="Old", new_name="New", roster={"Old": {}},
    )
    journal.settle()
    # Half of the backup disappears afterwards.
    (fresh.path / "00" / "Old" / "second.json").unlink()

    assert [report["outcome"] for report in recover_pending_character_operations(cm)] == ["abandoned"]
    assert (root / "memory" / "New" / "facts.json").read_text(encoding="utf-8") == "old"
    assert not (root / "memory" / "Old").exists()


@pytest.mark.unit
def test_attempt_is_on_disk_before_recovery_touches_anything(tmp_path, monkeypatch):
    """The launcher dies in the middle of a recovery; the next launch must know one was started."""
    cm, journal, root = _interrupted_rename(tmp_path)

    def launcher_dies(*_args, **_kwargs):
        raise _ProcessKilled

    monkeypatch.setattr(journal_module.shutil, "copytree", launcher_dies)
    with pytest.raises(_ProcessKilled):
        recover_pending_character_operations(cm)
    monkeypatch.undo()
    payload = _read_journal(journal)
    assert (payload["recovery_attempts"], payload["deferred"], payload["state"]) == (1, True, "active")

    written = root / "memory" / "Old" / "recent.json"
    written.parent.mkdir(parents=True, exist_ok=True)
    written.write_text("written in between", encoding="utf-8")

    assert [report["outcome"] for report in recover_pending_character_operations(cm)] == ["rolled_back"]
    kept = [entry for entry in (root / BACKUP_ROOT_DIRNAME).iterdir() if entry.name.startswith(SET_ASIDE_DIR_PREFIX)]
    assert (kept[0] / "memory" / "Old" / "recent.json").read_text(encoding="utf-8") == "written in between"
    assert (root / "memory" / "Old" / "facts.json").read_text(encoding="utf-8") == "old"


@pytest.mark.unit
def test_journal_whose_attempts_ran_out_unrecorded_is_given_up_without_acting(tmp_path):
    cm, journal, root = _interrupted_rename(tmp_path)
    payload = _read_journal(journal)
    payload["recovery_attempts"] = MAX_RECOVERY_ATTEMPTS
    (journal.path / JOURNAL_FILENAME).write_text(json.dumps(payload), encoding="utf-8")

    assert [report["outcome"] for report in recover_pending_character_operations(cm)] == ["abandoned"]
    assert (root / "memory" / "New" / "facts.json").exists() and not (root / "memory" / "Old").exists()
    assert _read_journal(journal)["state"] == "abandoned"


@pytest.mark.unit
def test_what_is_set_aside_reaches_the_disk_before_its_record_is_marked_done(tmp_path, monkeypatch):
    cm, journal, root = _interrupted_rename(tmp_path)
    payload = _read_journal(journal)
    payload["deferred"] = True
    (journal.path / JOURNAL_FILENAME).write_text(json.dumps(payload), encoding="utf-8")
    written = root / "memory" / "Old" / "recent.json"
    written.parent.mkdir(parents=True, exist_ok=True)
    written.write_text("written in between", encoding="utf-8")

    events = []
    real_flush, real_write = journal_module._flush_file, journal_module.atomic_write_json

    def flush(path):
        events.append(("flush", Path(path)))
        return real_flush(path)

    def write(path, payload, **kwargs):
        events.append(("marker", [bool(item.get("done")) for item in payload.get("records") or []]))
        return real_write(path, payload, **kwargs)

    monkeypatch.setattr(journal_module, "_flush_file", flush)
    monkeypatch.setattr(journal_module, "atomic_write_json", write)

    assert [report["outcome"] for report in recover_pending_character_operations(cm)] == ["rolled_back"]

    first_done = next(index for index, event in enumerate(events) if event[0] == "marker" and any(event[1]))
    flushed_before = [event[1] for event in events[:first_done] if event[0] == "flush"]
    assert any(
        entry.name == "recent.json" and any(part.startswith(SET_ASIDE_DIR_PREFIX) for part in entry.parts)
        for entry in flushed_before
    )


@pytest.mark.unit
def test_setting_aside_across_filesystems_copies_before_it_removes(tmp_path, monkeypatch):
    cm, journal, root = _interrupted_rename(tmp_path)
    payload = _read_journal(journal)
    payload["deferred"] = True
    (journal.path / JOURNAL_FILENAME).write_text(json.dumps(payload), encoding="utf-8")
    target = root / "memory" / "Old"
    target.mkdir(parents=True, exist_ok=True)
    (target / "recent.json").write_text("written in between", encoding="utf-8")
    real_replace = os.replace
    seen = []

    def replace(source, destination, *args, **kwargs):
        if Path(source) == target:
            raise OSError(errno.EXDEV, "cross-device link")
        return real_replace(source, destination, *args, **kwargs)

    real_remove = journal_module._Recovery._discard_directory

    def remove(self, entry):
        if Path(entry) == target:
            kept = [item for item in (root / BACKUP_ROOT_DIRNAME).iterdir() if item.name.startswith(SET_ASIDE_DIR_PREFIX)]
            seen.append((kept[0] / "memory" / "Old" / "recent.json").read_text(encoding="utf-8"))
        return real_remove(self, entry)

    monkeypatch.setattr(journal_module.os, "replace", replace)
    monkeypatch.setattr(journal_module._Recovery, "_discard_directory", remove)

    assert [report["outcome"] for report in recover_pending_character_operations(cm)] == ["rolled_back"]
    assert seen == ["written in between"], "the copy was complete when the original was removed"
    assert (target / "facts.json").read_text(encoding="utf-8") == "old"


@pytest.mark.unit
def test_journal_that_can_be_neither_written_nor_renamed_still_tells_the_next_launch(tmp_path, monkeypatch):
    """A file in the journal directory is held open: no marker write, no rename. A note beside it remains."""
    cm, journal, root = _interrupted_rename(tmp_path)
    real_replace = os.replace

    def refuse(*_args, **_kwargs):
        raise PermissionError("locked")

    def replace(source, destination, *args, **kwargs):
        if Path(source) == journal.path:
            raise PermissionError("locked")
        return real_replace(source, destination, *args, **kwargs)

    monkeypatch.setattr(journal_module, "_write_journal", refuse)
    monkeypatch.setattr(journal_module.os, "replace", replace)
    reports = recover_pending_character_operations(cm)
    monkeypatch.undo()

    assert [report["outcome"] for report in reports] == ["abandoned"]
    assert journal.path.is_dir(), "it could not be taken out of the scan"
    assert "deferred" not in _read_journal(journal)
    assert (root / "memory" / "New" / "facts.json").exists() and not (root / "memory" / "Old").exists()

    # The application ran; the lock is gone at the next launch.
    written = root / "memory" / "Old" / "recent.json"
    written.parent.mkdir(parents=True, exist_ok=True)
    written.write_text("written in between", encoding="utf-8")

    assert [report["outcome"] for report in recover_pending_character_operations(cm)] == ["rolled_back"]
    kept = [entry for entry in (root / BACKUP_ROOT_DIRNAME).iterdir() if entry.name.startswith(SET_ASIDE_DIR_PREFIX)]
    assert (kept[0] / "memory" / "Old" / "recent.json").read_text(encoding="utf-8") == "written in between"
    assert (root / "memory" / "Old" / "facts.json").read_text(encoding="utf-8") == "old"
    leftovers = [entry.name for entry in (root / BACKUP_ROOT_DIRNAME).iterdir() if not entry.name.startswith(SET_ASIDE_DIR_PREFIX)]
    assert leftovers == [], "the note goes with the journal"


@pytest.mark.unit
def test_restored_directory_that_cannot_be_listed_is_not_marked_done(tmp_path, monkeypatch):
    """The flush of what was put back fails: the record stays open and nothing else is cleaned up."""
    cm, journal, root = _interrupted_rename(tmp_path)
    restored = root / "memory" / "Old"
    real_scandir = os.scandir

    def scandir(target="."):
        if not isinstance(target, int) and Path(target) == restored:
            raise PermissionError("cannot list")
        return real_scandir(target)

    monkeypatch.setattr(os, "scandir", scandir)
    reports = recover_pending_character_operations(cm)
    monkeypatch.undo()

    assert [report["outcome"] for report in reports] == ["failed"]
    assert not any(item.get("done") for item in _read_journal(journal)["records"])
    assert (root / "memory" / "New" / "facts.json").read_text(encoding="utf-8") == "old"
    assert (journal.path / "00" / "Old" / "facts.json").exists()
    (restored / "facts.json").write_bytes(b"written after launch")
    assert recover_pending_character_operations(cm)[0]["outcome"] == "rolled_back"
    assert (restored / "facts.json").read_bytes() == b"written after launch"


@pytest.mark.unit
def test_backup_that_lost_an_entry_without_bytes_is_refused(tmp_path):
    """An empty directory (or a link) gone from the backup changes neither the file count nor the bytes."""
    cm, journal, root = _interrupted_rename(tmp_path)
    fresh = CharacterOperationJournal(cm, "neko-rename-character-")
    backup = fresh.path / "00" / "Old"
    shutil.copytree(journal.path / "00" / "Old", backup)
    (backup / "attachments").mkdir()
    fresh.begin(
        OPERATION_RENAME,
        [
            {"target": root / "memory" / "Old", "backup": backup},
            {"target": root / "memory" / "New", "backup": None},
        ],
        old_name="Old", new_name="New", roster={"Old": {}},
    )
    journal.settle()
    (backup / "attachments").rmdir()

    assert [report["outcome"] for report in recover_pending_character_operations(cm)] == ["abandoned"]
    assert (root / "memory" / "New" / "facts.json").read_text(encoding="utf-8") == "old"


@pytest.mark.unit
def test_rollback_inferred_from_missing_memory_deletes_nothing(tmp_path):
    """Roster on the new name, no memory under it, something under the old name that the backup does not hold."""
    cm, journal, root = _interrupted_rename(tmp_path)
    roster_path = cm.get_runtime_config_path("characters.json")
    cm.save_characters = lambda data, bypass_write_fence=False: roster_path.write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8",
    )
    roster_path.write_text(json.dumps({"猫娘": {"New": {"昵称": "Old"}}, "当前猫娘": "New"}, ensure_ascii=False), encoding="utf-8")
    shutil.rmtree(root / "memory" / "New")
    extra = root / "memory" / "Old" / "extra.json"
    extra.parent.mkdir(parents=True)
    extra.write_text("not in the backup", encoding="utf-8")

    assert [report["outcome"] for report in recover_pending_character_operations(cm)] == ["rolled_back"]

    assert (root / "memory" / "Old" / "facts.json").read_text(encoding="utf-8") == "old"
    assert not extra.exists()
    kept = [entry for entry in (root / BACKUP_ROOT_DIRNAME).iterdir() if entry.name.startswith(SET_ASIDE_DIR_PREFIX)]
    assert (kept[0] / "memory" / "Old" / "extra.json").read_text(encoding="utf-8") == "not in the backup"
    roster = json.loads(roster_path.read_text(encoding="utf-8"))
    assert list(roster["猫娘"]) == ["Old"] and roster["当前猫娘"] == "Old"


@pytest.mark.unit
def test_planned_backup_that_was_never_taken_leaves_the_target_alone(tmp_path):
    cm, journal, root = _interrupted_rename(tmp_path)
    face = root / "card_faces" / "Old.png"
    face.parent.mkdir(parents=True)
    face.write_bytes(b"face")
    journal.sync_records(
        [{"target": root / "memory" / "Old", "backup": journal.path / "00" / "Old"}],
        planned=((face, journal.path / "late_face" / "Old.png"),),
    )

    assert [report["outcome"] for report in recover_pending_character_operations(cm)] == ["rolled_back"]
    assert face.read_bytes() == b"face"


@pytest.mark.unit
def test_directory_without_marker_is_dropped_and_untagged_directory_is_kept(tmp_path):
    cm, journal, root = _interrupted_rename(tmp_path)
    journal.settle()
    scratch = root / BACKUP_ROOT_DIRNAME
    # Died while backups were being taken: tagged, no marker, nothing changed yet.
    half_prepared = scratch / f"neko-rename-character-{JOURNALED_DIR_TAG}half"
    (half_prepared / "00").mkdir(parents=True)
    # Left by a build that predates the journal: may be the only copy of a memory.
    legacy = scratch / "neko-rename-character-abcd1234"
    (legacy / "00" / "Old").mkdir(parents=True)
    (legacy / "00" / "Old" / "facts.json").write_text("precious", encoding="utf-8")

    reports = recover_pending_character_operations(cm)

    assert [report["outcome"] for report in reports] == ["discarded"]
    assert not half_prepared.exists()
    assert (legacy / "00" / "Old" / "facts.json").read_text(encoding="utf-8") == "precious"


@pytest.mark.unit
def test_marker_is_kept_only_when_the_process_dies(tmp_path):
    cm = SimpleNamespace(app_docs_dir=tmp_path)

    def run(error):
        journal = CharacterOperationJournal(cm, "neko-delete-character-")
        with ExitStack() as expectation:
            if error is not None:
                expectation.enter_context(pytest.raises(type(error)))
            with journal:
                journal.begin("delete", [], old_name="Gone")
                if error is not None:
                    raise error
        return journal.path

    assert not run(None).exists()
    assert not run(RuntimeError("rolled back and reported")).exists()
    killed = run(_ProcessKilled())
    payload = json.loads((killed / JOURNAL_FILENAME).read_text(encoding="utf-8"))
    assert (payload["schema"], payload["state"]) == (JOURNAL_SCHEMA, "active")


@pytest.mark.unit
def test_begin_failure_stops_before_anything_is_changed(tmp_path, monkeypatch):
    cm = SimpleNamespace(app_docs_dir=tmp_path)
    begun = CharacterOperationJournal(cm, "neko-rename-character-")
    begun.begin(OPERATION_RENAME, [], old_name="Other", new_name="Else")
    journal = CharacterOperationJournal(cm, "neko-rename-character-")
    attempts = []

    def disk_full(*_args, **_kwargs):
        attempts.append("write")
        raise OSError("disk full")

    monkeypatch.setattr(journal_module, "atomic_write_json", disk_full)
    with pytest.raises(OSError, match="disk full"):
        journal.begin(OPERATION_RENAME, [], old_name="Old", new_name="New")
    # A progress note that cannot be written never fails the operation.
    del attempts[:]
    begun.advance("memory_renamed")
    assert attempts == ["write"], "the note was attempted"
    monkeypatch.undo()
    assert json.loads((begun.path / JOURNAL_FILENAME).read_text(encoding="utf-8"))["step"] == "prepared"


@pytest.mark.unit
def test_backups_are_flushed_to_disk_before_the_marker_names_them(tmp_path, monkeypatch):
    """After a power loss the marker must never outlive the bytes of a backup it names."""
    cm = SimpleNamespace(app_docs_dir=tmp_path)
    journal = CharacterOperationJournal(cm, "neko-delete-character-")
    first = journal.path / "00" / "Gone"
    first.mkdir(parents=True)
    (first / "facts.json").write_text("facts", encoding="utf-8")
    (first / "nested").mkdir()
    (first / "nested" / "store.db").write_bytes(b"db")
    late = journal.path / "late_memory" / "00" / "recent_Gone.json"
    late.parent.mkdir(parents=True)
    late.write_text("[]", encoding="utf-8")

    events = []
    real_flush, real_write = journal_module._flush_file, journal_module.atomic_write_json
    monkeypatch.setattr(
        journal_module, "_flush_file",
        lambda path: (events.append(("flush", Path(path).name)), real_flush(path))[1],
    )
    monkeypatch.setattr(
        journal_module, "atomic_write_json",
        lambda path, payload, **kwargs: (events.append(("marker", len(payload["records"]))), real_write(path, payload, **kwargs))[1],
    )

    records = [{"target": tmp_path / "memory" / "Gone", "backup": first}]
    journal.begin("delete", records, old_name="Gone")
    assert sorted(events[:2]) == [("flush", "facts.json"), ("flush", "store.db")]
    assert events[2:] == [("marker", 1)]

    del events[:]
    records.append({"target": tmp_path / "memory" / "recent_Gone.json", "backup": late})
    journal.sync_records(records)
    assert events == [("flush", "recent_Gone.json"), ("marker", 2)], "only the new backup is flushed again"


@pytest.mark.unit
def test_new_directories_are_flushed_up_to_the_data_root_before_the_marker(tmp_path, monkeypatch):
    """A new directory is an entry of its parent: the whole chain has to reach the disk."""
    journal = CharacterOperationJournal(SimpleNamespace(app_docs_dir=tmp_path), "neko-delete-character-")
    backup = journal.path / "late_memory" / "00" / "recent_Gone.json"
    backup.parent.mkdir(parents=True)
    backup.write_text("[]", encoding="utf-8")

    events = []
    real_write = journal_module.atomic_write_json
    monkeypatch.setattr(journal_module, "_DIRECTORY_SYNC_AVAILABLE", True)
    monkeypatch.setattr(journal_module, "_flush_directory", lambda path: events.append(Path(path)))
    monkeypatch.setattr(
        journal_module, "atomic_write_json",
        lambda path, payload, **kwargs: (events.append("marker"), real_write(path, payload, **kwargs))[1],
    )

    journal.begin("delete", [{"target": tmp_path / "memory" / "recent_Gone.json", "backup": backup}], old_name="Gone")

    flushed = set(events[:events.index("marker")])
    assert {
        journal.path / "late_memory" / "00",
        journal.path / "late_memory",
        journal.path,
        journal.path.parent,
        tmp_path,
    } <= flushed


@pytest.mark.unit
def test_directory_flush_passes_real_errors_and_tolerates_unsupported(tmp_path, monkeypatch):
    directory = tmp_path / "backups"
    directory.mkdir()
    real_open, real_fsync, real_close = os.open, os.fsync, os.close
    # A directory cannot be opened on every platform this test runs on, so the
    # directory gets a descriptor number that is never a real one.
    directory_descriptor = -4471
    failure = {}

    def fake_open(path, flags, *args, **kwargs):
        if Path(path) == directory:
            return directory_descriptor
        return real_open(path, flags, *args, **kwargs)

    def fake_fsync(descriptor):
        if descriptor == directory_descriptor:
            raise OSError(failure["errno"], "directory sync failed")
        return real_fsync(descriptor)

    def fake_close(descriptor):
        if descriptor != directory_descriptor:
            real_close(descriptor)

    monkeypatch.setattr(journal_module, "_DIRECTORY_SYNC_AVAILABLE", True)
    monkeypatch.setattr(journal_module.os, "open", fake_open)
    monkeypatch.setattr(journal_module.os, "fsync", fake_fsync)
    monkeypatch.setattr(journal_module.os, "close", fake_close)

    failure["errno"] = errno.EIO
    with pytest.raises(OSError) as raised:
        journal_module._flush_directory(directory)
    assert raised.value.errno == errno.EIO

    failure["errno"] = errno.EINVAL
    journal_module._flush_directory(directory)


@pytest.mark.unit
def test_directory_that_cannot_be_listed_fails_the_flush(tmp_path, monkeypatch):
    """os.walk skips what it cannot list; a flush must not report such a tree as done."""
    journal = CharacterOperationJournal(SimpleNamespace(app_docs_dir=tmp_path), "neko-rename-character-")
    backup = journal.path / "00" / "Old"
    unreadable = backup / "nested"
    unreadable.mkdir(parents=True)
    (unreadable / "store.db").write_bytes(b"db")
    real_scandir = os.scandir

    def scandir(target="."):
        if Path(target) == unreadable:
            raise PermissionError("cannot list")
        return real_scandir(target)

    monkeypatch.setattr(os, "scandir", scandir)
    with pytest.raises(PermissionError, match="cannot list"):
        journal.begin(
            OPERATION_RENAME, [{"target": tmp_path / "memory" / "Old", "backup": backup}],
            old_name="Old", new_name="New",
        )
    monkeypatch.undo()
    assert not (journal.path / JOURNAL_FILENAME).exists()


@pytest.mark.unit
def test_marker_whose_directory_entry_cannot_be_synced_fails_begin(tmp_path, monkeypatch):
    """The marker file is replaced, but its entry may not be on disk: the caller must not go on."""
    import utils.file_utils as file_utils

    cm = SimpleNamespace(app_docs_dir=tmp_path)
    begun = CharacterOperationJournal(cm, "neko-rename-character-")
    begun.begin(OPERATION_RENAME, [], old_name="Other", new_name="Else")
    journal = CharacterOperationJournal(cm, "neko-rename-character-")
    attempts = []

    def directory_sync_fails(path):
        attempts.append(Path(path))
        raise OSError(errno.EIO, "directory sync failed")

    monkeypatch.setattr(file_utils, "_fsync_directory", directory_sync_fails)
    with pytest.raises(OSError):
        journal.begin(OPERATION_RENAME, [], old_name="Old", new_name="New")
    # A progress note is still best effort, on a journal that does have a marker.
    del attempts[:]
    begun.advance("memory_renamed")
    assert attempts == [begun.path], "the sync was attempted and its failure swallowed"


@pytest.mark.unit
def test_backup_that_cannot_be_flushed_stops_before_the_marker(tmp_path, monkeypatch):
    journal = CharacterOperationJournal(SimpleNamespace(app_docs_dir=tmp_path), "neko-rename-character-")
    backup = journal.path / "00" / "Old"
    backup.mkdir(parents=True)
    (backup / "facts.json").write_text("facts", encoding="utf-8")

    def unflushable(_path):
        raise OSError("flush refused")

    monkeypatch.setattr(journal_module, "_flush_file", unflushable)
    with pytest.raises(OSError, match="flush refused"):
        journal.begin(
            OPERATION_RENAME, [{"target": tmp_path / "memory" / "Old", "backup": backup}],
            old_name="Old", new_name="New",
        )
    assert not (journal.path / JOURNAL_FILENAME).exists()


@pytest.mark.unit
def test_read_only_backup_file_is_flushed_and_stays_read_only(tmp_path):
    journal = CharacterOperationJournal(SimpleNamespace(app_docs_dir=tmp_path), "neko-rename-character-")
    backup = journal.path / "00" / "Old"
    backup.mkdir(parents=True)
    locked = backup / "facts.json"
    locked.write_text("facts", encoding="utf-8")
    os.chmod(locked, stat.S_IREAD)
    mode_before = stat.S_IMODE(locked.stat().st_mode)
    try:
        journal.begin(
            OPERATION_RENAME, [{"target": tmp_path / "memory" / "Old", "backup": backup}],
            old_name="Old", new_name="New",
        )
        assert stat.S_IMODE(locked.stat().st_mode) == mode_before
        assert not mode_before & stat.S_IWRITE
    finally:
        os.chmod(locked, stat.S_IREAD | stat.S_IWRITE)


@pytest.mark.unit
def test_rename_is_not_completed_while_memory_remains_under_the_old_name(tmp_path):
    cm, journal, root = _interrupted_rename(tmp_path)
    # The roster says the rename went through, yet the old directory is back.
    cm.get_runtime_config_path("characters.json").write_text(
        json.dumps({"猫娘": {"New": {}}}, ensure_ascii=False), encoding="utf-8",
    )
    stray = root / "memory" / "Old"
    stray.mkdir()
    (stray / "facts.json").write_text("which one is real?", encoding="utf-8")

    assert [report["outcome"] for report in recover_pending_character_operations(cm)] == ["undecided"]
    assert (stray / "facts.json").exists() and (root / "memory" / "New" / "facts.json").exists()
    assert journal.path.is_dir()


@pytest.mark.unit
def test_recovery_never_raises(tmp_path):
    assert recover_pending_character_operations(SimpleNamespace()) == []
    assert recover_pending_character_operations(SimpleNamespace(app_docs_dir=tmp_path / "missing")) == []
    assert recover_pending_character_operations(SimpleNamespace(app_docs_dir=object())) == []


@pytest.mark.unit
def test_launcher_recovers_before_the_storage_migration(monkeypatch, tmp_path):
    from launcher_core import runtime as launcher

    order = []
    config_manager = SimpleNamespace(app_docs_dir=tmp_path)
    for key in ("NEKO_STORAGE_SELECTED_ROOT", "NEKO_STORAGE_ANCHOR_ROOT", "NEKO_STORAGE_CLOUDSAVE_ROOT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(launcher, "reset_config_manager_cache", lambda: None)
    monkeypatch.setattr(launcher, "get_config_manager", lambda _app_name, **_kwargs: config_manager)
    monkeypatch.setattr(
        launcher,
        "recover_pending_character_operations",
        lambda manager: order.append(("recover", manager)) or [],
    )
    monkeypatch.setattr(
        launcher,
        "run_pending_storage_migration",
        lambda manager: order.append(("migrate", manager)) or {"attempted": False, "completed": False},
    )
    layout = {
        "selected_root": str(tmp_path),
        "anchor_root": str(tmp_path),
        "cloudsave_root": str(tmp_path / "cloudsave"),
        "source": "policy",
    }
    monkeypatch.setattr(launcher, "resolve_storage_layout", lambda _manager: layout)
    monkeypatch.setattr(launcher, "export_storage_layout_to_env", lambda _layout: None)

    launcher._resolve_storage_layout_for_launch()

    assert order == [("recover", config_manager), ("migrate", config_manager)]


@pytest.mark.unit
def test_pending_journal_follows_a_storage_migration(tmp_path):
    """Recovery could not finish in the old root; the migration must not leave the journal behind."""
    cm, journal, old_root = _interrupted_rename(tmp_path)
    new_root = tmp_path / "moved"
    # What a migration copies: the data, not the scratch directory.
    shutil.copytree(old_root / "config", new_root / "config")
    shutil.copytree(old_root / "memory", new_root / "memory")
    settled = CharacterOperationJournal(cm, "neko-delete-character-")
    settled.settle()
    half_prepared = old_root / BACKUP_ROOT_DIRNAME / f"neko-rename-character-{JOURNALED_DIR_TAG}half"
    half_prepared.mkdir()

    assert carry_pending_character_operations(old_root, new_root) == 1

    carried = new_root / BACKUP_ROOT_DIRNAME / journal.path.name
    assert (carried / JOURNAL_FILENAME).is_file()
    assert (carried / "00" / "Old" / "facts.json").read_text(encoding="utf-8") == "old"
    assert not journal.path.exists(), "the old root keeps no marker that could be replayed"
    assert half_prepared.is_dir(), "a directory without a marker is not pending and stays"
    assert carry_pending_character_operations(old_root, new_root) == 0

    moved_cm = SimpleNamespace(
        app_docs_dir=new_root,
        memory_dir=new_root / "memory",
        project_memory_dir=None,
        get_runtime_config_path=lambda name: new_root / "config" / name,
    )
    assert [report["outcome"] for report in recover_pending_character_operations(moved_cm)] == ["rolled_back"]
    assert (new_root / "memory" / "Old" / "facts.json").read_text(encoding="utf-8") == "old"
    assert not (new_root / "memory" / "New").exists()


@pytest.mark.unit
def test_what_a_retry_set_aside_follows_the_migration_too(tmp_path):
    cm, journal, old_root = _interrupted_rename(tmp_path)
    new_root = tmp_path / "moved"
    kept = old_root / BACKUP_ROOT_DIRNAME / f"{SET_ASIDE_DIR_PREFIX}abc" / "memory" / "Old" / "recent.json"
    kept.parent.mkdir(parents=True)
    kept.write_text("written in between", encoding="utf-8")

    carry_pending_character_operations(old_root, new_root)

    moved = new_root / BACKUP_ROOT_DIRNAME / f"{SET_ASIDE_DIR_PREFIX}abc" / "memory" / "Old" / "recent.json"
    assert moved.read_text(encoding="utf-8") == "written in between"
    assert not kept.exists()


def _moved_root(tmp_path, old_root):
    new_root = tmp_path / "moved"
    shutil.copytree(old_root / "config", new_root / "config")
    shutil.copytree(old_root / "memory", new_root / "memory")
    manager = SimpleNamespace(
        app_docs_dir=new_root,
        memory_dir=new_root / "memory",
        project_memory_dir=None,
        get_runtime_config_path=lambda name: new_root / "config" / name,
    )
    return new_root, manager


@pytest.mark.unit
def test_journal_is_never_pending_in_both_roots(tmp_path, monkeypatch):
    """Otherwise it could be recovered in the new root and then carried over and recovered again."""
    cm, journal, old_root = _interrupted_rename(tmp_path)
    new_root, moved_cm = _moved_root(tmp_path, old_root)

    # The marker in the old root cannot be closed: the copy must not get its name,
    # and the old root keeps every backup it had.
    def refuse(_directory):
        raise PermissionError("locked")

    monkeypatch.setattr(journal_module, "_close_journal_in_place", refuse)
    assert carry_pending_character_operations(old_root, new_root) == 0
    monkeypatch.undo()
    assert _read_journal(journal)["state"] == "active"
    assert (journal.path / "00" / "Old" / "facts.json").read_text(encoding="utf-8") == "old"
    assert recover_pending_character_operations(moved_cm) == [], "nothing to scan in the new root yet"

    # The next launch can: one hand-over, one recovery, and nothing left to carry afterwards.
    assert carry_pending_character_operations(old_root, new_root) == 1
    assert not journal.path.exists()
    assert [report["outcome"] for report in recover_pending_character_operations(moved_cm)] == ["rolled_back"]
    written = new_root / "memory" / "Old" / "recent.json"
    written.write_text("written after the recovery", encoding="utf-8")

    assert carry_pending_character_operations(old_root, new_root) == 0
    assert recover_pending_character_operations(moved_cm) == []
    assert written.read_text(encoding="utf-8") == "written after the recovery"


@pytest.mark.unit
def test_old_marker_is_closed_on_disk_before_the_copy_is_visible_and_cleaned_up_after(tmp_path, monkeypatch):
    """Closing rewrites the marker in place and flushes it; the old backups go only once the copy has its name."""
    cm, journal, old_root = _interrupted_rename(tmp_path)
    new_root, _moved_cm = _moved_root(tmp_path, old_root)
    destination = new_root / BACKUP_ROOT_DIRNAME / journal.path.name
    old_backup = journal.path / "00" / "Old" / "facts.json"
    marker = journal.path / JOURNAL_FILENAME
    events = []
    real_fsync, real_replace = os.fsync, os.replace

    def fsync(descriptor):
        # The marker file itself, not its directory or any other file.
        on_old_marker = marker.exists() and os.path.samestat(os.fstat(descriptor), os.stat(marker))
        result = real_fsync(descriptor)
        if on_old_marker and not destination.exists() and _read_journal(journal).get("state") == "settled":
            events.append("old marker flushed as settled")
        return result

    def replace(source, target, *args, **kwargs):
        if Path(target) == destination:
            events.append(("copy gets its name", old_backup.exists()))
        return real_replace(source, target, *args, **kwargs)

    monkeypatch.setattr(journal_module.os, "fsync", fsync)
    monkeypatch.setattr(journal_module.os, "replace", replace)

    assert carry_pending_character_operations(old_root, new_root) == 1

    assert events == ["old marker flushed as settled", ("copy gets its name", True)]
    assert not journal.path.exists()
    assert (destination / "00" / "Old" / "facts.json").read_text(encoding="utf-8") == "old"


@pytest.mark.unit
@pytest.mark.parametrize("interruption", ["before_receipt", "receipt_busy", "staged_retry", "proof_busy"])
@pytest.mark.parametrize("recover_first", [True, False])
def test_published_journal_retries_missing_handover_receipt(tmp_path, interruption, recover_first):
    _, journal, old_root = _interrupted_rename(tmp_path)
    new_root, moved = _moved_root(tmp_path, old_root)
    destination = new_root / BACKUP_ROOT_DIRNAME / journal.path.name
    receipt = journal_module._handover_receipt(journal.path)
    replace = os.replace
    write = journal_module.atomic_write_json

    def interrupt(src, dst, *args, **kwargs):
        if Path(dst) == destination:
            raise PermissionError("not published yet")
        return replace(src, dst, *args, **kwargs)

    def blocked(path, *args, **kwargs):
        if Path(path) == receipt:
            raise PermissionError("source receipt busy")
        return write(path, *args, **kwargs)

    if interruption == "staged_retry":
        with patch.object(os, "replace", interrupt):
            assert carry_pending_character_operations(old_root, new_root) == 0
        assert not destination.exists() and not receipt.exists()
        assert journal.path.exists()
    if interruption == "receipt_busy":
        with patch.object(journal_module, "atomic_write_json", blocked):
            assert carry_pending_character_operations(old_root, new_root) == 1
    elif interruption == "proof_busy":
        unlink = Path.unlink

        def busy(path, *args, **kwargs):
            if path == destination.with_name(destination.name + ".received"):
                raise PermissionError("target proof busy")
            return unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", busy):
            assert carry_pending_character_operations(old_root, new_root) == 1
    else:
        with patch.object(journal_module, "_confirm_handover", side_effect=_ProcessKilled()), pytest.raises(_ProcessKilled):
            carry_pending_character_operations(old_root, new_root)
    assert receipt.exists() == (interruption == "proof_busy")
    assert journal.path.exists()
    assert (destination / JOURNAL_FILENAME).is_file()
    if recover_first:
        assert recover_pending_character_operations(moved)[0]["outcome"] == "rolled_back"
        assert not destination.exists()
    assert carry_pending_character_operations(old_root, new_root) == 0
    assert not list((old_root / BACKUP_ROOT_DIRNAME).iterdir())
    if not recover_first:
        assert recover_pending_character_operations(moved)[0]["outcome"] == "rolled_back"
    assert (new_root / "memory" / "Old" / "facts.json").read_bytes() == b"old"
    leftovers = list((new_root / BACKUP_ROOT_DIRNAME).iterdir())
    if interruption == "staged_retry":
        # This launch was deferred, so the live destination was kept for inspection.
        kept, = leftovers
        assert kept.name.startswith(SET_ASIDE_DIR_PREFIX)
        assert (kept / "memory" / "New" / "facts.json").read_bytes() == b"old"
    else:
        assert not leftovers


@pytest.fixture
def handover_without_directory_inode(tmp_path, monkeypatch):
    _, journal, old_root = _interrupted_rename(tmp_path)
    new_root, _ = _moved_root(tmp_path, old_root)
    lstat = Path.lstat

    def no_inode(path):
        info = lstat(path)
        if path.parent == journal.path.parent:
            return os.stat_result((info.st_mode, 0, *info[2:]))
        return info

    monkeypatch.setattr(Path, "lstat", no_inode)
    return journal, old_root, new_root


@pytest.mark.unit
@pytest.mark.parametrize("problem", ["missing", "invalid", "malformed", "vanished"])
def test_handover_reports_unusable_witness_without_replacing_it(handover_without_directory_inode, problem):
    journal, old_root, new_root = handover_without_directory_inode
    witness = journal.path / journal_module._HANDOVER_WITNESS
    receipt = journal_module._handover_receipt(journal.path)
    target = new_root / BACKUP_ROOT_DIRNAME / journal.path.name
    with patch.object(journal_module, "_confirm_handover", side_effect=_ProcessKilled()), pytest.raises(_ProcessKilled):
        carry_pending_character_operations(old_root, new_root)
    if problem == "missing":
        witness.unlink()
    elif problem == "invalid":
        witness.write_text('{"id":"wrong"}', encoding="utf-8")
    elif problem == "malformed":
        witness.write_text("{", encoding="utf-8")
    read = Path.read_text

    def vanish(path, *args, **kwargs):
        if path == witness and problem == "vanished":
            path.unlink()
        return read(path, *args, **kwargs)

    with patch.object(Path, "read_text", vanish), patch.object(journal_module.logger, "error") as error:
        assert carry_pending_character_operations(old_root, new_root) == 0
    assert not receipt.exists()
    assert (journal.path / "00" / "Old" / "facts.json").read_bytes() == b"old"
    assert target.with_name(target.name + ".received").is_file()
    assert witness.exists() == (problem in ("invalid", "malformed"))
    reason = "missing" if problem in ("missing", "vanished") else "invalid"
    error.assert_called_once_with("Keeping character backup %s: %s", journal.path.name, f"{reason} handover witness")


@pytest.mark.unit
@pytest.mark.parametrize("replaced", [False, True])
def test_carried_source_without_directory_inode_requires_a_matching_witness(tmp_path, handover_without_directory_inode, replaced):
    journal, old_root, new_root = handover_without_directory_inode
    with patch.object(journal_module, "_discard_carried_source"):
        assert carry_pending_character_operations(old_root, new_root) == 1
    if replaced:
        journal.path.rename(tmp_path / "original")
        journal.path.mkdir()
        (journal.path / "unique").write_bytes(b"only copy")
    assert carry_pending_character_operations(old_root, new_root) == 0
    if replaced:
        assert (journal.path / "unique").read_bytes() == b"only copy"
    else:
        assert not list((old_root / BACKUP_ROOT_DIRNAME).iterdir())


@pytest.mark.unit
@pytest.mark.parametrize("interruption", ["busy", "crash", "new_file", "new_directory"])
def test_carried_cleanup_retries_only_rmdir_after_removing_witness(handover_without_directory_inode, interruption):
    journal, old_root, new_root = handover_without_directory_inode
    rmdir = Path.rmdir
    blocked = []

    def stop_at_empty_directory(path):
        if path.parent != journal.path.parent:
            return rmdir(path)
        assert not list(path.iterdir())
        blocked.append(path)
        if interruption == "crash":
            raise _ProcessKilled()
        raise PermissionError("directory busy")

    with patch.object(Path, "rmdir", stop_at_empty_directory):
        if interruption == "crash":
            with pytest.raises(_ProcessKilled):
                carry_pending_character_operations(old_root, new_root)
        else:
            assert carry_pending_character_operations(old_root, new_root) == 1
    empty, = blocked
    receipt = journal_module._handover_receipt(journal.path)
    assert receipt.is_file()
    if interruption == "new_file":
        (empty / "unique").write_bytes(b"only copy")
    if interruption == "new_directory":
        journal.path.mkdir()
    assert carry_pending_character_operations(old_root, new_root) == 0
    if interruption == "new_file":
        assert (empty / "unique").read_bytes() == b"only copy"
        assert receipt.is_file()
    elif interruption == "new_directory":
        assert journal.path.is_dir()
    else:
        assert not list((old_root / BACKUP_ROOT_DIRNAME).iterdir())


@pytest.mark.unit
@pytest.mark.parametrize("replaced", [False, True])
def test_carried_cleanup_rechecks_a_locked_witness(handover_without_directory_inode, replaced):
    journal, old_root, new_root = handover_without_directory_inode
    unlink = Path.unlink
    blocked = []

    def stop_before_unlink(path, *args, **kwargs):
        if path.name == journal_module._HANDOVER_WITNESS:
            blocked.append(path)
            raise PermissionError("witness busy")
        return unlink(path, *args, **kwargs)

    with patch.object(Path, "unlink", stop_before_unlink):
        assert carry_pending_character_operations(old_root, new_root) == 1
    witness, = blocked
    if replaced:
        witness.write_text(json.dumps({"id": "a" * 32}), encoding="utf-8")
    assert carry_pending_character_operations(old_root, new_root) == 0
    if replaced:
        assert witness.is_file()
        assert journal_module._handover_receipt(journal.path).is_file()
    else:
        assert not list((old_root / BACKUP_ROOT_DIRNAME).iterdir())


@pytest.mark.unit
@pytest.mark.parametrize("state", ["stale", "malformed", "missing", "pending"])
def test_carried_cleanup_requires_positive_proof_for_this_directory(tmp_path, state):
    _, journal, old_root = _interrupted_rename(tmp_path)
    new_root, _ = _moved_root(tmp_path, old_root)
    with patch.object(journal_module, "_discard_carried_source"):
        assert carry_pending_character_operations(old_root, new_root) == 1
    receipt = journal_module._handover_receipt(journal.path)
    if state == "stale":
        journal.path.rename(tmp_path / "previous")
        journal.path.mkdir()
    elif state == "malformed":
        receipt.write_text("{", encoding="utf-8")
    elif state == "missing":
        receipt.unlink()
    else:
        (journal.path / JOURNAL_FILENAME).write_text('{"state":"active"}', encoding="utf-8")
    kept = journal.path / "unique"
    kept.write_bytes(b"only copy")
    assert carry_pending_character_operations(old_root, new_root) == 0
    assert kept.read_bytes() == b"only copy"


@pytest.mark.unit
def test_closed_or_torn_marker_in_the_old_root_is_not_carried(tmp_path):
    cm, journal, old_root = _interrupted_rename(tmp_path)
    new_root = tmp_path / "moved"
    marker = journal.path / JOURNAL_FILENAME

    marker.write_text('{"schema": "neko.character-operation.v1", "state": "set', encoding="utf-8")
    assert carry_pending_character_operations(old_root, new_root) == 0
    journal_module._close_journal_in_place(journal.path)
    assert json.loads(marker.read_text(encoding="utf-8"))["state"] == "settled"
    assert carry_pending_character_operations(old_root, new_root) == 0
    assert not (new_root / BACKUP_ROOT_DIRNAME / journal.path.name).exists()
    # Should the old root ever be launched from again, the closed journal is simply dropped.
    assert [report["outcome"] for report in recover_pending_character_operations(cm)] == ["discarded"]
    assert (old_root / "memory" / "New" / "facts.json").exists()


@pytest.mark.unit
@pytest.mark.parametrize("failure", ("refused", "launcher dies"))
def test_hand_over_cut_short_before_the_copy_got_its_name_is_finished_later(tmp_path, monkeypatch, failure):
    """The old root already stopped being pending; the staged copy is all there is."""
    cm, journal, old_root = _interrupted_rename(tmp_path)
    new_root, moved_cm = _moved_root(tmp_path, old_root)
    destination = new_root / BACKUP_ROOT_DIRNAME / journal.path.name
    real_replace = os.replace

    def replace(source, target, *args, **kwargs):
        if Path(target) == destination:
            raise PermissionError("locked") if failure == "refused" else _ProcessKilled()
        return real_replace(source, target, *args, **kwargs)

    monkeypatch.setattr(journal_module.os, "replace", replace)
    if failure == "refused":
        assert carry_pending_character_operations(old_root, new_root) == 0
    else:
        with pytest.raises(_ProcessKilled):
            carry_pending_character_operations(old_root, new_root)
    monkeypatch.undo()
    assert not destination.exists()
    # Closed in the old root, and its backups stay until the copy has its name.
    assert _read_journal(journal)["state"] == "settled"
    assert (journal.path / "00" / "Old" / "facts.json").read_text(encoding="utf-8") == "old"
    assert recover_pending_character_operations(moved_cm) == []

    # The application ran in the new root in between.
    written = new_root / "memory" / "Old" / "recent.json"
    written.parent.mkdir(parents=True, exist_ok=True)
    written.write_text("written in between", encoding="utf-8")

    assert carry_pending_character_operations(old_root, new_root) == 1
    assert (destination / JOURNAL_FILENAME).is_file()
    assert not journal.path.exists(), "the old directory goes once the copy is in place"
    assert [report["outcome"] for report in recover_pending_character_operations(moved_cm)] == ["rolled_back"]
    assert (new_root / "memory" / "Old" / "facts.json").read_text(encoding="utf-8") == "old"
    kept = [entry for entry in (new_root / BACKUP_ROOT_DIRNAME).iterdir() if entry.name.startswith(SET_ASIDE_DIR_PREFIX)]
    assert (kept[0] / "memory" / "Old" / "recent.json").read_text(encoding="utf-8") == "written in between"
    assert carry_pending_character_operations(old_root, new_root) == 0


@pytest.mark.unit
def test_staged_copy_waits_until_the_closed_old_marker_is_flushed(tmp_path, monkeypatch):
    """A marker that reads as closed may never have reached the disk: publishing on it lets a power loss revive the journal."""
    cm, journal, old_root = _interrupted_rename(tmp_path)
    new_root, moved_cm = _moved_root(tmp_path, old_root)
    destination = new_root / BACKUP_ROOT_DIRNAME / journal.path.name
    marker = journal.path / JOURNAL_FILENAME
    real_fsync, real_replace = os.fsync, os.replace
    flush = {"fails": True}
    events = []

    def fsync(descriptor):
        on_old_marker = marker.exists() and os.path.samestat(os.fstat(descriptor), os.stat(marker))
        if on_old_marker and flush["fails"]:
            raise OSError("the write did not reach the disk")
        result = real_fsync(descriptor)
        if on_old_marker:
            events.append("old marker flushed")
        return result

    def replace(source, target, *args, **kwargs):
        if Path(target) == destination:
            events.append("copy gets its name")
        return real_replace(source, target, *args, **kwargs)

    monkeypatch.setattr(journal_module.os, "fsync", fsync)
    monkeypatch.setattr(journal_module.os, "replace", replace)

    # Rewritten as closed, but the flush failed: nothing is published on that.
    assert carry_pending_character_operations(old_root, new_root) == 0
    assert _read_journal(journal)["state"] == "settled"
    # Nor by a later call that reads the marker back as closed and still cannot flush it.
    assert carry_pending_character_operations(old_root, new_root) == 0
    assert events == [] and not destination.exists()
    assert (journal.path / "00" / "Old" / "facts.json").read_text(encoding="utf-8") == "old"
    assert recover_pending_character_operations(moved_cm) == []

    flush["fails"] = False
    assert carry_pending_character_operations(old_root, new_root) == 1
    assert events == ["old marker flushed", "copy gets its name"]
    assert not journal.path.exists()
    assert [report["outcome"] for report in recover_pending_character_operations(moved_cm)] == ["rolled_back"]


@pytest.mark.unit
@pytest.mark.parametrize("killed", ("before the copy is whole", "after the copy is whole"))
def test_staged_copy_is_published_without_its_source_only_when_it_is_whole(tmp_path, monkeypatch, killed):
    """The old root may be cleaned while a copy is staged: only the marker of the copy, written last, vouches for it."""
    cm, journal, old_root = _interrupted_rename(tmp_path)
    new_root, moved_cm = _moved_root(tmp_path, old_root)
    destination = new_root / BACKUP_ROOT_DIRNAME / journal.path.name
    staging = destination.with_name(
        destination.name.replace(journal_module.JOURNALED_DIR_TAG, journal_module._CARRYING_DIR_PREFIX, 1)
    )
    real_flush_tree = journal_module._flush_tree

    def flush_tree(path, **kwargs):
        if Path(path) == staging:
            raise _ProcessKilled()
        return real_flush_tree(path, **kwargs)

    def close(_directory):
        raise _ProcessKilled()

    if killed == "before the copy is whole":
        monkeypatch.setattr(journal_module, "_flush_tree", flush_tree)
    else:
        monkeypatch.setattr(journal_module, "_close_journal_in_place", close)
    with pytest.raises(_ProcessKilled):
        carry_pending_character_operations(old_root, new_root)
    monkeypatch.undo()
    assert (staging / "00" / "Old" / "facts.json").exists()
    assert (staging / JOURNAL_FILENAME).exists() == (killed == "after the copy is whole")

    shutil.rmtree(old_root / BACKUP_ROOT_DIRNAME)

    if killed == "before the copy is whole":
        assert carry_pending_character_operations(old_root, new_root) == 0
        assert not destination.exists()
        assert recover_pending_character_operations(moved_cm) == []
    else:
        assert carry_pending_character_operations(old_root, new_root) == 1
        assert not staging.exists()
        assert [report["outcome"] for report in recover_pending_character_operations(moved_cm)] == ["rolled_back"]
        assert (new_root / "memory" / "Old" / "facts.json").read_text(encoding="utf-8") == "old"


@pytest.mark.unit
def test_staged_copy_is_published_only_after_its_own_marker_is_flushed_again(tmp_path, monkeypatch):
    """Its marker can be visible without being on disk, and once the copy has its name nothing flushes it."""
    cm, journal, old_root = _interrupted_rename(tmp_path)
    new_root, moved_cm = _moved_root(tmp_path, old_root)
    destination = new_root / BACKUP_ROOT_DIRNAME / journal.path.name
    staging = destination.with_name(
        destination.name.replace(journal_module.JOURNALED_DIR_TAG, journal_module._CARRYING_DIR_PREFIX, 1)
    )
    real_flush_tree = journal_module._flush_tree
    flush = {"fails": True}

    def flush_tree(path, **kwargs):
        if Path(path) == staging / JOURNAL_FILENAME and flush["fails"]:
            raise OSError("the entry of the marker did not reach the disk")
        return real_flush_tree(path, **kwargs)

    monkeypatch.setattr(journal_module, "_flush_tree", flush_tree)

    # The marker went into the copy, its flush failed: the hand-over stops with the old root still pending.
    assert carry_pending_character_operations(old_root, new_root) == 0
    assert (staging / JOURNAL_FILENAME).exists() and _read_journal(journal)["state"] == "active"
    # The old root is cleaned before the hand-over can be made afresh.
    shutil.rmtree(old_root / BACKUP_ROOT_DIRNAME)

    assert carry_pending_character_operations(old_root, new_root) == 0
    assert staging.exists() and not destination.exists()
    assert recover_pending_character_operations(moved_cm) == []

    flush["fails"] = False
    assert carry_pending_character_operations(old_root, new_root) == 1
    assert [report["outcome"] for report in recover_pending_character_operations(moved_cm)] == ["rolled_back"]


@pytest.mark.unit
def test_old_marker_that_cannot_be_looked_up_is_not_taken_for_gone(tmp_path, monkeypatch):
    """Only a marker that is really absent may go unflushed; a lookup that fails says nothing about it."""
    cm, journal, old_root = _interrupted_rename(tmp_path)
    new_root, _moved_cm = _moved_root(tmp_path, old_root)
    destination = new_root / BACKUP_ROOT_DIRNAME / journal.path.name
    marker = journal.path / JOURNAL_FILENAME
    real_fsync, real_replace, real_lexists = os.fsync, os.replace, os.path.lexists
    refused = {"on": True}
    events = []

    def replace(source, target, *args, **kwargs):
        if Path(target) == destination:
            if refused["on"]:
                raise PermissionError("locked")
            events.append("copy gets its name")
        return real_replace(source, target, *args, **kwargs)

    def fsync(descriptor):
        on_old_marker = real_lexists(marker) and os.path.samestat(os.fstat(descriptor), os.stat(marker))
        result = real_fsync(descriptor)
        if on_old_marker:
            events.append("old marker flushed")
        return result

    def lexists(candidate):
        # What a failing lstat looks like through os.path.lexists.
        return False if Path(candidate) == marker else real_lexists(candidate)

    monkeypatch.setattr(journal_module.os, "replace", replace)
    assert carry_pending_character_operations(old_root, new_root) == 0, "closed in the old root, the copy still staged"
    refused["on"] = False
    monkeypatch.setattr(journal_module.os, "fsync", fsync)
    monkeypatch.setattr(journal_module.os.path, "lexists", lexists)

    assert carry_pending_character_operations(old_root, new_root) == 1
    assert events == ["old marker flushed", "copy gets its name"]


@pytest.mark.unit
def test_recovery_after_a_start_without_the_launcher_keeps_what_was_written_since(tmp_path):
    """A container, or servers started by hand, recover nothing; a later launch must not delete what they wrote."""
    cm, journal, root = _interrupted_rename(tmp_path)
    backup_root = root / BACKUP_ROOT_DIRNAME

    assert journal_module.defer_pending_character_operations(cm) == 1
    assert _read_journal(journal)["recovery_attempts"] == 0, "noted, nothing attempted"
    # The roster still says Old, so that is where the application put her new memory.
    written = root / "memory" / "Old" / "recent.json"
    written.parent.mkdir(parents=True)
    written.write_text("written in between", encoding="utf-8")
    assert journal_module.defer_pending_character_operations(cm) == 0, "one note is enough"

    assert [report["outcome"] for report in recover_pending_character_operations(cm)] == ["rolled_back"]

    assert (root / "memory" / "Old" / "facts.json").read_text(encoding="utf-8") == "old"
    kept = [entry for entry in backup_root.iterdir() if entry.name.startswith(SET_ASIDE_DIR_PREFIX)]
    assert (kept[0] / "memory" / "Old" / "recent.json").read_text(encoding="utf-8") == "written in between"
    assert not list(backup_root.glob("*.deferred")), "the note goes with the journal"


@pytest.mark.unit
def test_noting_pending_journals_skips_closed_ones_and_never_raises(tmp_path):
    cm, journal, root = _interrupted_rename(tmp_path)
    journal_module._close_journal_in_place(journal.path)

    assert journal_module.defer_pending_character_operations(cm) == 0
    assert not list((root / BACKUP_ROOT_DIRNAME).glob("*.deferred"))
    assert journal_module.defer_pending_character_operations(SimpleNamespace(app_docs_dir=None)) == 0
    assert journal_module.defer_pending_character_operations(SimpleNamespace(app_docs_dir=tmp_path / "missing")) == 0
    assert journal_module.defer_pending_character_operations(object()) == 0


@pytest.mark.unit
def test_main_server_puts_its_start_on_record_for_pending_journals():
    """Read as text: importing the server module starts half the application."""
    source = (Path(__file__).resolve().parents[2] / "app" / "main_server" / "__init__.py").read_text(encoding="utf-8")
    startup = source[source.index("async def on_startup():"):source.index('@app.on_event("shutdown")')]
    call = "await asyncio.to_thread(defer_pending_character_operations, _config_manager)"

    assert startup.count(call) == 1
    # Before the early return of a blocked storage start-up: requests are served in that mode too.
    assert startup.index(call) < startup.index("await asyncio.to_thread(get_storage_startup_blocking_reason, _config_manager)")


@pytest.mark.unit
def test_carried_journal_has_its_deferred_note_before_it_becomes_visible(tmp_path, monkeypatch):
    """The launcher may die right after the copy got its name: the note must already be there."""
    cm, journal, old_root = _interrupted_rename(tmp_path)
    new_root = tmp_path / "moved"
    journal_module._leave_deferred_note(journal.path)
    destination = new_root / BACKUP_ROOT_DIRNAME / journal.path.name
    note = destination.with_name(destination.name + ".deferred")
    real_replace = os.replace
    seen = []

    def replace(source, target, *args, **kwargs):
        if Path(target) == destination:
            seen.append(note.exists())
        return real_replace(source, target, *args, **kwargs)

    monkeypatch.setattr(journal_module.os, "replace", replace)

    assert carry_pending_character_operations(old_root, new_root) == 1
    assert seen == [True]
    assert note.exists() and (destination / JOURNAL_FILENAME).is_file()


@pytest.mark.unit
def test_journal_taken_out_of_the_scan_follows_the_migration_and_stays_out(tmp_path):
    cm, journal, old_root = _interrupted_rename(tmp_path)
    new_root = tmp_path / "moved"
    retired = journal_module._retire_directory(journal.path)
    assert retired != journal.path

    assert carry_pending_character_operations(old_root, new_root) == 0

    moved = new_root / BACKUP_ROOT_DIRNAME / retired.name
    assert (moved / "00" / "Old" / "facts.json").read_text(encoding="utf-8") == "old"
    assert not retired.exists()
    moved_cm = SimpleNamespace(app_docs_dir=new_root, memory_dir=new_root / "memory", project_memory_dir=None)
    assert recover_pending_character_operations(moved_cm) == []
    assert (moved / JOURNAL_FILENAME).is_file()


@pytest.mark.unit
@pytest.mark.parametrize("prefix", ["neko-rename-character-", "neko-delete-character-", "set-aside-", "unwritable-"])
@pytest.mark.parametrize("interruption", ["copy", "publish", "cleanup", "changed_source", "changed_target"])
def test_cross_volume_rescue_copy_retries_without_losing_files(tmp_path, monkeypatch, prefix, interruption):
    from utils.storage import migration

    old_root, new_root = tmp_path / "old", tmp_path / "new"
    source = old_root / BACKUP_ROOT_DIRNAME / (prefix + "example")
    target = new_root / BACKUP_ROOT_DIRNAME / source.name
    (source / "memory").mkdir(parents=True)
    (source / "memory" / "facts.json").write_bytes(b"history")
    (source / "face.png").write_bytes(b"face")
    publish = migration.move_entry_without_overwrite
    copytree = shutil.copytree
    unlink = Path.unlink
    interrupted = []

    def cross_volume(src, dst, **kwargs):
        if src == source and dst == target:
            raise OSError(errno.EXDEV, "cross-device link")
        publish(src, dst, **kwargs)
        if dst == target and interruption == "publish" and not interrupted:
            interrupted.append(True)
            raise _ProcessKilled()

    def copy(src, dst, *args, **kwargs):
        if Path(src) == source and interruption == "copy" and not interrupted:
            Path(dst).mkdir()
            (Path(dst) / "face.png").write_bytes(b"part")
            interrupted.append(True)
            raise _ProcessKilled()
        return copytree(src, dst, *args, **kwargs)

    def remove(path, *args, **kwargs):
        result = unlink(path, *args, **kwargs)
        if source in path.parents and not interrupted:
            interrupted.append(True)
            raise _ProcessKilled()
        return result

    monkeypatch.setattr(migration, "move_entry_without_overwrite", cross_volume)
    with patch.object(shutil, "copytree", copy), patch.object(Path, "unlink", remove), pytest.raises(_ProcessKilled):
        carry_pending_character_operations(old_root, new_root)
    assert target.exists() == (interruption != "copy")
    if interruption == "changed_source":
        (source / "later").write_bytes(b"new data")
    if interruption == "changed_target":
        remaining, = [p for p in source.rglob("*") if p.is_file()]
        counterpart = target / remaining.relative_to(source)
        counterpart.write_bytes(b"edited")
    assert carry_pending_character_operations(old_root, new_root) == 0
    if interruption == "changed_target":
        assert remaining.read_bytes() in (b"history", b"face")
        assert counterpart.read_bytes() == b"edited"
    elif interruption == "changed_source":
        assert (source / "later").read_bytes() == b"new data"
    else:
        assert not list(source.parent.iterdir())
        assert list(target.parent.iterdir()) == [target]
        assert (target / "memory" / "facts.json").read_bytes() == b"history"
        assert (target / "face.png").read_bytes() == b"face"


@pytest.mark.unit
@pytest.mark.parametrize("change", ["alias", "different", "case", "later_write", "later_edit"])
def test_rescue_cleanup_never_discards_unverified_files(tmp_path, monkeypatch, change):
    source = tmp_path / "old" / BACKUP_ROOT_DIRNAME / "set-aside-test"
    target = tmp_path / "new" / BACKUP_ROOT_DIRNAME / source.name
    source.mkdir(parents=True)
    (source / "face.png").write_bytes(b"face")
    (source / "facts.json").write_bytes(b"memory")
    if change == "alias":
        journal_module._carry_rescue_directory(source, source)
        assert (source / "face.png").read_bytes() == b"face"
        assert (source / "facts.json").read_bytes() == b"memory"
        return
    shutil.copytree(source, target)
    if change == "different":
        (target / "face.png").write_bytes(b"other")
    elif change == "case":
        (target / "face.png").rename(target / "Face.png")
    else:
        unlink = Path.unlink

        def write_while_removing(path, *args, **kwargs):
            result = unlink(path, *args, **kwargs)
            if path.parent == source:
                remaining, = source.iterdir()
                if change == "later_write":
                    remaining.write_bytes(b"later")
                else:
                    (target / remaining.name).write_bytes(b"later")
            return result

        monkeypatch.setattr(Path, "unlink", write_while_removing)
    assert carry_pending_character_operations(tmp_path / "old", tmp_path / "new") == 0
    if change in ("different", "case"):
        assert (source / "face.png").read_bytes() == b"face"
        assert (source / "facts.json").read_bytes() == b"memory"
        if change == "case":
            assert "Face.png" in os.listdir(target)
        else:
            assert (target / "face.png").read_bytes() == b"other"
    else:
        kept, = source.iterdir()
        original = b"face" if kept.name == "face.png" else b"memory"
        assert kept.read_bytes() == (b"later" if change == "later_write" else original)
        assert (target / kept.name).read_bytes() == (original if change == "later_write" else b"later")


@pytest.mark.unit
@pytest.mark.parametrize("present", [False, True])
def test_rescue_empty_destination_explains_safe_retry(tmp_path, capsys, present):
    source = tmp_path / "old" / BACKUP_ROOT_DIRNAME / "set-aside-example"
    target = tmp_path / "new" / BACKUP_ROOT_DIRNAME / source.name
    source.mkdir(parents=True)
    target.mkdir(parents=True)
    (source / "face.png").write_bytes(b"original")
    if present:
        (target / "other").write_bytes(b"other")
    carry_pending_character_operations(tmp_path / "old", tmp_path / "new")
    message = capsys.readouterr().out
    assert (source / "face.png").read_bytes() == b"original"
    if present:
        assert (target / "other").read_bytes() == b"other"
        assert "empty destination" not in message
    else:
        assert not list(target.iterdir())
        assert str(source) in message and str(target) in message
        assert "empty destination" in message and "restart" in message


@pytest.mark.unit
@pytest.mark.parametrize("prefix", ["set-aside-partial-", ".rescue-partial-"])
def test_target_rescue_cleanup_outlives_missing_source_root(tmp_path, prefix):
    root = tmp_path / "new" / BACKUP_ROOT_DIRNAME
    complete = root / "set-aside-example"
    complete.mkdir(parents=True)
    (complete / "face.png").write_bytes(b"original")
    duplicate = root / (prefix + "duplicate")
    shutil.copytree(complete, duplicate / "copy")
    unique = root / (prefix + "unique") / "copy" / "face.png"
    unique.parent.mkdir(parents=True)
    unique.write_bytes(b"only copy")
    reservation = root / "neko-rename-character-reserved"
    reservation.mkdir()
    marker = root / (journal_module._RESCUE_RESERVATION + reservation.name)
    marker.write_text(json.dumps(journal_module._reservation_identity(reservation.name, reservation.lstat())))

    assert carry_pending_character_operations(tmp_path / "missing", tmp_path / "new") == 0
    assert not duplicate.exists()
    assert not reservation.exists() and not marker.exists()
    assert unique.read_bytes() == b"only copy"
    assert (complete / "face.png").read_bytes() == b"original"
    assert not (tmp_path / "missing").exists()


@pytest.mark.unit
@pytest.mark.skipif(os.name != "nt", reason="Windows read-only file deletion")
@pytest.mark.parametrize("interrupt", [False, True])
def test_rescue_read_only_file_cleanup(tmp_path, interrupt):
    source = tmp_path / "old" / BACKUP_ROOT_DIRNAME / "set-aside-example"
    target = tmp_path / "new" / BACKUP_ROOT_DIRNAME / source.name
    source.mkdir(parents=True)
    original = source / "face.png"
    copied = target / "face.png"
    original.write_bytes(b"face")
    original.chmod(stat.S_IREAD)
    shutil.copytree(source, target)
    try:
        if interrupt:
            unlink = Path.unlink

            def busy(path, *args, **kwargs):
                if path == original and path.stat().st_mode & stat.S_IWRITE:
                    raise _ProcessKilled()
                return unlink(path, *args, **kwargs)

            with patch.object(Path, "unlink", busy), pytest.raises(_ProcessKilled):
                carry_pending_character_operations(tmp_path / "old", tmp_path / "new")
            assert not original.stat().st_mode & stat.S_IWRITE
            assert original.read_bytes() == b"face"
        carry_pending_character_operations(tmp_path / "old", tmp_path / "new")
        assert not source.exists()
        assert copied.read_bytes() == b"face"
        assert not copied.stat().st_mode & stat.S_IWRITE
    finally:
        for path in (original, copied):
            if path.exists():
                path.chmod(stat.S_IREAD | stat.S_IWRITE)


@pytest.mark.unit
@pytest.mark.skipif(os.name != "posix", reason="POSIX directory write permissions")
@pytest.mark.parametrize("interrupt", [False, True])
def test_cross_volume_rescue_read_only_directory_with_link(tmp_path, monkeypatch, interrupt):
    from utils.storage import migration

    source = tmp_path / "old" / BACKUP_ROOT_DIRNAME / "neko-delete-character-saved"
    target = tmp_path / "new" / BACKUP_ROOT_DIRNAME / source.name
    folder = source / "readonly"
    folder.mkdir(parents=True)
    (folder / "link").symlink_to("absent")
    publish = migration.move_entry_without_overwrite

    def cross_volume(src, dst, **kwargs):
        if src == source:
            raise OSError(errno.EXDEV, "cross-device link")
        publish(src, dst, **kwargs)

    monkeypatch.setattr(migration, "move_entry_without_overwrite", cross_volume)
    folder.chmod(0o555)
    source.chmod(0o555)
    try:
        if interrupt:
            unlink = Path.unlink

            def busy(path, *args, **kwargs):
                if path == folder / "link":
                    if folder.stat().st_mode & stat.S_IWUSR:
                        raise _ProcessKilled()
                    raise PermissionError("read-only")
                return unlink(path, *args, **kwargs)

            with patch.object(Path, "unlink", busy), pytest.raises(_ProcessKilled):
                carry_pending_character_operations(tmp_path / "old", tmp_path / "new")
            assert stat.S_IMODE(folder.stat().st_mode) == 0o555
            assert (folder / "link").is_symlink()
        carry_pending_character_operations(tmp_path / "old", tmp_path / "new")
        assert not source.exists()
        assert os.readlink(target / "readonly" / "link") == "absent"
        assert stat.S_IMODE(target.stat().st_mode) == 0o555
        assert stat.S_IMODE((target / "readonly").stat().st_mode) == 0o555
    finally:
        for directory in (source, folder, target, target / "readonly"):
            if directory.is_dir():
                directory.chmod(0o755)


@pytest.mark.unit
@pytest.mark.parametrize("cross_volume", [False, True])
@pytest.mark.parametrize("change", ["none", "written", "replaced"])
def test_rescue_reservation_only_reclaims_its_own_empty_directory(tmp_path, cross_volume, change):
    from utils.storage import migration

    source = tmp_path / "old" / BACKUP_ROOT_DIRNAME / "neko-delete-character-saved"
    target = tmp_path / "new" / BACKUP_ROOT_DIRNAME / source.name
    source.mkdir(parents=True)
    (source / "face.png").write_bytes(b"original")

    def reserve_then_stop(src, dst, *, reserved=None):
        if cross_volume and src == source:
            raise OSError(errno.EXDEV, "cross-device link")
        dst.mkdir()
        if reserved:
            reserved(dst.lstat())
        raise _ProcessKilled()

    with patch.object(migration, "move_entry_without_overwrite", reserve_then_stop), pytest.raises(_ProcessKilled):
        carry_pending_character_operations(tmp_path / "old", tmp_path / "new")
    assert not list(target.iterdir())
    if change == "written":
        (target / "new").write_bytes(b"later")
    elif change == "replaced":
        target.rename(tmp_path / "previous")
        target.mkdir()
    carry_pending_character_operations(tmp_path / "old", tmp_path / "new")
    if change == "none":
        assert not source.exists()
        assert (target / "face.png").read_bytes() == b"original"
    else:
        assert (source / "face.png").read_bytes() == b"original"
        if change == "written":
            assert (target / "new").read_bytes() == b"later"
        else:
            assert not list(target.iterdir())
    assert list(target.parent.iterdir()) == [target]


@pytest.mark.unit
@pytest.mark.parametrize("failure", ["file", "directory"])
def test_existing_rescue_copy_requires_full_sync_before_cleanup(tmp_path, failure):
    source = tmp_path / "old" / BACKUP_ROOT_DIRNAME / "neko-delete-character-saved"
    target = tmp_path / "new" / BACKUP_ROOT_DIRNAME / source.name
    (source / "memory").mkdir(parents=True)
    (source / "memory" / "facts.json").write_bytes(b"history")
    (source / "face.png").write_bytes(b"face")
    shutil.copytree(source, target)
    blocked = target / "memory"
    if failure == "file":
        blocked /= "facts.json"
    flush = getattr(journal_module, "_flush_" + failure)

    def busy(path):
        if path == blocked:
            raise PermissionError("sync busy")
        flush(path)

    with patch.object(journal_module, "_flush_" + failure, busy):
        carry_pending_character_operations(tmp_path / "old", tmp_path / "new")
    assert (source / "face.png").read_bytes() == b"face"
    assert (source / "memory" / "facts.json").read_bytes() == b"history"
    carry_pending_character_operations(tmp_path / "old", tmp_path / "new")
    assert not source.exists()
    assert (target / "memory" / "facts.json").read_bytes() == b"history"


@pytest.mark.unit
@pytest.mark.parametrize("prefix", ["set-aside-partial-", ".rescue-partial-"])
@pytest.mark.parametrize("location", ["source", "target"])
def test_rescue_staging_left_by_hard_exit_is_not_a_backup(tmp_path, prefix, location):
    source = tmp_path / "old" / BACKUP_ROOT_DIRNAME
    target = tmp_path / "new" / BACKUP_ROOT_DIRNAME
    kept = source / "set-aside-actual"
    kept.mkdir(parents=True)
    (kept / "face.png").write_bytes(b"face")
    (kept / "facts.json").write_bytes(b"history")
    # Simulate a hard exit that never called TemporaryDirectory.__exit__.
    root = source if location == "source" else target
    stale = root / (prefix + "abcdefgh")
    (stale / "copy").mkdir(parents=True)
    (stale / "copy" / "face.png").write_bytes(b"face")
    carry_pending_character_operations(tmp_path / "old", tmp_path / "new")
    assert not list(source.iterdir())
    assert list(target.iterdir()) == [target / kept.name]
    assert (target / kept.name / "facts.json").read_bytes() == b"history"


@pytest.mark.unit
@pytest.mark.parametrize("prefix", ["set-aside-partial-", ".rescue-partial-"])
def test_rescue_staging_name_alone_never_authorizes_deletion(tmp_path, prefix):
    source = tmp_path / "old" / BACKUP_ROOT_DIRNAME
    unique = source / (prefix + "abcdefgh") / "copy" / "face.png"
    unique.parent.mkdir(parents=True)
    unique.write_bytes(b"only copy")
    carry_pending_character_operations(tmp_path / "old", tmp_path / "new")
    assert unique.read_bytes() == b"only copy"
    assert not (tmp_path / "new" / BACKUP_ROOT_DIRNAME / unique.parent.parent.name).exists()


@pytest.mark.unit
@pytest.mark.parametrize("changed", [False, True])
def test_cross_volume_rescue_symlinks_are_preserved_without_following(tmp_path, monkeypatch, changed):
    from utils.storage import migration

    source = tmp_path / "old" / BACKUP_ROOT_DIRNAME / "neko-rename-character-saved"
    target = tmp_path / "new" / BACKUP_ROOT_DIRNAME / source.name
    source.mkdir(parents=True)
    external = tmp_path / "outside"
    external.mkdir()
    (external / "facts.json").write_bytes(b"private")
    try:
        (source / "folder").symlink_to(external, target_is_directory=True)
        (source / "absent").symlink_to("missing-file")
        (source / "absent-folder").symlink_to("missing-directory", target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"symlink creation unavailable: {exc}")
    publish = migration.move_entry_without_overwrite
    real_flush = journal_module._flush_file
    flushed = []

    def cross_volume(src, dst, **kwargs):
        if src == source:
            raise OSError(errno.EXDEV, "different volume")
        publish(src, dst, **kwargs)
        raise _ProcessKilled()

    def flush(path):
        flushed.append(path)
        real_flush(path)

    monkeypatch.setattr(migration, "move_entry_without_overwrite", cross_volume)
    monkeypatch.setattr(journal_module, "_flush_file", flush)
    with pytest.raises(_ProcessKilled):
        carry_pending_character_operations(tmp_path / "old", tmp_path / "new")
    for name in ("folder", "absent", "absent-folder"):
        assert (target / name).is_symlink()
        assert os.readlink(target / name) == os.readlink(source / name)
    if changed:
        (target / "absent").unlink()
        (target / "absent").symlink_to("different")
    carry_pending_character_operations(tmp_path / "old", tmp_path / "new")
    assert source.exists() == changed
    assert (external / "facts.json").read_bytes() == b"private"
    assert not any(path.name == "facts.json" for path in flushed)


@pytest.mark.unit
def test_carrying_journals_never_raises(tmp_path):
    assert carry_pending_character_operations(tmp_path / "missing", tmp_path / "other") == 0
    assert carry_pending_character_operations(tmp_path, tmp_path) == 0
    assert carry_pending_character_operations(object(), tmp_path) == 0


def _launcher_for_carrying(monkeypatch, tmp_path, *, current_root, migration_result, checkpoint):
    from launcher_core import runtime as launcher

    calls = []
    config_manager = SimpleNamespace(app_docs_dir=current_root)
    for key in ("NEKO_STORAGE_SELECTED_ROOT", "NEKO_STORAGE_ANCHOR_ROOT", "NEKO_STORAGE_CLOUDSAVE_ROOT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(launcher, "reset_config_manager_cache", lambda: None)
    monkeypatch.setattr(launcher, "get_config_manager", lambda _app_name, **_kwargs: config_manager)
    monkeypatch.setattr(launcher, "recover_pending_character_operations", lambda _manager: [])
    monkeypatch.setattr(
        launcher, "carry_pending_character_operations",
        lambda source, target, *, story_package_fingerprints: calls.append((str(source), str(target))) or 0,
    )
    monkeypatch.setattr(launcher, "run_pending_storage_migration", lambda _manager: migration_result)
    monkeypatch.setattr(launcher, "load_storage_migration", lambda _manager, **_kwargs: checkpoint)
    layout = {
        "selected_root": str(current_root),
        "anchor_root": str(tmp_path),
        "cloudsave_root": str(tmp_path / "cloudsave"),
        "source": "policy",
    }
    monkeypatch.setattr(launcher, "resolve_storage_layout", lambda _manager: layout)
    monkeypatch.setattr(launcher, "export_storage_layout_to_env", lambda _layout: None)
    launcher._resolve_storage_layout_for_launch()
    return calls


@pytest.mark.unit
def test_launcher_carries_journals_when_the_migration_completes(monkeypatch, tmp_path):
    old_root, new_root = tmp_path / "old", tmp_path / "new"
    calls = _launcher_for_carrying(
        monkeypatch, tmp_path, current_root=new_root,
        migration_result={"attempted": True, "completed": True, "source_root": str(old_root), "target_root": str(new_root)},
        checkpoint=None,
    )
    assert calls == [(str(old_root), str(new_root))]


@pytest.mark.unit
@pytest.mark.parametrize("resumed", [False, True])
def test_launcher_keeps_source_journals_after_accepting_existing_target(monkeypatch, tmp_path, resumed):
    old_root, new_root = tmp_path / "old", tmp_path / "new"
    checkpoint = {
        "status": "completed", "source_root": str(old_root), "target_root": str(new_root),
        "accepted_existing_target": True,
    }
    calls = _launcher_for_carrying(
        monkeypatch, tmp_path, current_root=new_root,
        migration_result={"attempted": resumed, "completed": resumed, "payload": checkpoint,
                          "source_root": str(old_root), "target_root": str(new_root)},
        checkpoint=checkpoint,
    )
    assert calls == []


@pytest.mark.unit
def test_launcher_tries_the_carry_again_on_launches_after_the_migration(monkeypatch, tmp_path):
    """The launch that committed the migration may have died before the carry, or the carry failed."""
    old_root, new_root = tmp_path / "old", tmp_path / "new"
    calls = _launcher_for_carrying(
        monkeypatch, tmp_path, current_root=new_root,
        migration_result={"attempted": False, "completed": False},
        checkpoint={"status": "completed", "retained_source_root": str(old_root), "target_root": str(new_root)},
    )
    assert calls == [(str(old_root), str(new_root))]


@pytest.mark.unit
@pytest.mark.parametrize(
    "checkpoint",
    (
        None,
        {"status": "pending", "source_root": "old", "target_root": "new"},
        # A completed migration into some other root: nothing is carried into this one.
        {"status": "completed", "source_root": "old", "target_root": "elsewhere"},
    ),
)
def test_launcher_carries_nothing_without_a_completed_migration_into_this_root(monkeypatch, tmp_path, checkpoint):
    if checkpoint is not None:
        checkpoint = {
            **checkpoint,
            "source_root": str(tmp_path / checkpoint["source_root"]),
            "target_root": str(tmp_path / checkpoint["target_root"]),
        }
    calls = _launcher_for_carrying(
        monkeypatch, tmp_path, current_root=tmp_path / "new",
        migration_result={"attempted": False, "completed": False},
        checkpoint=checkpoint,
    )
    assert calls == []


@pytest.mark.unit
def test_launcher_survives_a_recovery_that_raises(monkeypatch, capsys):
    from launcher_core import runtime as launcher

    def explode(_manager):
        raise RuntimeError("boom")

    monkeypatch.setattr(launcher, "recover_pending_character_operations", explode)

    launcher._recover_interrupted_character_operations(SimpleNamespace())

    assert "character operation recovery failed" in capsys.readouterr().out
