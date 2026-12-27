# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Character rename / delete / create endpoints carry the visit data along (OD-13, PR-09b).

Real ``characters_router.crud`` on a config manager rooted in ``tmp_path``
(never the real runtime root).
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from main_logic.visit import char_lifecycle as lc
from main_logic.visit.spool import VisitSpool
from main_logic.visit.subjects import add_roster_marker_item, set_roster_marker
from main_routers.visit_router import character_hooks, persona, runtime
from tests.unit.test_character_uid import _backfilled_manager, _DummyRequest, _init_router_state
from tests.unit.visit_memory_test_helpers import PEER_X, ln, make_visit, seed_roster, vid
from utils import character_memory
from utils.config_manager import get_character_uid

# Renaming and deleting a character call the memory server; see the fixture.
pytestmark = pytest.mark.usefixtures("no_sibling_services")


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    runtime._reset_for_tests()
    monkeypatch.setattr(character_memory, "character_config_mutation_lock", asyncio.Lock())
    yield
    runtime._reset_for_tests()


@pytest.fixture
def env(tmp_path, monkeypatch):
    cm, path = _backfilled_manager(tmp_path, {"Current": {"昵称": "Current"}, "Old": {"昵称": "Old"},
                                              "Other": {"昵称": "Other"}})
    config_dir = Path(cm.config_dir)
    # Visit personas are stored by uid under config_dir/visit_persona; point to the same temporary configuration directory
    monkeypatch.setattr(persona._hooks, "config_dir", lambda: config_dir)
    with patch("utils.config_manager._config_manager", cm):
        yield cm, path, config_dir


def _uid(cm, name):
    return get_character_uid(cm.load_characters()["猫娘"][name])


def _result(response):
    status = getattr(response, "status_code", 200)
    body = response if isinstance(response, dict) else json.loads(bytes(response.body))
    return status, body


def _crud(cm, reload_ok=True):
    crud = _init_router_state(cm)
    return crud, (patch.object(crud, "release_memory_server_character", AsyncMock(return_value=True)),
                  patch.object(crud, "notify_memory_server_reload", AsyncMock(return_value=reload_ok)))


async def _rename(cm, old, new, reload_ok=True):
    crud, (a, b) = _crud(cm, reload_ok)
    with a, b:
        return _result(await crud.rename_catgirl(old, _DummyRequest({"new_name": new})))


async def _delete(cm, name, reload_ok=True):
    crud, (a, b) = _crud(cm, reload_ok)
    with a, b:
        return _result(await crud.delete_catgirl(name))


async def _add(cm, name):
    crud, (a, b) = _crud(cm)
    with a, b:
        return _result(await crud.add_catgirl(_DummyRequest({"档案名": name, "昵称": name})))


def _peers(config_dir) -> dict:
    return json.loads((config_dir / "visit_peers.json").read_text(encoding="utf-8"))


async def _seed(cm, config_dir, name="Old"):
    uid = _uid(cm, name)
    roster = await seed_roster(config_dir, own_char=name)
    await make_visit(config_dir, vid(1), [ln(1)], own_char=name, own_char_uid=uid)
    persona_path = config_dir / "visit_persona" / f"{uid}.json"
    persona_path.parent.mkdir(parents=True, exist_ok=True)
    persona_path.write_text("{}", encoding="utf-8")
    return roster, uid, persona_path


# ── Renaming ──────────────────────────────────────────────────────────────


async def test_rename_without_visit_data_is_unchanged(env):
    cm, _path, config_dir = env
    status, body = await _rename(cm, "Old", "New")
    assert status == 200 and body["success"] is True and "partial_success" not in body
    assert not (config_dir / "visit_peers.json").exists()


@pytest.mark.parametrize("existing,requested", [("Neko", "neko"), ("Cafe\u0301", "Café")])
async def test_profile_name_collisions_are_handled_before_memory_mutation(tmp_path, existing, requested):
    occupied_suffix = f"{existing}(1)"
    cm, path = _backfilled_manager(tmp_path, {
        "Old": {}, existing: {}, occupied_suffix: {},
    })
    with patch("utils.config_manager._config_manager", cm):
        crud, (release, reload) = _crud(cm)
        before = path.read_bytes()
        with release as release_memory, reload as reload_memory:
            status, body = _result(await crud.rename_catgirl("Old", _DummyRequest({"new_name": requested})))
            assert status == 400 and body["error"] == "新档案名已存在"
            release_memory.assert_not_awaited()
            reload_memory.assert_not_awaited()
            assert path.read_bytes() == before

        status, body = await _add(cm, requested)
        assert status == 200 and body["character_name"] == f"{requested}(2)"
        assert _uid(cm, body["character_name"]) != _uid(cm, existing)


async def test_create_refuses_collision_suffix_exceeding_name_limit(tmp_path):
    from utils.character_name import PROFILE_NAME_MAX_UNITS

    name = "A" * PROFILE_NAME_MAX_UNITS
    cm, path = _backfilled_manager(tmp_path, {name: {}})
    before = path.read_bytes()
    with patch("utils.config_manager._config_manager", cm):
        status, body = await _add(cm, name.lower())
    assert status == 400 and "档案名长度" in body["error"]
    assert path.read_bytes() == before


async def test_case_only_rename_keeps_character_identity(env):
    cm, _, _ = env
    uid = _uid(cm, "Old")
    status, body = await _rename(cm, "Old", "OLD")
    assert status == 200 and body["success"]
    assert _uid(cm, "OLD") == uid


@pytest.mark.parametrize("mode", ["both", "meta_only"])
async def test_case_only_rename_migrates_card_face_and_meta_without_conflict_backup(env, mode):
    cm, _, _ = env
    uid = _uid(cm, "Old")
    cm.card_faces_dir.mkdir(parents=True, exist_ok=True)
    old_meta = cm.card_face_meta_path("Old")
    new_meta = cm.card_face_meta_path("OLD")
    meta_bytes = b'{"author":"tester"}'
    old_meta.write_bytes(meta_bytes)
    case_insensitive_fs = new_meta.exists()

    old_face = cm.card_faces_dir / "Old.png"
    new_face = cm.card_faces_dir / "OLD.png"
    face_bytes = b"fake-png-bytes"
    if mode == "both":
        old_face.write_bytes(face_bytes)

    status, body = await _rename(cm, "Old", "OLD")
    assert status == 200 and body["success"] is True
    assert _uid(cm, "OLD") == uid

    names = set(os.listdir(cm.card_faces_dir))
    assert not any("conflict-" in name for name in names)
    assert not any(name.startswith(".neko_rename_") for name in names)
    assert new_meta.name in names
    assert new_meta.read_bytes() == meta_bytes
    if case_insensitive_fs:
        assert old_meta.name not in names
    if mode == "both":
        assert new_face.name in names
        assert new_face.read_bytes() == face_bytes
        if case_insensitive_fs:
            assert old_face.name not in names


async def test_rename_keeps_conflict_backup_for_distinct_existing_card_face(env):
    cm, _, _ = env
    cm.card_faces_dir.mkdir(parents=True, exist_ok=True)
    (cm.card_faces_dir / "Old.png").write_bytes(b"old-face")
    (cm.card_faces_dir / "New.png").write_bytes(b"preexisting-new-face")

    status, body = await _rename(cm, "Old", "New")
    assert status == 200 and body["success"] is True
    assert (cm.card_faces_dir / "New.png").read_bytes() == b"old-face"
    assert not any(p.name.startswith(".neko_rename_") for p in cm.card_faces_dir.iterdir())
    backups = [p for p in cm.card_faces_dir.iterdir() if p.name.startswith("New.png.conflict-") and p.name.endswith(".bak")]
    assert len(backups) == 1
    assert backups[0].read_bytes() == b"preexisting-new-face"


@pytest.mark.parametrize("asset_kind", ["face", "meta"])
async def test_rename_rejects_source_symlink_targeting_destination_card_asset(env, asset_kind):
    cm, path, _ = env
    cm.card_faces_dir.mkdir(parents=True, exist_ok=True)
    if asset_kind == "face":
        old_asset = cm.card_faces_dir / "Old.png"
        new_asset = cm.card_faces_dir / "New.png"
    else:
        old_asset = cm.card_face_meta_path("Old")
        new_asset = cm.card_face_meta_path("New")

    target_bytes = b"target-real-bytes"
    new_asset.write_bytes(target_bytes)
    try:
        old_asset.symlink_to(new_asset.name)
    except OSError as exc:
        pytest.skip(f"symlinks unsupported on this platform: {exc}")

    before = path.read_bytes()
    with patch("utils.config_manager._config_manager", cm):
        crud, (release, reload) = _crud(cm)
        with release as release_memory, reload as reload_memory:
            status, body = _result(await crud.rename_catgirl("Old", _DummyRequest({"new_name": "New"})))
            assert status == 400
            assert "符号链接" in body["error"]
            release_memory.assert_not_awaited()
            reload_memory.assert_not_awaited()

    assert path.read_bytes() == before
    assert old_asset.is_symlink() and not new_asset.is_symlink()
    assert new_asset.read_bytes() == target_bytes
    names = os.listdir(cm.card_faces_dir)
    assert not any(name.startswith(".neko_rename_") or "conflict-" in name for name in names)

    backup_asset = cm.card_faces_dir / f"{new_asset.name}.conflict-test.bak"
    with pytest.raises(ValueError, match="symlink"):
        crud._migrate_renamed_card_file_sync(old_asset, new_asset, backup_asset)
    assert old_asset.is_symlink() and not new_asset.is_symlink()
    assert new_asset.read_bytes() == target_bytes


@pytest.mark.parametrize("target_name", ["New", "OLD"])
async def test_rename_hardlinked_card_assets_uses_conflict_backup_without_temp_residue(env, target_name):
    cm, _, _ = env
    uid = _uid(cm, "Old")
    cm.card_faces_dir.mkdir(parents=True, exist_ok=True)
    old_face = cm.card_faces_dir / "Old.png"
    new_face = cm.card_faces_dir / f"{target_name}.png"
    old_meta = cm.card_face_meta_path("Old")
    new_meta = cm.card_face_meta_path(target_name)
    face_bytes = b"hardlinked-face-bytes"
    meta_bytes = b'{"author":"hardlink"}'
    old_face.write_bytes(face_bytes)
    old_meta.write_bytes(meta_bytes)
    if target_name == "OLD" and new_meta.exists():
        pytest.skip("case-only distinct hard links require case-sensitive filesystem")
    try:
        os.link(old_face, new_face)
        os.link(old_meta, new_meta)
    except OSError as exc:
        pytest.skip(f"hard links unsupported on this platform: {exc}")

    status, body = await _rename(cm, "Old", target_name)
    assert status == 200 and body["success"] is True
    assert _uid(cm, target_name) == uid

    names = set(os.listdir(cm.card_faces_dir))
    assert not any(name.startswith(".neko_rename_") for name in names)
    assert old_face.name not in names
    assert old_meta.name not in names
    assert new_face.read_bytes() == face_bytes
    assert new_meta.read_bytes() == meta_bytes
    face_backups = [
        p for p in cm.card_faces_dir.iterdir()
        if p.name.startswith(f"{new_face.name}.conflict-") and p.name.endswith(".bak")
    ]
    meta_backups = [
        p for p in cm.card_faces_dir.iterdir()
        if p.name.startswith(f"{target_name}.conflict-") and p.name.endswith(".bak.json")
    ]
    assert len(face_backups) == 1 and face_backups[0].read_bytes() == face_bytes
    assert len(meta_backups) == 1 and meta_backups[0].read_bytes() == meta_bytes


async def test_rename_and_delete_refuse_corrupt_characters_json_without_overwriting_disk(tmp_path):
    cm, path = _backfilled_manager(tmp_path / "entry", {"Current": {"昵称": "Current"}, "Old": {"昵称": "Old"}})
    assert cm.load_characters()["猫娘"]["Old"]
    path.write_bytes(b"{corrupt")

    with patch("utils.config_manager._config_manager", cm), patch.object(
        cm, "save_characters", wraps=cm.save_characters
    ) as save_spy:
        crud, (release, reload) = _crud(cm)
        with release, reload:
            rename_status, _ = _result(await crud.rename_catgirl("Old", _DummyRequest({"new_name": "New"})))
            delete_status, _ = _result(await crud.delete_catgirl("Old"))
            assert rename_status == 500
            assert delete_status == 500
            save_spy.assert_not_called()
    assert path.read_bytes() == b"{corrupt"

    cm2, path2 = _backfilled_manager(
        tmp_path / "post_preflight_rename",
        {"Current": {"昵称": "Current"}, "Old": {"昵称": "Old"}},
    )
    (Path(cm2.memory_dir) / "Old").mkdir(parents=True, exist_ok=True)
    (Path(cm2.memory_dir) / "Old" / "facts.json").write_text('["keep-me"]', encoding="utf-8")

    async def corrupt_during_release(*_args, **_kwargs):
        path2.write_bytes(b"{corrupt")
        return True

    with patch("utils.config_manager._config_manager", cm2), patch.object(
        cm2, "save_characters", wraps=cm2.save_characters
    ) as save_spy2:
        crud2, (_, reload2) = _crud(cm2)
        with patch.object(crud2, "release_memory_server_character", side_effect=corrupt_during_release), reload2:
            status2, _ = _result(await crud2.rename_catgirl("Old", _DummyRequest({"new_name": "New"})))
            assert status2 == 500
            save_spy2.assert_not_called()
    assert path2.read_bytes() == b"{corrupt"
    assert (Path(cm2.memory_dir) / "Old" / "facts.json").read_text(encoding="utf-8") == '["keep-me"]'

    cm3, path3 = _backfilled_manager(
        tmp_path / "post_preflight_delete",
        {"Current": {"昵称": "Current"}, "Old": {"昵称": "Old"}},
    )
    (Path(cm3.memory_dir) / "Old").mkdir(parents=True, exist_ok=True)
    (Path(cm3.memory_dir) / "Old" / "facts.json").write_text('["keep-delete"]', encoding="utf-8")

    async def corrupt_during_delete_release(*_args, **_kwargs):
        path3.write_bytes(b"{corrupt")
        return True

    with patch("utils.config_manager._config_manager", cm3), patch.object(
        cm3, "save_characters", wraps=cm3.save_characters
    ) as save_spy3:
        crud3, (_, reload3) = _crud(cm3)
        with patch.object(crud3, "release_memory_server_character", side_effect=corrupt_during_delete_release), reload3:
            status3, _ = _result(await crud3.delete_catgirl("Old"))
            assert status3 == 500
            save_spy3.assert_not_called()
    assert path3.read_bytes() == b"{corrupt"
    assert (Path(cm3.memory_dir) / "Old" / "facts.json").read_text(encoding="utf-8") == '["keep-delete"]'


async def test_delete_shared_memory_rollback_preserves_co_owner_concurrent_writes(tmp_path):
    cm, _ = _backfilled_manager(
        tmp_path,
        {"Current": {"昵称": "Current"}, "Neko": {"昵称": "Neko"}, "neko": {"昵称": "neko"}},
    )
    memory_root = Path(cm.memory_dir)
    neko_upper = memory_root / "Neko"
    neko_upper.mkdir(parents=True, exist_ok=True)
    facts_file = neko_upper / "facts.json"
    facts_file.write_text('["before"]', encoding="utf-8")
    neko_lower = memory_root / "neko"
    if not neko_lower.exists():
        try:
            neko_lower.symlink_to(neko_upper, target_is_directory=True)
        except OSError as exc:
            pytest.skip(f"symlinks unsupported on this platform: {exc}")

    cm.card_faces_dir.mkdir(parents=True, exist_ok=True)
    upper_face = cm.card_faces_dir / "Neko.png"
    upper_face.write_bytes(b"face-before")
    lower_face = cm.card_faces_dir / "neko.png"
    if not lower_face.exists():
        lower_face.symlink_to(upper_face.name)
    upper_meta = cm.card_face_meta_path("Neko")
    upper_meta.write_bytes(b'{"v":1}')
    lower_meta = cm.card_face_meta_path("neko")
    if not lower_meta.exists():
        lower_meta.symlink_to(upper_meta.name)

    reload_calls = 0
    observed_on_second_reload: tuple[str, bytes, bytes] | None = None

    async def co_owner_writes_then_fail_reload(**_kwargs):
        nonlocal reload_calls, observed_on_second_reload
        reload_calls += 1
        if reload_calls == 1:
            facts_file.write_text('["before", "co-owner-write"]', encoding="utf-8")
            upper_face.write_bytes(b"face-updated")
            upper_meta.write_bytes(b'{"v":2}')
            return False
        observed_on_second_reload = (
            facts_file.read_text(encoding="utf-8"),
            upper_face.read_bytes(),
            upper_meta.read_bytes(),
        )
        return True

    with patch("utils.config_manager._config_manager", cm):
        crud, (release, _) = _crud(cm)
        with release, patch.object(
            crud, "notify_memory_server_reload", side_effect=co_owner_writes_then_fail_reload
        ):
            status, _ = _result(await crud.delete_catgirl("neko"))
            assert status == 500

    assert reload_calls == 2
    assert observed_on_second_reload == (
        '["before", "co-owner-write"]',
        b"face-updated",
        b'{"v":2}',
    )
    assert facts_file.read_text(encoding="utf-8") == '["before", "co-owner-write"]'
    assert upper_face.read_bytes() == b"face-updated"
    assert upper_meta.read_bytes() == b'{"v":2}'


async def test_delete_late_unshared_card_asset_is_backed_up_and_restored_on_rollback(tmp_path):
    cm, _ = _backfilled_manager(
        tmp_path,
        {"Current": {"昵称": "Current"}, "Neko": {"昵称": "Neko"}, "Alias": {"昵称": "Alias"}},
    )
    cm.card_faces_dir.mkdir(parents=True, exist_ok=True)
    neko_face = cm.card_faces_dir / "Neko.png"
    neko_face.write_bytes(b"shared-face")
    neko_meta = cm.card_face_meta_path("Neko")
    neko_meta.write_bytes(b'{"owner":"Neko"}')

    alias_face = cm.card_faces_dir / "Alias.png"
    alias_meta = cm.card_face_meta_path("Alias")
    try:
        alias_face.symlink_to(neko_face.name)
        alias_meta.symlink_to(neko_meta.name)
    except OSError as exc:
        pytest.skip(f"symlinks unsupported on this platform: {exc}")

    real_delete = character_memory.delete_character_memory_storage
    reload_calls = 0
    observed_removed_before_rollback: tuple[bool, bool] | None = None
    observed_restored_before_second_reload: tuple[bytes, bytes] | None = None

    def delete_then_replace_shared_assets(*args, **kwargs):
        result = real_delete(*args, **kwargs)
        alias_face.unlink()
        alias_face.write_bytes(b"replaced-alias-face")
        alias_meta.unlink()
        alias_meta.write_bytes(b'{"replaced":true}')
        return result

    async def reload_failing_after_unlink(**_kwargs):
        nonlocal reload_calls, observed_removed_before_rollback, observed_restored_before_second_reload
        reload_calls += 1
        if reload_calls == 1:
            observed_removed_before_rollback = (
                os.path.lexists(alias_face),
                os.path.lexists(alias_meta),
            )
            return False
        observed_restored_before_second_reload = (
            alias_face.read_bytes(),
            alias_meta.read_bytes(),
        )
        return True

    with patch("utils.config_manager._config_manager", cm):
        crud, (release, _) = _crud(cm)
        with release, patch.object(
            crud, "delete_character_memory_storage", side_effect=delete_then_replace_shared_assets
        ), patch.object(
            crud, "notify_memory_server_reload", side_effect=reload_failing_after_unlink
        ):
            status, _ = _result(await crud.delete_catgirl("Alias"))
            assert status == 500

    assert reload_calls == 2
    assert observed_removed_before_rollback == (False, False)
    assert observed_restored_before_second_reload == (
        b"replaced-alias-face",
        b'{"replaced":true}',
    )
    assert alias_face.read_bytes() == b"replaced-alias-face"
    assert alias_meta.read_bytes() == b'{"replaced":true}'
    assert neko_face.read_bytes() == b"shared-face"
    assert neko_meta.read_bytes() == b'{"owner":"Neko"}'


async def test_delete_late_unshared_memory_entry_is_backed_up_and_restored_on_rollback(tmp_path):
    cm, _ = _backfilled_manager(
        tmp_path,
        {"Current": {"昵称": "Current"}, "Old": {"昵称": "Old"}, "Other": {"昵称": "Other"}},
    )
    memory_root = Path(cm.memory_dir)
    memory_root.mkdir(parents=True, exist_ok=True)
    facts_other = memory_root / "facts_Other.json"
    facts_other.write_text('["shared-facts"]', encoding="utf-8")
    facts_old = memory_root / "facts_Old.json"
    dir_other = memory_root / "Other"
    dir_other.mkdir(parents=True, exist_ok=True)
    (dir_other / "notes.json").write_text('["other-note"]', encoding="utf-8")
    dir_old = memory_root / "Old"
    try:
        os.link(facts_other, facts_old)
        dir_old.symlink_to(dir_other, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"hardlinks/symlinks unsupported on this platform: {exc}")

    crud = _init_router_state(cm)
    real_snapshot = crud._snapshot_existing_paths
    reload_calls = 0
    observed_removed_before_rollback: tuple[bool, bool] | None = None
    observed_restored_before_second_reload: tuple[str, str] | None = None

    async def release_then_unshare_hardlink(*_args, **_kwargs):
        replacement = facts_other.with_name("facts_Other.json.tmp")
        replacement.write_text('["other-updated"]', encoding="utf-8")
        os.replace(replacement, facts_other)
        return True

    def snapshot_then_unshare_dir(targets, backup_root):
        records = real_snapshot(targets, backup_root)
        dir_old.unlink()
        dir_old.mkdir(parents=True, exist_ok=True)
        (dir_old / "facts.json").write_text('["exclusive-dir-fact"]', encoding="utf-8")
        return records

    async def reload_failing_after_memory_delete(**_kwargs):
        nonlocal reload_calls, observed_removed_before_rollback, observed_restored_before_second_reload
        reload_calls += 1
        if reload_calls == 1:
            observed_removed_before_rollback = (
                os.path.lexists(facts_old),
                os.path.lexists(dir_old),
            )
            return False
        observed_restored_before_second_reload = (
            facts_old.read_text(encoding="utf-8"),
            (dir_old / "facts.json").read_text(encoding="utf-8"),
        )
        return True

    with patch("utils.config_manager._config_manager", cm):
        with patch.object(
            crud, "release_memory_server_character", side_effect=release_then_unshare_hardlink
        ), patch.object(
            crud, "_snapshot_existing_paths", side_effect=snapshot_then_unshare_dir
        ), patch.object(
            crud, "notify_memory_server_reload", side_effect=reload_failing_after_memory_delete
        ):
            status, _ = _result(await crud.delete_catgirl("Old"))
            assert status == 500

    assert reload_calls == 2
    assert observed_removed_before_rollback == (False, False)
    assert observed_restored_before_second_reload == (
        '["shared-facts"]',
        '["exclusive-dir-fact"]',
    )
    assert facts_old.read_text(encoding="utf-8") == '["shared-facts"]'
    assert (dir_old / "facts.json").read_text(encoding="utf-8") == '["exclusive-dir-fact"]'
    assert facts_other.read_text(encoding="utf-8") == '["other-updated"]'
    assert (dir_other / "notes.json").read_text(encoding="utf-8") == '["other-note"]'


async def test_delete_card_asset_symlink_and_late_shared_skip_rollback(tmp_path):
    cm, _ = _backfilled_manager(
        tmp_path,
        {
            "Current": {"昵称": "Current"},
            "Target": {"昵称": "Target"},
            "SymChar": {"昵称": "SymChar"},
            "NewlyShared": {"昵称": "NewlyShared"},
        },
    )
    cm.card_faces_dir.mkdir(parents=True, exist_ok=True)
    shared_backing = cm.card_faces_dir / "Backing.png"
    shared_backing.write_bytes(b"backing-v1")
    sym_face = cm.card_faces_dir / "SymChar.png"
    newly_shared_face = cm.card_faces_dir / "NewlyShared.png"
    newly_shared_face.write_bytes(b"old-unshared")
    target_face = cm.card_faces_dir / "Target.png"
    try:
        sym_face.symlink_to(shared_backing.name)
    except OSError as exc:
        pytest.skip(f"symlinks unsupported on this platform: {exc}")

    # Part A: Deleting SymChar (unshared symlink) preserves symlink kind across rollback.
    crud = _init_router_state(cm)
    sym_reload_calls = 0

    async def fail_once(**_kwargs):
        nonlocal sym_reload_calls
        sym_reload_calls += 1
        return sym_reload_calls > 1

    with patch("utils.config_manager._config_manager", cm):
        with patch.object(crud, "release_memory_server_character", AsyncMock(return_value=True)), patch.object(
            crud, "notify_memory_server_reload", side_effect=fail_once
        ):
            status_a, _ = _result(await crud.delete_catgirl("SymChar"))
            assert status_a == 500

    assert sym_face.is_symlink()
    assert os.readlink(sym_face) == shared_backing.name

    # Part B: Unshared at snapshot time -> becomes co-owned by Target before unlink ->
    # skipped at unlink and its stale snapshot record is dropped so rollback keeps Target's update.
    real_delete = character_memory.delete_character_memory_storage
    shared_reload_calls = 0

    def delete_then_share_and_update(*args, **kwargs):
        result = real_delete(*args, **kwargs)
        newly_shared_face.unlink()
        target_face.write_bytes(b"target-co-owned-v2")
        newly_shared_face.symlink_to(target_face.name)
        return result

    async def fail_once_shared(**_kwargs):
        nonlocal shared_reload_calls
        shared_reload_calls += 1
        return shared_reload_calls > 1

    with patch("utils.config_manager._config_manager", cm):
        crud2 = _init_router_state(cm)
        with patch.object(
            crud2, "release_memory_server_character", AsyncMock(return_value=True)
        ), patch.object(
            crud2, "delete_character_memory_storage", side_effect=delete_then_share_and_update
        ), patch.object(
            crud2, "notify_memory_server_reload", side_effect=fail_once_shared
        ):
            status_b, _ = _result(await crud2.delete_catgirl("NewlyShared"))
            assert status_b == 500

    assert target_face.read_bytes() == b"target-co-owned-v2"
    assert newly_shared_face.is_symlink()
    assert newly_shared_face.samefile(target_face)
    assert newly_shared_face.read_bytes() == b"target-co-owned-v2"


async def test_delete_skips_shared_card_face_and_meta_but_deletes_unshared_assets(tmp_path):
    cm, _ = _backfilled_manager(
        tmp_path,
        {
            "Current": {"昵称": "Current"},
            "Neko": {"昵称": "Neko"},
            "neko": {"昵称": "neko"},
            "Solo": {"昵称": "Solo"},
        },
    )
    cm.card_faces_dir.mkdir(parents=True, exist_ok=True)
    upper_face = cm.card_faces_dir / "Neko.png"
    upper_face.write_bytes(b"shared-face")
    lower_face = cm.card_faces_dir / "neko.png"
    if not lower_face.exists():
        try:
            lower_face.symlink_to(upper_face.name)
        except OSError as exc:
            pytest.skip(f"symlinks unsupported on this platform: {exc}")
    upper_meta = cm.card_face_meta_path("Neko")
    upper_meta.write_bytes(b'{"owner":"Neko"}')
    lower_meta = cm.card_face_meta_path("neko")
    if not lower_meta.exists():
        lower_meta.symlink_to(upper_meta.name)

    solo_face = cm.card_faces_dir / "Solo.png"
    solo_face.write_bytes(b"solo-face")
    solo_meta = cm.card_face_meta_path("Solo")
    solo_meta.write_bytes(b'{"owner":"Solo"}')

    with patch("utils.config_manager._config_manager", cm):
        status, body = await _delete(cm, "neko")
        assert status == 200 and body["success"] is True
        assert upper_face.exists() and upper_face.read_bytes() == b"shared-face"
        assert upper_meta.exists() and upper_meta.read_bytes() == b'{"owner":"Neko"}'
        assert lower_face.samefile(upper_face)
        assert lower_meta.samefile(upper_meta)

        status2, body2 = await _delete(cm, "Solo")
        assert status2 == 200 and body2["success"] is True
        assert not solo_face.exists()
        assert not solo_meta.exists()


async def test_rename_refuses_symlinked_unregistered_memory_dir_before_mutation(tmp_path):
    cm, path = _backfilled_manager(tmp_path, {"Current": {"昵称": "Current"}, "Old": {"昵称": "Old"}})
    memory_root = Path(cm.memory_dir)
    memory_root.mkdir(parents=True, exist_ok=True)
    backing_dir = tmp_path / "external_backing"
    backing_dir.mkdir(parents=True)
    recent_file = backing_dir / "recent.json"
    recent_file.write_text('[{"speaker":"Old","text":"hello"}]', encoding="utf-8")

    old_dir = memory_root / "Old"
    try:
        old_dir.symlink_to(backing_dir, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"symlinks unsupported on this platform: {exc}")

    with patch("utils.config_manager._config_manager", cm):
        status, body = await _rename(cm, "Old", "New")

    assert status == 400 and body["success"] is False
    assert old_dir.is_symlink()
    assert not (memory_root / "New").exists()
    assert recent_file.read_text(encoding="utf-8") == '[{"speaker":"Old","text":"hello"}]'
    assert "Old" in cm.load_characters()["猫娘"]


async def test_rename_refuses_dangling_legacy_memory_symlink_before_mutation(tmp_path):
    cm, _ = _backfilled_manager(tmp_path, {"Current": {"昵称": "Current"}, "Old": {"昵称": "Old"}})
    memory_root = Path(cm.memory_dir)
    memory_root.mkdir(parents=True, exist_ok=True)
    dangling_legacy = memory_root / "recent_Old.json"
    try:
        dangling_legacy.symlink_to("nonexistent_recent.json")
    except OSError as exc:
        pytest.skip(f"symlinks unsupported on this platform: {exc}")

    with patch("utils.config_manager._config_manager", cm):
        status, body = await _rename(cm, "Old", "New")

    assert status == 400 and body["success"] is False
    assert dangling_legacy.is_symlink()
    assert "Old" in cm.load_characters()["猫娘"]


async def test_delete_refuses_real_directory_at_card_asset_path_without_deleting_it(tmp_path):
    cm, _ = _backfilled_manager(tmp_path, {"Current": {"昵称": "Current"}, "Old": {"昵称": "Old"}})
    cm.card_faces_dir.mkdir(parents=True, exist_ok=True)
    dir_at_face_path = cm.card_faces_dir / "Old.png"
    dir_at_face_path.mkdir(parents=True)
    inner_file = dir_at_face_path / "keep.txt"
    inner_file.write_text("must-survive", encoding="utf-8")

    with patch("utils.config_manager._config_manager", cm):
        status, body = await _delete(cm, "Old")

    assert status == 500 and body["success"] is False
    assert dir_at_face_path.is_dir() and not dir_at_face_path.is_symlink()
    assert inner_file.read_text(encoding="utf-8") == "must-survive"
    assert "Old" in cm.load_characters()["猫娘"]


async def test_delete_early_failure_before_card_unlink_preserves_concurrent_card_edit(tmp_path):
    cm, _ = _backfilled_manager(tmp_path, {"Current": {"昵称": "Current"}, "Old": {"昵称": "Old"}})
    memory_root = Path(cm.memory_dir)
    old_mem = memory_root / "Old"
    old_mem.mkdir(parents=True, exist_ok=True)
    (old_mem / "facts.json").write_text('["old-fact"]', encoding="utf-8")

    cm.card_faces_dir.mkdir(parents=True, exist_ok=True)
    old_face = cm.card_faces_dir / "Old.png"
    old_face.write_bytes(b"original-face")
    old_meta = cm.card_face_meta_path("Old")
    old_meta.write_bytes(b'{"author":"original"}')

    def edit_card_then_fail_memory(*_args, **_kwargs):
        old_face.write_bytes(b"concurrent-face-edit")
        old_meta.write_bytes(b'{"author":"concurrent"}')
        raise OSError("memory removal aborted before card unlink")

    with patch("utils.config_manager._config_manager", cm):
        crud, (release, reload_patch) = _crud(cm)
        with release, reload_patch, patch.object(
            crud, "delete_character_memory_storage", side_effect=edit_card_then_fail_memory
        ):
            status, body = _result(await crud.delete_catgirl("Old"))
            assert status == 500 and body["success"] is False

    assert old_face.read_bytes() == b"concurrent-face-edit"
    assert old_meta.read_bytes() == b'{"author":"concurrent"}'
    assert (old_mem / "facts.json").read_text(encoding="utf-8") == '["old-fact"]'
    assert "Old" in cm.load_characters()["猫娘"]


async def test_delete_shared_memory_symlink_alias_fences_alias_registry_and_clears_pending(tmp_path):
    from utils import recent_file

    cm, _ = _backfilled_manager(
        tmp_path,
        {"Current": {"昵称": "Current"}, "Old": {"昵称": "Old"}, "Other": {"昵称": "Other"}},
    )
    memory_root = Path(cm.memory_dir)
    other_dir = memory_root / "Other"
    other_dir.mkdir(parents=True, exist_ok=True)
    other_recent = other_dir / "recent.json"
    other_recent.write_text('[{"speaker":"Other","text":"keep"}]', encoding="utf-8")

    old_dir = memory_root / "Old"
    try:
        old_dir.symlink_to(other_dir, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"symlinks unsupported on this platform: {exc}")
    old_recent = old_dir / "recent.json"
    assert old_dir.samefile(other_dir)

    old_gen = recent_file.capture_recent_generation(old_recent)
    other_gen = recent_file.capture_recent_generation(other_recent)
    with recent_file.recent_file_lock(old_recent):
        recent_file.set_recent_pending_unlocked(old_recent, [{"text": "stale-old-pending"}])
    with recent_file.recent_file_lock(other_recent):
        recent_file.set_recent_pending_unlocked(other_recent, [{"text": "live-other-pending"}])

    try:
        # Part A: failed delete rolls back and preserves alias access and pending queue.
        with patch("utils.config_manager._config_manager", cm):
            status_err, _ = await _delete(cm, "Old", reload_ok=False)
            assert status_err == 500
        with recent_file.recent_file_access(old_recent, expected_generation=old_gen):
            assert recent_file.get_recent_pending_unlocked(old_recent) == [{"text": "stale-old-pending"}]
        with recent_file.recent_file_access(other_recent, expected_generation=other_gen):
            assert recent_file.get_recent_pending_unlocked(other_recent) == [{"text": "live-other-pending"}]

        # Part B: committed delete fences Old's unique alias key and clears Old's pending queue,
        # while keeping the shared disk file, Other's registry key, and Other's pending intact.
        with patch("utils.config_manager._config_manager", cm):
            status_ok, body_ok = await _delete(cm, "Old", reload_ok=True)
            assert status_ok == 200 and body_ok["success"] is True

        assert old_dir.samefile(other_dir)
        assert other_recent.read_text(encoding="utf-8") == '[{"speaker":"Other","text":"keep"}]'
        with pytest.raises(recent_file.RecentFileDeletedError):
            with recent_file.recent_file_access(old_recent, expected_generation=old_gen):
                pass
        with recent_file.recent_file_lock(old_recent):
            assert recent_file.get_recent_pending_unlocked(old_recent) == []
        with recent_file.recent_file_access(other_recent, expected_generation=other_gen):
            assert recent_file.get_recent_pending_unlocked(other_recent) == [{"text": "live-other-pending"}]
    finally:
        with recent_file.recent_file_lock(old_recent):
            recent_file.set_recent_pending_unlocked(old_recent, [])
        with recent_file.recent_file_lock(other_recent):
            recent_file.set_recent_pending_unlocked(other_recent, [])
        recent_file.clear_recent_deletions([old_recent])


async def test_rename_refuses_shared_source_memory_before_release(tmp_path):
    cm, path = _backfilled_manager(tmp_path, {
        "Neko": {}, "neko": {},
    })
    memory_root = Path(cm.memory_dir)
    neko_upper = memory_root / "Neko"
    neko_upper.mkdir(parents=True)
    (neko_upper / "facts.json").write_text('["shared-fact"]', encoding="utf-8")
    neko_lower = memory_root / "neko"
    if not neko_lower.exists():
        neko_lower.symlink_to(neko_upper, target_is_directory=True)
    assert neko_lower.samefile(neko_upper)

    before = path.read_bytes()
    with patch("utils.config_manager._config_manager", cm):
        crud, (release, reload) = _crud(cm)
        with release as release_memory, reload as reload_memory:
            status, body = _result(await crud.rename_catgirl("neko", _DummyRequest({"new_name": "FreshName"})))
            assert status == 400
            assert "共享" in body["error"]
            release_memory.assert_not_awaited()
            reload_memory.assert_not_awaited()
    assert path.read_bytes() == before
    assert not (memory_root / "FreshName").exists()
    assert (neko_upper / "facts.json").read_text(encoding="utf-8") == '["shared-fact"]'


async def test_rename_migrates_roster_and_spools(env):
    cm, _path, config_dir = env
    roster, uid, persona_path = await _seed(cm, config_dir)
    status, body = await _rename(cm, "Old", "New")
    assert status == 200 and body["success"] is True and "partial_success" not in body
    assert await roster.get_char_entry(PEER_X, "Old") is None
    assert await roster.get_char_entry(PEER_X, "New") is not None
    assert (await VisitSpool(config_dir, vid(1)).read_state())["own_char"] == "New"
    assert (await VisitSpool(config_dir, vid(1)).read_header())["own_char"] == "New"
    assert "pending_rename" not in _peers(config_dir)
    assert persona_path.exists()                                   # Personas are stored by uid and unchanged by rename


async def test_rename_migrates_while_another_character_is_visiting(env):
    cm, _path, config_dir = env
    roster, _old_uid, _persona = await _seed(cm, config_dir)
    # Another character's visit is writing spool, a normal occurrence after #3372
    from main_logic.visit.subjects import derive_pair_id, derive_peer_char_id
    from tests.unit.visit_memory_test_helpers import OWN_A, TAG_X

    live = VisitSpool(config_dir, vid(9))
    header = {"v": 1, "visit_id": vid(9), "role": "host", "own_uid": OWN_A, "own_char": "Other",
              "own_char_uid": _uid(cm, "Other"), "pair_id": derive_pair_id(OWN_A, PEER_X), "peer_uid": PEER_X,
              "peer_char_id": derive_peer_char_id(PEER_X, TAG_X), "peer_char_tag": TAG_X,
              "started_at": 1000.0, "lang": "zh"}
    await live.open(header, now=0.0)
    try:
        status, body = await _rename(cm, "Old", "New")
    finally:
        await live.close()
    # Mutation: reporting busy during another character's write causes partial_success and leftover markers, which must fail
    assert status == 200 and body["success"] is True and "partial_success" not in body
    assert await roster.get_char_entry(PEER_X, "New") is not None
    assert (await VisitSpool(config_dir, vid(1)).read_state())["own_char"] == "New"
    assert "pending_rename" not in _peers(config_dir)


async def test_rolled_back_rename_leaves_visit_data_under_the_old_name(env):
    cm, _path, config_dir = env
    roster, _old_uid, _persona = await _seed(cm, config_dir)
    status, _body = await _rename(cm, "Old", "New", reload_ok=False)
    assert status == 500 and "Old" in cm.load_characters()["猫娘"]
    assert await roster.get_char_entry(PEER_X, "Old") is not None
    assert (await VisitSpool(config_dir, vid(1)).read_state())["own_char"] == "Old"
    assert "pending_rename" not in _peers(config_dir)


async def test_failed_migration_keeps_the_marker_and_reports_partial(env, monkeypatch):
    cm, _path, config_dir = env
    _roster, uid, _persona = await _seed(cm, config_dir)

    async def locked(*_a, **_k):
        raise OSError("spool locked")

    monkeypatch.setattr(VisitSpool, "rename_own_char", locked)
    status, body = await _rename(cm, "Old", "New")
    assert status == 200 and body["success"] is True
    assert body["partial_success"] is True and body["visit_data_migration_pending"] is True
    assert _peers(config_dir)["pending_rename"] == {"old": "Old", "new": "New", "uid": uid}


@pytest.mark.parametrize("op", ["rename", "delete"])
async def test_cancellation_during_settlement_is_propagated(env, monkeypatch, op):
    cm, _path, config_dir = env
    await _seed(cm, config_dir)
    settled = False
    name = "settle_rename" if op == "rename" else "settle_retire"
    real = getattr(character_hooks, name)

    async def cancel_during_settlement(*a, **k):
        nonlocal settled
        # Cancel from the settlement itself, after all preflight and disk I/O.
        # No test-owned gate can strand a shielded finalizer during teardown.
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        result = await real(*a, **k)
        settled = True
        return result

    monkeypatch.setattr(character_hooks, name, cancel_during_settlement)
    crud, (a, b) = _crud(cm)
    with a, b:
        call = (crud.rename_catgirl("Old", _DummyRequest({"new_name": "New"})) if op == "rename"
                else crud.delete_catgirl("Old"))
        task = asyncio.create_task(call)
        # Bound the entire operation. Early returns and errors fail immediately.
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=15)
        assert settled
    data = _peers(config_dir)
    assert "pending_rename" not in data and "pending_retire" not in data


async def test_rename_of_an_unrelated_character_parks_an_unreconcilable_earlier_marker(env):
    cm, _path, config_dir = env
    await _seed(cm, config_dir)
    # Both names from the prior rename exist without uid, so the direction is ambiguous for good; an unrelated
    # Current -> Renamed must still succeed and retain the stale marker in the queue for its own recovery.
    stale = {"old": "Old", "new": "Other"}
    await set_roster_marker(config_dir, "pending_rename", stale)
    status, body = await _rename(cm, "Current", "Renamed")
    assert status == 200 and body["success"] is True
    assert "Renamed" in cm.load_characters()["猫娘"]
    assert _peers(config_dir)["pending_rename_queue"] == [stale]


async def test_rename_into_a_name_still_being_retired_is_refused(env, monkeypatch):
    cm, path, config_dir = env
    await seed_roster(config_dir, own_char="Gone")
    await add_roster_marker_item(config_dir, "pending_retire", lc.retire_item("Gone", "e" * 32))

    async def still_failing(_uid):
        raise OSError("persona locked")

    monkeypatch.setattr(character_hooks, "retire_persona", still_failing)
    before = path.read_bytes()
    status, body = await _rename(cm, "Old", "Gone")
    assert status == 409 and body["error_code"] == "VISIT_DATA_BUSY"
    assert path.read_bytes() == before


# ── Deletion ──────────────────────────────────────────────────────────────


async def test_delete_without_visit_data_is_unchanged(env):
    cm, _path, config_dir = env
    status, body = await _delete(cm, "Old")
    assert status == 200 and body["success"] is True and "partial_success" not in body
    assert not (config_dir / "visit_peers.json").exists()


async def test_delete_retires_the_visit_data(env):
    cm, _path, config_dir = env
    roster, _old_uid, persona_path = await _seed(cm, config_dir)
    other = await make_visit(config_dir, vid(2), [ln(1)], own_char="Other", own_char_uid=_uid(cm, "Other"))
    status, body = await _delete(cm, "Old")
    assert status == 200 and body["success"] is True and "partial_success" not in body
    assert await VisitSpool(config_dir, vid(1)).read_state() is None
    assert await other.read_state() is not None
    assert await roster.get_char_entry(PEER_X, "Old") is None
    assert not persona_path.exists()
    assert "pending_retire" not in _peers(config_dir)


async def test_rolled_back_delete_keeps_the_visit_data(env):
    cm, _path, config_dir = env
    roster, _old_uid, persona_path = await _seed(cm, config_dir)
    status, _body = await _delete(cm, "Old", reload_ok=False)
    assert status == 500 and "Old" in cm.load_characters()["猫娘"]
    assert await VisitSpool(config_dir, vid(1)).read_state() is not None
    assert await roster.get_char_entry(PEER_X, "Old") is not None
    assert persona_path.exists()
    assert "pending_retire" not in _peers(config_dir)


async def test_failed_retirement_blocks_the_name_until_it_is_finished(env, monkeypatch):
    cm, _path, config_dir = env
    _roster, uid, persona_path = await _seed(cm, config_dir)
    real = character_hooks.retire_persona

    async def locked(_uid):
        raise OSError("persona locked")

    monkeypatch.setattr(character_hooks, "retire_persona", locked)
    status, body = await _delete(cm, "Old")
    # Deletion committed without rollback, but retirement incomplete: retain the marker
    assert status == 200 and body["success"] is True and body["visit_data_retire_pending"] is True
    assert "Old" not in cm.load_characters()["猫娘"]
    assert _peers(config_dir)["pending_retire"] == [{"name": "Old", "character_uid": uid, "roster_done": True}]
    # While marked, creating the same name always returns 409; removing add_catgirl's check must fail mutation testing
    status, body = await _add(cm, "Old")
    assert status == 409 and body["error_code"] == "VISIT_DATA_BUSY"
    assert "Old" not in cm.load_characters()["猫娘"]
    # Retirement can now finish: complete it before allowing creation
    monkeypatch.setattr(character_hooks, "retire_persona", real)
    status, body = await _add(cm, "Old")
    assert status == 200 and body["success"] is True
    assert not persona_path.exists() and "pending_retire" not in _peers(config_dir)
    assert _uid(cm, "Old") != uid


async def test_add_without_visit_data_is_unchanged(env):
    cm, _path, config_dir = env
    status, body = await _add(cm, "Fresh")
    assert status == 200 and body["success"] is True
    assert not (config_dir / "visit_peers.json").exists()


# ── Character-card saving ────────────────────────────────────────────────────────


async def _save_card(cm, name):
    from main_routers.characters_router import cards

    with patch.object(cards, "get_config_manager", lambda: cm), \
         patch.object(cards, "_refresh_catgirl_context_after_profile_change", AsyncMock(return_value={})), \
         patch.object(cards, "notify_memory_server_reload", AsyncMock(return_value=True)), \
         patch.object(cards, "_mark_new_character_greeting_pending_safe", AsyncMock(return_value=(True, ""))):
        return _result(await cards.save_character_card(_DummyRequest({
            "character_card_name": name, "charaData": {"档案名": name, "昵称": name},
        })))


async def test_card_save_of_a_new_character_honours_a_pending_retirement(env, monkeypatch):
    cm, _path, config_dir = env
    _init_router_state(cm)
    await add_roster_marker_item(config_dir, "pending_retire", lc.retire_item("Gone", "e" * 32))

    async def locked(_uid):
        raise OSError("persona locked")

    monkeypatch.setattr(character_hooks, "retire_persona", locked)
    status, body = await _save_card(cm, "Gone")
    assert status == 409 and body["error_code"] == "VISIT_DATA_BUSY"
    assert "Gone" not in cm.load_characters()["猫娘"]
    # Existing-character saves remain unaffected; without markers, creation proceeds normally
    status, body = await _save_card(cm, "Other")
    assert status == 200 and body["success"] is True
    status, body = await _save_card(cm, "Fresh")
    assert status == 200 and body["success"] is True



# ── Workshop unsubscribe ──────────────────────────────────────────────────────────

LAN_UID = "a1" * 16
OTHER_UID = "b2" * 16


def _unsubscribe_config(tmp_path, *, with_config_dir=True):
    from tests.unit.test_workshop_unsubscribe_theater_cascade import _Config, _workshop_character

    lan = _workshop_character("character_11111111111111111111111111111111")
    lan["_reserved"]["character_uid"] = LAN_UID
    config = _Config(tmp_path, {
        "当前猫娘": "Other",
        "猫娘": {"Lan": lan, "Other": {"_reserved": {"character_uid": OTHER_UID}}},
    })
    if with_config_dir:
        config.config_dir = tmp_path / "config"
        config.config_dir.mkdir()
    return config


async def _unsubscribe(monkeypatch, config):
    from tests.unit.test_workshop_unsubscribe_theater_cascade import ITEM_ID, _install_unsubscribe

    unsubscribe, steam_calls = _install_unsubscribe(monkeypatch, config, candidate="Lan")
    result = await unsubscribe._unsubscribe_workshop_item(
        _DummyRequest({"item_id": str(ITEM_ID)}), asyncio.Event(),
    )
    return _result(result), steam_calls


async def _seed_lan(config_dir, monkeypatch):
    roster = await seed_roster(config_dir, own_char="Lan")
    await make_visit(config_dir, vid(1), [ln(1)], own_char="Lan", own_char_uid=LAN_UID)
    await make_visit(config_dir, vid(2), [ln(1)], own_char="Other", own_char_uid=OTHER_UID)
    persona_path = config_dir / "visit_persona" / f"{LAN_UID}.json"
    persona_path.parent.mkdir(parents=True, exist_ok=True)
    persona_path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(persona._hooks, "config_dir", lambda: config_dir)
    return roster, persona_path


async def test_unsubscribe_retires_the_visit_data_of_its_characters(tmp_path, monkeypatch):
    config = _unsubscribe_config(tmp_path)
    roster, persona_path = await _seed_lan(config.config_dir, monkeypatch)
    (status, body), steam_calls = await _unsubscribe(monkeypatch, config)
    assert status == 200 and body["success"] is True, body
    assert steam_calls and "Lan" not in config.characters["猫娘"]
    assert await VisitSpool(config.config_dir, vid(1)).read_state() is None
    assert await VisitSpool(config.config_dir, vid(2)).read_state() is not None
    assert await roster.get_char_entry(PEER_X, "Lan") is None
    assert not persona_path.exists()
    assert "pending_retire" not in _peers(config.config_dir)


async def test_unsubscribe_without_visit_data_writes_no_visit_file(tmp_path, monkeypatch):
    config = _unsubscribe_config(tmp_path)
    (status, body), steam_calls = await _unsubscribe(monkeypatch, config)
    assert status == 200 and body["success"] is True, body
    assert steam_calls
    assert not (config.config_dir / "visit_peers.json").exists()


async def test_unsubscribe_whose_config_write_fails_keeps_the_visit_data(tmp_path, monkeypatch):
    config = _unsubscribe_config(tmp_path)
    roster, persona_path = await _seed_lan(config.config_dir, monkeypatch)

    async def broken(_characters):
        raise OSError("disk full")

    config.asave_characters = broken
    (status, body), steam_calls = await _unsubscribe(monkeypatch, config)
    assert status == 500 and body["code"] == "LOCAL_CONFIG_CLEANUP_FAILED" and steam_calls == []
    assert await VisitSpool(config.config_dir, vid(1)).read_state() is not None
    assert await roster.get_char_entry(PEER_X, "Lan") is not None and persona_path.exists()
    # Deletion uncommitted: remove markers according to configuration; failing to finalize markers on failure must fail mutation testing
    assert "pending_retire" not in _peers(config.config_dir)


async def test_unsubscribe_aborts_when_the_retire_marker_cannot_be_written(tmp_path, monkeypatch):
    config = _unsubscribe_config(tmp_path)
    await _seed_lan(config.config_dir, monkeypatch)
    (config.config_dir / "visit_peers.json").write_text("{broken", encoding="utf-8")
    before = json.loads(json.dumps(config.characters))
    (status, body), steam_calls = await _unsubscribe(monkeypatch, config)
    # If markers cannot persist, do not commit deletion or send Steam unsubscribe, or visit residue loses its owner
    assert status == 500 and body["code"] == "LOCAL_CONFIG_CLEANUP_FAILED"
    assert steam_calls == [] and config.saved == [] and config.characters == before
    assert await VisitSpool(config.config_dir, vid(1)).read_state() is not None


# ── New character creation during Workshop synchronization ──────────────────────────────────────────────────


async def _sync_card(cm, tmp_path, name):
    from tests.unit.test_character_memory_regression import reload_module

    _init_router_state(cm)
    sync_cards = reload_module("main_routers.workshop_router.sync_cards")
    folder = tmp_path / f"workshop_{name}"
    folder.mkdir()
    (folder / "card.chara.json").write_text(json.dumps({"档案名": name, "昵称": name}, ensure_ascii=False),
                                            encoding="utf-8")
    items = {"success": True, "items": [{"publishedFileId": "123456", "installedFolder": str(folder)}]}
    with patch.object(sync_cards, "get_subscribed_workshop_items", AsyncMock(return_value=items)), \
         patch("main_routers.characters_router.notify_memory_server_reload", AsyncMock(return_value=True)):
        return await sync_cards.sync_workshop_character_cards(target_item_id="123456")


@pytest.mark.parametrize("retiring", [False, True])
async def test_workshop_sync_waits_for_a_pending_retirement_of_the_name(env, tmp_path, monkeypatch, retiring):
    cm, _path, config_dir = env
    if retiring:
        await add_roster_marker_item(config_dir, "pending_retire", lc.retire_item("Synced", "e" * 32))

        async def locked(_uid):
            raise OSError("persona locked")

        monkeypatch.setattr(character_hooks, "retire_persona", locked)
    result = await _sync_card(cm, tmp_path, "Synced")
    # Without retirement markers, add normally without creating visit files; with markers, skip this round (removing the check must fail)
    assert result["added"] == (0 if retiring else 1)
    assert ("Synced" in cm.load_characters()["猫娘"]) is not retiring
    assert (config_dir / "visit_peers.json").exists() is retiring


# ── Character-card import ────────────────────────────────────────────────────────


@pytest.mark.parametrize("retiring", [False, True])
async def test_card_import_honours_a_pending_retirement_of_the_name(tmp_path, monkeypatch, retiring):
    from unittest.mock import MagicMock

    from main_routers.characters_router import cards
    from tests.unit.test_character_uid import _XOR_KEY, _FakeUpload

    raw = json.dumps({"档案名": "Imported", "昵称": "Imported"}, ensure_ascii=False).encode("utf-8")
    payload = bytes(raw[i] ^ _XOR_KEY[i % len(_XOR_KEY)] for i in range(len(raw)))
    config_manager = MagicMock()
    config_manager.config_dir = tmp_path
    config_manager.aload_characters = AsyncMock(return_value={"猫娘": {}})
    config_manager.asave_characters = AsyncMock()
    config_manager.card_face_meta_path = MagicMock(return_value="unused-meta-path")
    if retiring:
        await add_roster_marker_item(tmp_path, "pending_retire", lc.retire_item("Imported", "e" * 32))

        async def locked(_uid):
            raise OSError("persona locked")

        monkeypatch.setattr(character_hooks, "retire_persona", locked)
    with patch.object(cards, "get_config_manager", return_value=config_manager), \
         patch.object(cards, "get_initialize_character_data", return_value=None), \
         patch.object(cards, "_mark_new_character_greeting_pending_safe", new=AsyncMock(return_value=(True, None))), \
         patch.object(cards, "_write_card_meta", new=MagicMock()):
        response = await cards.import_character_card(zip_file=_FakeUpload("card.nekocfg", payload), card_image=None)
    status, body = _result(response)
    if retiring:
        assert status == 409 and body["error_code"] == "VISIT_DATA_BUSY"
        config_manager.asave_characters.assert_not_awaited()
    else:
        assert status == 200
        assert not (tmp_path / "visit_peers.json").exists()


async def test_a_crashing_retry_answers_409_not_500(env, monkeypatch):
    cm, _path, config_dir = env
    await add_roster_marker_item(config_dir, "pending_retire", lc.retire_item("Gone", "e" * 32))

    async def broken(*_a, **_k):
        raise OSError("disk unavailable")

    monkeypatch.setattr(lc, "replay_retires", broken)
    # Mutation: unguarded retry produces 500 in creation and aborts the Workshop-sync loop; must fail
    status, body = await _add(cm, "Gone")
    assert status == 409 and body["error_code"] == "VISIT_DATA_BUSY"


# ── Same-name creation/deletion during incomplete rename migration ─────────────────────────────────


async def _failed_rename(cm, config_dir, monkeypatch):
    """Old -> New committed with the visit migration failing: the marker stays, Old is free in the config."""
    roster, uid, persona_path = await _seed(cm, config_dir)
    original = VisitSpool.rename_own_char

    async def locked(*_a, **_k):
        raise OSError("spool locked")

    monkeypatch.setattr(VisitSpool, "rename_own_char", locked)
    status, body = await _rename(cm, "Old", "New")
    assert status == 200 and body["visit_data_migration_pending"] is True
    assert _peers(config_dir)["pending_rename"] == {"old": "Old", "new": "New", "uid": uid}

    def unlock():
        monkeypatch.setattr(VisitSpool, "rename_own_char", original)

    return roster, uid, persona_path, unlock


async def test_creating_the_old_name_of_an_unsettled_rename_is_refused(env, monkeypatch):
    cm, _path, config_dir = env
    roster, uid, _persona, unlock = await _failed_rename(cm, config_dir, monkeypatch)
    # Migration still incomplete: new characters cannot occupy the old name; name_blocked ignoring rename markers must fail
    status, body = await _add(cm, "Old")
    assert status == 409 and body["error_code"] == "VISIT_DATA_BUSY"
    assert "Old" not in cm.load_characters()["猫娘"]
    status, body = await _rename(cm, "Other", "Old")
    assert status == 409 and body["error_code"] == "VISIT_DATA_BUSY"
    assert "Other" in cm.load_characters()["猫娘"]
    # Migration can now finish: reconcile under lock before creation; old peers follow New, while a new Old inherits none
    unlock()
    status, body = await _add(cm, "Old")
    assert status == 200 and body["success"] is True
    assert "pending_rename" not in _peers(config_dir)
    assert await roster.get_char_entry(PEER_X, "Old") is None
    assert await roster.get_char_entry(PEER_X, "New") is not None
    assert (await VisitSpool(config_dir, vid(1)).read_state())["own_char"] == "New"
    assert _uid(cm, "Old") != uid
    # This marker no longer blocks later renames
    status, body = await _rename(cm, "Other", "Other2")
    assert status == 200 and body["success"] is True


async def test_deleting_the_new_name_of_an_unsettled_rename_retires_both_names(env, monkeypatch):
    cm, _path, config_dir = env
    roster, _uid_old, persona_path, unlock = await _failed_rename(cm, config_dir, monkeypatch)
    # Migration still incomplete: deleting New would leave Old entries, so reject first; deletion without prior reconciliation must fail
    status, body = await _delete(cm, "New")
    assert status == 409 and body["error_code"] == "VISIT_DATA_BUSY"
    assert "New" in cm.load_characters()["猫娘"]
    assert "pending_retire" not in _peers(config_dir)
    unlock()
    status, body = await _delete(cm, "New")
    assert status == 200 and body["success"] is True and "partial_success" not in body
    assert "New" not in cm.load_characters()["猫娘"]
    data = _peers(config_dir)
    assert "pending_rename" not in data and "pending_retire" not in data
    assert await roster.get_char_entry(PEER_X, "Old") is None
    assert await roster.get_char_entry(PEER_X, "New") is None
    assert await VisitSpool(config_dir, vid(1)).read_state() is None
    assert not persona_path.exists()
    # Subsequent creation of Old inherits no old peers
    status, body = await _add(cm, "Old")
    assert status == 200 and await roster.get_char_entry(PEER_X, "Old") is None


async def test_deleting_another_character_ignores_an_unsettled_rename(env, monkeypatch):
    cm, _path, config_dir = env
    _roster, uid, _persona, _unlock = await _failed_rename(cm, config_dir, monkeypatch)
    status, body = await _delete(cm, "Other")
    assert status == 200 and body["success"] is True
    assert _peers(config_dir)["pending_rename"] == {"old": "Old", "new": "New", "uid": uid}


async def _queue_behind(config_dir, slot):
    """Move the current ``pending_rename`` into ``pending_rename_queue`` and put ``slot`` in its place."""
    data = _peers(config_dir)
    data["pending_rename_queue"] = [data["pending_rename"]]
    data["pending_rename"] = slot
    (config_dir / "visit_peers.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


async def test_a_queued_rename_is_reconciled_before_its_name_is_reused(env, monkeypatch):
    cm, _path, config_dir = env
    roster, _uid_old, _persona, unlock = await _failed_rename(cm, config_dir, monkeypatch)
    # Cloud snapshot renamed several characters: Old -> New follows a rename for an already-deleted character
    await _queue_behind(config_dir, {"old": "Gone", "new": "Gone2", "uid": "f" * 32})
    unlock()
    # Mutation: reconciling only the front entry must fail, since the queue keeps Old occupied
    status, body = await _add(cm, "Old")
    assert status == 200 and body["success"] is True
    data = _peers(config_dir)
    assert "pending_rename" not in data and "pending_rename_queue" not in data
    assert await roster.get_char_entry(PEER_X, "Old") is None
    assert await roster.get_char_entry(PEER_X, "New") is not None


async def test_a_name_queued_behind_an_ambiguous_rename_is_busy_not_ambiguous(env, monkeypatch):
    cm, _path, config_dir = env
    _roster, _uid_old, _persona, unlock = await _failed_rename(cm, config_dir, monkeypatch)
    # The front rename is permanently ambiguous (Other and New belong to different characters); Old -> New follows it sharing New:
    # wait for that entry, since migrating first would mix both characters' data
    ambiguous = {"old": "Other", "new": "New", "uid": _uid(cm, "Current")}
    await _queue_behind(config_dir, ambiguous)
    unlock()
    # Old is blocked by someone else's ambiguity: respond 'retry later', not advice to delete Other/New; ignoring names must fail
    assert await character_hooks.name_block_reason(cm, "Old") == (character_hooks.NAME_BUSY, ())
    assert await character_hooks.name_block_reason(cm, "Other") == (
        character_hooks.NAME_AMBIGUOUS, ("Current", "Other"))


async def test_a_rename_queued_behind_an_unrelated_ambiguous_rename_still_settles(env, monkeypatch):
    cm, _path, config_dir = env
    roster, _uid_old, _persona, unlock = await _failed_rename(cm, config_dir, monkeypatch)
    # The front rename belongs to another character and is permanently ambiguous (Other occupied), sharing no names with Old -> New
    ambiguous = {"old": "Other", "new": "Current", "uid": _uid(cm, "Current")}
    await _queue_behind(config_dir, ambiguous)
    unlock()
    # Move that ambiguous entry to the tail and finish Old -> New normally; stopping at a blocked head must fail
    assert await character_hooks.name_block_reason(cm, "Old") is None
    assert await roster.get_char_entry(PEER_X, "New") is not None
    assert await roster.get_char_entry(PEER_X, "Old") is None
    assert (await VisitSpool(config_dir, vid(1)).read_state())["own_char"] == "New"
    data = _peers(config_dir)
    assert data["pending_rename"] == ambiguous and "pending_rename_queue" not in data
    assert await character_hooks.name_block_reason(cm, "Other") == (
        character_hooks.NAME_AMBIGUOUS, ("Current", "Other"))


async def test_deleting_a_character_whose_rename_is_stuck_in_the_queue_retires_its_other_name(env, monkeypatch):
    cm, _path, config_dir = env
    roster, uid, _persona, unlock = await _failed_rename(cm, config_dir, monkeypatch)
    await _queue_behind(config_dir, {"old": "Other", "new": "New", "uid": _uid(cm, "Current")})
    unlock()
    # The queued rename cannot proceed because the ambiguous head also occupies New; deletion of New must not block forever, retiring old Old with it (omitting Old retirement must fail)
    status, body = await _delete(cm, "New")
    assert status == 200 and body["success"] is True
    assert "New" not in cm.load_characters()["猫娘"]
    assert _peers(config_dir)["pending_retire"] == [lc.retire_item("Old", uid)]
    assert await roster.get_char_entry(PEER_X, "New") is None
    assert await VisitSpool(config_dir, vid(1)).read_state() is None
    # Complete Old retirement before recreating it; inherit no entries
    status, body = await _add(cm, "Old")
    assert status == 200 and await roster.get_char_entry(PEER_X, "Old") is None
    assert "pending_retire" not in _peers(config_dir)


async def test_reconciling_on_demand_refuses_a_fallback_character_config(env, monkeypatch):
    cm, path, config_dir = env
    _roster, _uid_old, _persona, unlock = await _failed_rename(cm, config_dir, monkeypatch)
    unlock()
    marker = _peers(config_dir)["pending_rename"]
    original = Path(path).read_text(encoding="utf-8")
    # Corrupt configuration: ordinary reads fall back to cache/defaults, potentially treating New as deleted and removing markers without migration
    Path(path).write_text("{broken", encoding="utf-8")
    try:
        # Mutation: reconciling fallback configuration and allowing progress without a strict read must fail
        assert await character_hooks.name_block_reason(cm, "Old") == (character_hooks.NAME_BUSY, ())
        assert _peers(config_dir)["pending_rename"] == marker
        assert (await VisitSpool(config_dir, vid(1)).read_state())["own_char"] == "Old"
    finally:
        Path(path).write_text(original, encoding="utf-8")


async def test_reconciling_on_demand_refuses_a_missing_runtime_character_config(env, monkeypatch):
    cm, _path, config_dir = env
    _roster, _uid_old, _persona, unlock = await _failed_rename(cm, config_dir, monkeypatch)
    unlock()
    marker = _peers(config_dir)["pending_rename"]
    runtime_path = Path(cm.get_runtime_config_path("characters.json"))
    original = runtime_path.read_text(encoding="utf-8")
    runtime_path.unlink()
    try:
        # Markers prove this machine previously had characters; missing runtime files do not mean fresh installation, and fallback seed characters cannot reconcile state
        # Mutation: allowing absent runtime files must fail
        assert await character_hooks.name_block_reason(cm, "Old") == (character_hooks.NAME_BUSY, ())
        assert _peers(config_dir)["pending_rename"] == marker
    finally:
        runtime_path.write_text(original, encoding="utf-8")


async def test_deleting_a_character_whose_rename_waits_for_a_retirement_retires_its_other_name(env):
    cm, _path, config_dir = env
    uid = _uid(cm, "Old")
    # Prev -> Old committed; migration awaits retirement of a deleted character under Old, while entries remain under Prev
    roster = await seed_roster(config_dir, own_char="Prev")
    await make_visit(config_dir, vid(1), [ln(1)], own_char="Prev", own_char_uid=uid)
    await set_roster_marker(config_dir, "pending_rename", {"old": "Prev", "new": "Old", "uid": uid})
    await add_roster_marker_item(config_dir, "pending_retire", lc.retire_item("Old", "f" * 32))
    status, body = await _delete(cm, "Old")
    assert status == 200 and body["success"] is True
    # Not permanent ambiguity: Prev is unoccupied by other characters, so retire it too; looking only at the queue leaves Prev peers for future Prev and must fail
    assert lc.retire_item("Prev", uid) in _peers(config_dir)["pending_retire"]
    status, body = await _add(cm, "Prev")
    assert status == 200 and await roster.get_char_entry(PEER_X, "Prev") is None


async def test_a_rename_waiting_for_a_retirement_is_busy_not_ambiguous(env, monkeypatch):
    cm, _path, config_dir = env
    uid = _uid(cm, "Old")
    await set_roster_marker(config_dir, "pending_rename", {"old": "Gone", "new": "Old", "uid": uid})
    await add_roster_marker_item(config_dir, "pending_retire", lc.retire_item("Old", "f" * 32))
    replays = []

    async def still_failing(*_a, **_k):
        replays.append(True)
        return False

    monkeypatch.setattr(lc, "replay_retires", still_failing)
    # Rename awaits target-name retirement completion, retaining markers like permanent ambiguity; it is merely waiting its turn, so respond 'retry later',
    # not advice to delete a character (ignoring retirement must fail); attempt retirement completion before deciding (omitting that attempt must fail)
    assert await character_hooks.name_block_reason(cm, "Gone") == (character_hooks.NAME_BUSY, ())
    assert replays


async def test_unsubscribe_refuses_a_character_whose_rename_cannot_be_settled(tmp_path, monkeypatch):
    config = _unsubscribe_config(tmp_path)
    await _seed_lan(config.config_dir, monkeypatch)
    # Lan results from an earlier Lan0 -> Lan rename whose migration remains incomplete
    marker = {"old": "Lan0", "new": "Lan", "uid": LAN_UID}
    await set_roster_marker(config.config_dir, "pending_rename", marker)

    async def locked(*_a, **_k):
        raise OSError("spool locked")

    monkeypatch.setattr(VisitSpool, "rename_own_char", locked)
    before = json.loads(json.dumps(config.characters))
    (status, body), steam_calls = await _unsubscribe(monkeypatch, config)
    # Same path as marker-write failure: abort entirely without writing characters.json or sending Steam unsubscribe
    assert status == 500 and body["code"] == "LOCAL_CONFIG_CLEANUP_FAILED"
    assert steam_calls == [] and config.saved == [] and config.characters == before
    assert _peers(config.config_dir)["pending_rename"] == marker


async def test_an_ambiguous_rename_reports_only_its_own_names(env, monkeypatch):
    cm, _path, config_dir = env
    await _seed(cm, config_dir)
    status, _body = await _add(cm, "Extra")
    assert status == 200
    # Two unrelated renames are permanently ambiguous because their other names belong to different characters
    first = {"old": "Other", "new": "Current", "uid": _uid(cm, "Current")}
    second = {"old": "Extra", "new": "Old", "uid": _uid(cm, "Old")}
    await set_roster_marker(config_dir, "pending_rename", first)
    await add_roster_marker_item(config_dir, "pending_rename_queue", second)
    # Report only the entry involving this name, never advise deleting unrelated characters in the other entry; reporting all pending names must fail
    assert await character_hooks.name_block_reason(cm, "Old") == (
        character_hooks.NAME_AMBIGUOUS, ("Old", "Extra"))
    assert await character_hooks.name_block_reason(cm, "Current") == (
        character_hooks.NAME_AMBIGUOUS, ("Current", "Other"))


async def test_an_ambiguous_rename_is_reported_while_its_name_also_has_a_roster_done_retirement(env, monkeypatch):
    cm, _path, config_dir = env
    await _seed(cm, config_dir)
    ambiguous = {"old": "Other", "new": "Current", "uid": _uid(cm, "Current")}
    await set_roster_marker(config_dir, "pending_rename", ambiguous)
    # Current has a retirement entry with cleared roster but repeatedly failing uid-based steps
    await add_roster_marker_item(config_dir, "pending_retire", {**lc.retire_item("Current", "e" * 32), "roster_done": True})

    async def stuck(*_a, **_k):
        return False

    monkeypatch.setattr(lc, "settle_retire", stuck)
    # Still block the name, but permanent ambiguity requires 'delete one first', not endless 'retry later'; stopping after the retirement check must fail
    assert await character_hooks.name_block_reason(cm, "Current") == (
        character_hooks.NAME_AMBIGUOUS, ("Current", "Other"))

# ── Permanent rename ambiguity is reported as such by character endpoints ────────────────────────────────

def _assert_ambiguous_refusal(body, first, second):
    assert body["success"] is False and body["error_code"] == "VISIT_DATA_AMBIGUOUS"
    assert body["message_key"] == "character.visitDataAmbiguous"
    assert body["message_params"] == {"first": first, "second": second}
    assert body["message"] == body["error"]
    assert all(ord(ch) < 128 for ch in body["message"])


async def _ambiguous_free_name(env):
    cm, _path, config_dir = env
    await _seed(cm, config_dir)
    # The uid's character is Current while the other rename name belongs to Other, so the rename can never settle;
    # Gone is not configured, so creating a character named Gone meets the ambiguity; the refusal must name
    # Current and Other, the two that can be deleted, not Gone.
    marker = {"old": "Gone", "new": "Other", "uid": _uid(cm, "Current")}
    await set_roster_marker(config_dir, "pending_rename", marker)
    return cm, config_dir, marker


async def test_adding_a_name_in_a_permanently_ambiguous_marker_reports_both_names(env):
    cm, config_dir, marker = await _ambiguous_free_name(env)
    status, body = await _add(cm, "Gone")
    assert status == 409
    _assert_ambiguous_refusal(body, "Current", "Other")
    assert "Gone" not in cm.load_characters()["猫娘"]
    assert _peers(config_dir)["pending_rename"] == marker


async def test_busy_visit_refusal_carries_the_shared_message_key(env, monkeypatch):
    cm, _path, config_dir = env
    await add_roster_marker_item(config_dir, "pending_retire", lc.retire_item("Gone", "e" * 32))

    async def locked(_uid):
        raise OSError("persona locked")

    monkeypatch.setattr(character_hooks, "retire_persona", locked)
    status, body = await _add(cm, "Gone")
    assert status == 409 and body["error_code"] == "VISIT_DATA_BUSY"
    assert body["message_key"] == "character.visitDataBusy"
    assert body["message_params"] == {}
    assert body["message"] == body["error"]
    assert all(ord(ch) < 128 for ch in body["message"])


async def test_renaming_a_character_whose_own_name_is_in_a_permanently_ambiguous_marker_reports_both_names(env):
    cm, _path, config_dir = env
    await _seed(cm, config_dir)
    marker = {"old": "Other", "new": "Current", "uid": _uid(cm, "Current")}
    await set_roster_marker(config_dir, "pending_rename", marker)
    status, body = await _rename(cm, "Current", "Fresh")
    assert status == 409
    _assert_ambiguous_refusal(body, "Current", "Other")
    assert "Current" in cm.load_characters()["猫娘"]
    assert _peers(config_dir)["pending_rename"] == marker


@pytest.mark.parametrize("deleted", ["Old", "Other"])
async def test_renaming_a_character_whose_marker_uses_a_third_name_reports_two_deletable_characters(env, deleted):
    cm, _path, config_dir = env
    await _seed(cm, config_dir)
    # This character's uid moved to Old while its unreconciled rename says Gone -> Other, and Other is occupied.
    marker = {"old": "Gone", "new": "Other", "uid": _uid(cm, "Old")}
    await set_roster_marker(config_dir, "pending_rename", marker)
    status, body = await _rename(cm, "Old", "Fresh")
    assert status == 409
    # Gone no longer exists, so the hint must name Old instead
    _assert_ambiguous_refusal(body, "Old", "Other")
    assert "Old" in cm.load_characters()["猫娘"]
    assert _peers(config_dir)["pending_rename"] == marker
    # Following the hint works whichever of the two is deleted
    status, body = await _delete(cm, deleted)
    assert status == 200 and body["success"] is True
    status, body = await _rename(cm, "Old" if deleted == "Other" else "Other", "Fresh")
    assert status == 200 and body["success"] is True
    data = _peers(config_dir)
    assert "pending_rename" not in data and not data.get("pending_rename_queue")


async def test_renaming_the_holder_of_a_handed_over_name_names_the_two_characters_in_conflict(env):
    cm, _path, config_dir = env
    await _seed(cm, config_dir)
    # Current was called Old, was renamed to Other and is stuck there; Old now belongs to the character being renamed.
    marker = {"old": "Old", "new": "Other", "uid": _uid(cm, "Current"), "handed_over": ["Old"], "chained": ["Current"]}
    await set_roster_marker(config_dir, "pending_rename", marker)
    status, body = await _rename(cm, "Old", "Fresh")
    assert status == 409
    # Naming Old would have the user delete a character for nothing: the marker would stay ambiguous
    _assert_ambiguous_refusal(body, "Current", "Other")
    assert _peers(config_dir)["pending_rename"] == marker


async def test_renaming_into_a_name_in_a_permanently_ambiguous_marker_reports_both_names(env):
    cm, _config_dir, marker = await _ambiguous_free_name(env)
    status, body = await _rename(cm, "Old", "Gone")
    assert status == 409
    _assert_ambiguous_refusal(body, "Current", "Other")
    assert "Old" in cm.load_characters()["猫娘"]
    assert _peers(_config_dir)["pending_rename"] == marker


async def test_card_save_of_a_new_character_in_a_permanently_ambiguous_marker_reports_both_names(env):
    cm, _path, _config_dir = env
    _init_router_state(cm)
    await _ambiguous_free_name(env)
    status, body = await _save_card(cm, "Gone")
    assert status == 409
    _assert_ambiguous_refusal(body, "Current", "Other")
    assert "Gone" not in cm.load_characters()["猫娘"]


async def _import_card(cm, name):
    from unittest.mock import MagicMock

    from main_routers.characters_router import cards
    from tests.unit.test_character_uid import _XOR_KEY, _FakeUpload

    raw = json.dumps({"档案名": name, "昵称": name}, ensure_ascii=False).encode("utf-8")
    payload = bytes(raw[i] ^ _XOR_KEY[i % len(_XOR_KEY)] for i in range(len(raw)))
    with patch.object(cards, "get_config_manager", lambda: cm), \
         patch.object(cards, "get_initialize_character_data", return_value=None), \
         patch.object(cards, "_mark_new_character_greeting_pending_safe", new=AsyncMock(return_value=(True, None))), \
         patch.object(cards, "_write_card_meta", new=MagicMock()):
        return _result(await cards.import_character_card(zip_file=_FakeUpload("card.nekocfg", payload), card_image=None))


async def test_card_import_of_a_name_in_a_permanently_ambiguous_marker_reports_both_names(env):
    cm, _config_dir, _marker = await _ambiguous_free_name(env)
    status, body = await _import_card(cm, "Gone")
    assert status == 409
    _assert_ambiguous_refusal(body, "Current", "Other")
    assert "Gone" not in cm.load_characters()["猫娘"]


async def test_workshop_sync_skips_a_permanently_ambiguous_name_and_logs_once(env, tmp_path, caplog, monkeypatch):
    from tests.unit.test_character_memory_regression import reload_module

    cm, _path, _config_dir = env
    await _ambiguous_free_name(env)

    async def counted(config_manager, name, *_args, **_kwargs):
        calls.append(name)
        return await real_block_reason(config_manager, name)

    calls: list[str] = []
    real_block_reason = character_hooks.name_block_reason
    monkeypatch.setattr(character_hooks, "name_block_reason", counted)
    _init_router_state(cm)
    sync_cards = reload_module("main_routers.workshop_router.sync_cards")
    items = []
    for item_id in ("111111", "222222"):
        folder = tmp_path / f"workshop_{item_id}"
        folder.mkdir()
        (folder / "card.chara.json").write_text(
            json.dumps({"档案名": "Gone", "昵称": "Gone"}, ensure_ascii=False), encoding="utf-8")
        items.append({"publishedFileId": item_id, "installedFolder": str(folder)})
    with caplog.at_level("WARNING"), \
         patch.object(sync_cards, "get_subscribed_workshop_items", AsyncMock(return_value={"success": True, "items": items})), \
         patch("main_routers.characters_router.notify_memory_server_reload", AsyncMock(return_value=True)):
        result = await sync_cards.sync_workshop_character_cards()
    assert result["added"] == 0 and result["skipped"] == 2
    assert "Gone" not in cm.load_characters()["猫娘"]
    assert calls == ["Gone"]
    messages = [record.getMessage() for record in caplog.records if "同名角色间有无法自动整理的改名" in record.getMessage()]
    assert len(messages) == 1
    assert "Current, Other" in messages[0] and "Gone" in messages[0] and "删除其中一个角色" in messages[0]
