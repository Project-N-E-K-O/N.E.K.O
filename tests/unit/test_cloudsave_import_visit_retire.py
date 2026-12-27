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

"""A startup cloudsave import that removes local characters records their visit retirement (OD-13, PR-09b).

Real snapshot export / import between two config managers rooted in
``tmp_path`` (never the real runtime root).
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from main_logic.cloudsave_visit_retire import removed_characters_recorder
from main_logic.visit import char_lifecycle as lc
from tests.unit.test_cloudsave_autocloud import _make_config_manager, _write_runtime_state
from tests.unit.visit_memory_test_helpers import seed_roster
from utils.cloudsave_autocloud import CloudSaveManager
from utils.cloudsave_runtime import (
    bootstrap_local_cloudsave_environment,
    export_cloudsave_character_unit,
    export_local_cloudsave_snapshot,
    import_local_cloudsave_snapshot,
)
from utils.cloudsave_runtime import operations
from utils.config_manager import get_character_uid


def _names_on_disk(cm) -> set[str]:
    path = Path(cm.get_runtime_config_path("characters.json"))
    return set(json.loads(path.read_text(encoding="utf-8"))["猫娘"])


@pytest.fixture
def pair(tmp_path):
    """``(source, target)``: the target holds one local character (with a uid), the source a cloud one."""
    source_cm = _make_config_manager(tmp_path / "source")
    target_cm = _make_config_manager(tmp_path / "target")
    bootstrap_local_cloudsave_environment(source_cm)
    bootstrap_local_cloudsave_environment(target_cm)
    _write_runtime_state(source_cm, character_name="云端角色")
    _write_runtime_state(target_cm, character_name="本地角色")
    target_cm.backfill_character_uids()
    return source_cm, target_cm


def _stage_full_snapshot(source_cm, target_cm) -> None:
    export_local_cloudsave_snapshot(source_cm)
    shutil.copytree(source_cm.cloudsave_dir, target_cm.cloudsave_dir, dirs_exist_ok=True)


def _names_loader(names, uid_of):
    async def load():
        return set(names), dict(uid_of)

    return load


def _local_uid(cm) -> str:
    uid = get_character_uid(cm.load_characters()["猫娘"]["本地角色"])
    assert uid
    return uid


def test_full_snapshot_reports_the_removed_character_before_committing(pair):
    source_cm, target_cm = pair
    uid = _local_uid(target_cm)
    _stage_full_snapshot(source_cm, target_cm)
    seen = []

    def record(removed, kept_local_names, renamed, fresh_names, replaced):
        # Persist before deletion: characters.json still contains the local character at this point
        seen.append((removed, kept_local_names, renamed, fresh_names, _names_on_disk(target_cm)))

    result = CloudSaveManager(target_cm).import_if_needed(reason="unit", force=True, on_characters_removed=record)
    assert result["action"] == "imported"
    # The cloud character came from the newly downloaded snapshot, so it is not a "preserved local character"
    assert seen == [([{"name": "本地角色", "character_uid": uid}], frozenset(), [], {"云端角色": None},
                     {"本地角色"})]
    assert _names_on_disk(target_cm) == {"云端角色"}


def test_import_without_removals_reports_only_the_new_names(pair):
    source_cm, target_cm = pair
    # A single-character export produces only a snapshot with merged semantics: preserve local characters and treat cloud characters as newly imported
    export_cloudsave_character_unit(source_cm, "云端角色")
    shutil.copytree(source_cm.cloudsave_dir, target_cm.cloudsave_dir, dirs_exist_ok=True)
    seen = []
    import_local_cloudsave_snapshot(
        target_cm,
        on_characters_removed=lambda removed, _kept, renamed, fresh_names, replaced: seen.append(
            (removed, renamed, fresh_names, replaced)),
    )
    assert seen == [([], [], {"云端角色": None}, [])]
    assert {"本地角色", "云端角色"} <= _names_on_disk(target_cm)


def test_a_recorder_without_any_visit_roster_skips_new_names_only(tmp_path):
    record = removed_characters_recorder(SimpleNamespace(config_dir=str(tmp_path)))
    # Only new characters were added and there is no peer roster: write nothing and do not load the peer module
    assert record([], frozenset(), [], frozenset({"云端角色"})) == 0
    assert not (tmp_path / "visit_peers.json").exists()


def test_a_failing_callback_does_not_stop_the_import(pair):
    source_cm, target_cm = pair
    _stage_full_snapshot(source_cm, target_cm)

    def broken(_removed, _kept_local_names, _renamed, **_kw):
        raise OSError("visit_peers.json locked")

    import_local_cloudsave_snapshot(target_cm, on_characters_removed=broken)
    assert _names_on_disk(target_cm) == {"云端角色"}


def test_import_without_callback_is_unchanged(pair):
    source_cm, target_cm = pair
    _stage_full_snapshot(source_cm, target_cm)
    import_local_cloudsave_snapshot(target_cm)
    assert _names_on_disk(target_cm) == {"云端角色"}
    assert not (Path(target_cm.config_dir) / "visit_peers.json").exists()


def test_recorder_writes_retire_items_only_with_visit_data(pair):
    source_cm, target_cm = pair
    _stage_full_snapshot(source_cm, target_cm)
    # No peer data: create no peer files (mutation: failing to check for peer data must fail)
    import_local_cloudsave_snapshot(target_cm, on_characters_removed=removed_characters_recorder(target_cm))
    assert not (Path(target_cm.config_dir) / "visit_peers.json").exists()


async def test_recorder_writes_retire_items_for_startup_recovery(pair):
    source_cm, target_cm = pair
    uid = _local_uid(target_cm)
    config_dir = Path(target_cm.config_dir)
    await seed_roster(config_dir, own_char="本地角色")
    _stage_full_snapshot(source_cm, target_cm)
    import_local_cloudsave_snapshot(target_cm, on_characters_removed=removed_characters_recorder(target_cm))
    peers = json.loads((config_dir / "visit_peers.json").read_text(encoding="utf-8"))
    # Mutation: removing the callback call must fail
    assert peers["pending_retire"] == [lc.retire_item("本地角色", uid)]


def test_recorder_needs_a_real_config_dir():
    assert removed_characters_recorder(SimpleNamespace()) is None
    assert removed_characters_recorder(SimpleNamespace(config_dir="")) is None


def test_removed_characters_come_from_the_runtime_file_only(pair, tmp_path):
    _source_cm, target_cm = pair
    uid = _local_uid(target_cm)
    nothing = ([], frozenset(), [])
    assert operations._removed_local_characters(target_cm, {}) == (
        [{"name": "本地角色", "character_uid": uid}], frozenset(), [],
    )
    # Same uid has a different name in the snapshot: this is a rename, not a deletion; report it to the callback to migrate peer data
    renamed = {"新名字": {"_reserved": {"character_uid": uid}}}
    assert operations._removed_local_characters(target_cm, renamed) == (
        [], frozenset(), [{"old": "本地角色", "new": "新名字", "uid": uid}],
    )
    # The snapshot gives the old name to a character that was not previously local: entries under the old name still belong to this character,
    # so report the rename and the handed-over name (mutation: omitting the rename or new name must fail)
    reused = {"本地角色": {"_reserved": {"character_uid": "d" * 32}}, "新名字": {"_reserved": {"character_uid": uid}}}
    assert operations._removed_local_characters(target_cm, reused) == (
        [], frozenset({"本地角色"}), [{"old": "本地角色", "new": "新名字", "uid": uid}],
    )
    # Report the new name together with the owner from before import: this is the character being renamed
    assert operations._fresh_character_names(target_cm, reused) == {"本地角色": uid}
    assert operations._removed_local_characters(target_cm, {"本地角色": {}}) == ([], frozenset({"本地角色"}), [])
    # File cannot be read: report nothing (mutation: falling back to load_characters' default character must fail)
    path = Path(target_cm.get_runtime_config_path("characters.json"))
    path.write_text("{broken", encoding="utf-8")
    assert operations._removed_local_characters(target_cm, {}) == nothing
    # Valid JSON but nested too deeply (json.load raises RecursionError): treat as unreadable too; import must not abort
    path.write_text("[" * 100000 + "]" * 100000, encoding="utf-8")
    assert operations._removed_local_characters(target_cm, {}) == nothing


async def test_a_removed_character_with_a_pending_rename_retires_both_names(pair):
    from main_logic.visit.subjects import set_roster_marker
    from tests.unit.visit_memory_test_helpers import PEER_X

    source_cm, target_cm = pair
    uid = _local_uid(target_cm)
    config_dir = Path(target_cm.config_dir)
    # The local character is the result of a previous "old name -> local character" rename, and migration is incomplete: the peer remains under the old name
    roster = await seed_roster(config_dir, own_char="旧名")
    await set_roster_marker(config_dir, "pending_rename", {"old": "旧名", "new": "本地角色", "uid": uid})
    _stage_full_snapshot(source_cm, target_cm)
    import_local_cloudsave_snapshot(target_cm, on_characters_removed=removed_characters_recorder(target_cm))
    peers = json.loads((config_dir / "visit_peers.json").read_text(encoding="utf-8"))
    # Mutation: recording only the current name must fail (startup reconciliation treats it as "deleted" and clears the rename marker, leaving no one to retire old-name peers)
    assert peers["pending_retire"] == [lc.retire_item("本地角色", uid), lc.retire_item("旧名", uid)]
    names, uid_of = {"云端角色"}, {}
    assert await lc.reconcile_rename(config_dir, names, uid_of) == frozenset()
    for item in peers["pending_retire"]:
        assert await lc.settle_retire(config_dir, item, names=names, uid_of=uid_of, retire_persona=None)
    assert await roster.get_char_entry(PEER_X, "旧名") is None


async def test_a_snapshot_character_taking_the_old_name_does_not_inherit_its_entries(tmp_path):
    from main_logic.visit.subjects import set_roster_marker
    from tests.unit.visit_memory_test_helpers import PEER_X

    source_cm = _make_config_manager(tmp_path / "source")
    target_cm = _make_config_manager(tmp_path / "target")
    bootstrap_local_cloudsave_environment(source_cm)
    bootstrap_local_cloudsave_environment(target_cm)
    # Snapshot includes a character also named "old name"; the local "local character" is the result of an "old name -> local character" rename and migration is incomplete
    _write_runtime_state(source_cm, character_name="旧名")
    _write_runtime_state(target_cm, character_name="本地角色")
    target_cm.backfill_character_uids()
    uid = _local_uid(target_cm)
    config_dir = Path(target_cm.config_dir)
    roster = await seed_roster(config_dir, own_char="旧名")
    await set_roster_marker(config_dir, "pending_rename", {"old": "旧名", "new": "本地角色", "uid": uid})
    _stage_full_snapshot(source_cm, target_cm)
    import_local_cloudsave_snapshot(target_cm, on_characters_removed=removed_characters_recorder(target_cm))
    peers = json.loads((config_dir / "visit_peers.json").read_text(encoding="utf-8"))
    # The old name belonged to no local character before import: its entries can only belong to a deleted character, so retire it normally
    # (mutation: skipping it because that name appears in the snapshot must fail)
    assert peers["pending_retire"] == [lc.retire_item("本地角色", uid), lc.retire_item("旧名", uid)]
    names = {"旧名"}
    uid_of = {"旧名": get_character_uid(target_cm.load_characters()["猫娘"]["旧名"]) or "d" * 32}
    assert uid_of["旧名"] != uid
    for item in peers["pending_retire"]:
        assert await lc.settle_retire(config_dir, item, names=names, uid_of=uid_of, retire_persona=None)
    assert await roster.get_char_entry(PEER_X, "旧名") is None


def test_the_other_rename_name_is_not_retired_when_another_local_character_holds_it(tmp_path):
    import asyncio

    from main_logic.visit.subjects import set_roster_marker

    uid = "c" * 32
    asyncio.run(set_roster_marker(tmp_path, "pending_rename", {"old": "Old", "new": "New", "uid": uid}))
    removed = [{"name": "New", "character_uid": uid}]
    # Another local character already has the name Old and is preserved: entries for both cannot be distinguished, and retiring by name would delete its entries
    # (mutation: failing to consider preserved local names must fail)
    assert lc.record_removed_characters_sync(tmp_path, removed, frozenset({"Old"})) == 1
    peers = json.loads((tmp_path / "visit_peers.json").read_text(encoding="utf-8"))
    assert peers["pending_retire"] == [lc.retire_item("New", uid)]


# ── Same uid has a different name in the snapshot (renamed on another device) ────────────


def _stage_renamed_snapshot(tmp_path, target_name="本地角色", new_name="新名字"):
    """``(target_cm, uid)``: the target holds ``target_name``; the staged full snapshot holds it as ``new_name``."""
    source_cm = _make_config_manager(tmp_path / "source")
    target_cm = _make_config_manager(tmp_path / "target")
    bootstrap_local_cloudsave_environment(source_cm)
    bootstrap_local_cloudsave_environment(target_cm)
    _write_runtime_state(target_cm, character_name=target_name)
    target_cm.backfill_character_uids()
    uid = _local_uid(target_cm) if target_name == "本地角色" else get_character_uid(
        target_cm.load_characters()["猫娘"][target_name])
    _write_runtime_state(source_cm, character_name=new_name)
    characters = source_cm.load_characters()
    characters["猫娘"][new_name].setdefault("_reserved", {})["character_uid"] = uid
    source_cm.save_characters(characters, bypass_write_fence=True)
    _stage_full_snapshot(source_cm, target_cm)
    return target_cm, uid


async def test_a_snapshot_rename_moves_the_visit_data_to_the_new_name(tmp_path):
    from main_logic.visit.spool import VisitSpool
    from tests.unit.visit_memory_test_helpers import PEER_X, ln, make_visit, vid

    target_cm, uid = _stage_renamed_snapshot(tmp_path)
    config_dir = Path(target_cm.config_dir)
    roster = await seed_roster(config_dir, own_char="本地角色")
    await make_visit(config_dir, vid(1), [ln(1)], own_char="本地角色", own_char_uid=uid)
    import_local_cloudsave_snapshot(target_cm, on_characters_removed=removed_characters_recorder(target_cm))
    peers = json.loads((config_dir / "visit_peers.json").read_text(encoding="utf-8"))
    # Mutation: failing to record the rename must fail (nobody migrates peers under the old name, and a future same-name character would inherit them)
    assert peers["pending_rename"] == {"old": "本地角色", "new": "新名字", "uid": uid, "source": "cloudsave"}
    assert "pending_retire" not in peers
    # Startup reconciliation migrates forward by uid
    assert await lc.reconcile_rename(config_dir, {"新名字"}, {"新名字": uid}) == frozenset()
    assert await roster.get_char_entry(PEER_X, "本地角色") is None
    assert await roster.get_char_entry(PEER_X, "新名字") is not None
    assert (await VisitSpool(config_dir, vid(1)).read_state())["own_char"] == "新名字"


async def test_a_snapshot_rename_that_rolled_back_leaves_the_data_under_the_old_name(tmp_path):
    from tests.unit.visit_memory_test_helpers import PEER_X

    target_cm, uid = _stage_renamed_snapshot(tmp_path)
    config_dir = Path(target_cm.config_dir)
    roster = await seed_roster(config_dir, own_char="本地角色")
    lc.record_renamed_characters_sync(config_dir, [{"old": "本地角色", "new": "新名字", "uid": uid}])
    # Import rollback: this uid is still named local character
    assert await lc.reconcile_rename(config_dir, {"本地角色"}, {"本地角色": uid}) == frozenset()
    assert await roster.get_char_entry(PEER_X, "本地角色") is not None
    assert await roster.get_char_entry(PEER_X, "新名字") is None
    assert "pending_rename" not in json.loads((config_dir / "visit_peers.json").read_text(encoding="utf-8"))


def test_a_snapshot_rename_without_visit_data_writes_nothing(tmp_path):
    target_cm, _uid = _stage_renamed_snapshot(tmp_path)
    import_local_cloudsave_snapshot(target_cm, on_characters_removed=removed_characters_recorder(target_cm))
    assert not (Path(target_cm.config_dir) / "visit_peers.json").exists()


async def test_a_snapshot_rename_queues_behind_an_earlier_pending_rename(tmp_path):
    from main_logic.visit.subjects import set_roster_marker

    config_dir = tmp_path
    earlier = {"old": "X", "new": "Y", "uid": "e" * 32}
    await set_roster_marker(config_dir, "pending_rename", earlier)
    item = {"old": "A", "new": "C", "uid": "c" * 32}
    # There is only one marker slot: do not overwrite an un-reconciled rename; queue it instead (mutation: overwriting must fail; mutation: logging without queuing must fail)
    assert lc.record_renamed_characters_sync(config_dir, [item]) == 1
    peers = json.loads((config_dir / "visit_peers.json").read_text(encoding="utf-8"))
    assert peers["pending_rename"] == earlier
    assert peers["pending_rename_queue"] == [{**item, "source": "cloudsave"}]
    assert await lc.name_marker_state(config_dir, "A") == lc.NAME_RENAMING
    assert await lc.name_marker_state(config_dir, "C") == lc.NAME_RENAMING


async def test_a_snapshot_rename_queues_behind_a_parked_marker_in_an_empty_slot(tmp_path):
    from main_logic.visit.subjects import add_roster_marker_item
    from tests.unit.visit_memory_test_helpers import PEER_X

    config_dir = tmp_path
    uid_x, uid_y = "a" * 32, "b" * 32
    roster = await seed_roster(config_dir, own_char="B")
    parked = {"old": "B", "new": "C", "uid": uid_y}
    await add_roster_marker_item(config_dir, "pending_rename_queue", parked)
    record = removed_characters_recorder(SimpleNamespace(config_dir=str(config_dir)))
    record([], frozenset(), [{"old": "B", "new": "D", "uid": uid_x}])
    peers = json.loads((config_dir / "visit_peers.json").read_text(encoding="utf-8"))
    # The parked marker stays first even though the slot is empty; writing into the slot would let X's rename run first and take Y's entries
    # (mutation: inserting into the empty slot must fail)
    assert peers["pending_rename"] == parked
    assert peers["pending_rename_queue"] == [{"old": "B", "new": "D", "uid": uid_x, "source": "cloudsave"}]
    unsettled = await lc.reconcile_renames(config_dir, {"C", "D"}, {"C": uid_y, "D": uid_x})
    assert unsettled == frozenset()
    assert await roster.get_char_entry(PEER_X, "C") is not None
    assert await roster.get_char_entry(PEER_X, "D") is None


async def test_a_rename_chained_onto_a_name_a_parked_marker_holds_runs_after_it(tmp_path):
    from main_logic.visit.subjects import add_roster_marker_item, set_roster_marker
    from tests.unit.visit_memory_test_helpers import PEER_X, PEER_Y, TAG_Y

    config_dir = tmp_path
    uid_x, uid_y, uid_z = "a" * 32, "b" * 32, "c" * 32
    roster = await seed_roster(config_dir, own_char="B")
    await seed_roster(config_dir, peer_uid=PEER_Y, tag=TAG_Y, own_char="E")
    # Y left B for C and waits for the old C's retirement; its entries are still under B, now Z's name
    waiting = {"old": "B", "new": "C", "uid": uid_y, "source": "cloudsave", "handed_over": ["B"]}
    await set_roster_marker(config_dir, "pending_rename", waiting)
    await add_roster_marker_item(config_dir, "pending_retire", lc.retire_item("C", "d" * 32))
    uid_of = {"C": uid_y, "B": uid_z, "E": uid_x}
    # The unrelated X parks that marker, commits its rename, and the process dies before migrating
    assert await lc.begin_rename(config_dir, "E", "F", uid_x, names=set(uid_of), uid_of=uid_of) is not None
    # Next launch: the snapshot moves Z out of B and X into it
    record = removed_characters_recorder(SimpleNamespace(config_dir=str(config_dir)))
    record([], frozenset(), [{"old": "B", "new": "D", "uid": uid_z, "handed_over": ["B"]},
                             {"old": "F", "new": "B", "uid": uid_x}])
    after = {"C": uid_y, "D": uid_z, "B": uid_x}
    assert await lc.reconcile_renames(config_dir, set(after), after)
    # Nothing may move into B while Y's entries are there (mutation: dropping the check on the target must fail)
    assert await roster.get_char_entry(PEER_Y, "B") is None and await roster.get_char_entry(PEER_X, "B") is not None
    await lc.replay_retires(config_dir, _names_loader(set(after), after), retire_persona=None)
    assert await lc.reconcile_renames(config_dir, set(after), after) == frozenset()
    assert await roster.get_char_entry(PEER_X, "C") is not None and await roster.get_char_entry(PEER_Y, "C") is None
    assert await roster.get_char_entry(PEER_Y, "B") is not None and await roster.get_char_entry(PEER_X, "B") is None


async def test_a_snapshot_renaming_two_characters_migrates_both(tmp_path):
    from tests.unit.visit_memory_test_helpers import PEER_X, PEER_Y, TAG_Y

    config_dir = tmp_path
    uid_a, uid_b = "a" * 32, "b" * 32
    roster = await seed_roster(config_dir, own_char="A")
    await seed_roster(config_dir, peer_uid=PEER_Y, tag=TAG_Y, own_char="B")
    renamed = [{"old": "A", "new": "A2", "uid": uid_a}, {"old": "B", "new": "B2", "uid": uid_b}]
    assert lc.record_renamed_characters_sync(config_dir, renamed) == 2
    unsettled = await lc.reconcile_renames(config_dir, {"A2", "B2"}, {"A2": uid_a, "B2": uid_b})
    # Mutation: failing to process the queue in order must fail (the second character's entries remain under its old name)
    assert unsettled == frozenset()
    assert await roster.get_char_entry(PEER_X, "A2") is not None
    assert await roster.get_char_entry(PEER_Y, "B2") is not None
    assert await roster.get_char_entry(PEER_Y, "B") is None
    peers = json.loads((config_dir / "visit_peers.json").read_text(encoding="utf-8"))
    assert "pending_rename" not in peers and "pending_rename_queue" not in peers


async def test_a_removed_character_with_a_queued_rename_retires_its_other_name(tmp_path):
    from main_logic.visit.subjects import set_roster_marker

    config_dir = tmp_path
    uid = "c" * 32
    await seed_roster(config_dir, own_char="A")
    await set_roster_marker(config_dir, "pending_rename", {"old": "X", "new": "Y", "uid": "e" * 32})
    lc.record_renamed_characters_sync(config_dir, [{"old": "A", "new": "C", "uid": uid}])
    # A queued rename also counts as another name for this character (mutation: checking only the current slot must fail)
    lc.record_removed_characters_sync(config_dir, [{"name": "C", "character_uid": uid}])
    peers = json.loads((config_dir / "visit_peers.json").read_text(encoding="utf-8"))
    assert {item["name"] for item in peers["pending_retire"]} == {"C", "A"}


async def test_a_snapshot_rename_of_the_same_character_chains_onto_its_pending_rename(tmp_path, caplog):
    from main_logic.visit.subjects import set_roster_marker
    from tests.unit.visit_memory_test_helpers import PEER_X

    config_dir = tmp_path
    uid = "c" * 32
    roster = await seed_roster(config_dir, own_char="A")
    earlier = {"old": "A", "new": "B", "uid": uid}
    await set_roster_marker(config_dir, "pending_rename", earlier)
    # Character A -> B has not been fully reconciled, then the snapshot renames it to C: do not overwrite the marker; reconciliation sees the third name and migrates all at once
    with caplog.at_level("INFO", logger=lc.logger.name):
        assert lc.record_renamed_characters_sync(config_dir, [{"old": "B", "new": "C", "uid": uid}]) == 1
    assert not [r for r in caplog.records if r.levelname == "WARNING"]
    # Record new name C in the marker; it also counts as occupied before reconciliation (mutation: failing to record it must fail, since overwrite download of C would replace the uid)
    peers = json.loads((config_dir / "visit_peers.json").read_text(encoding="utf-8"))
    assert peers["pending_rename"] == {**earlier, "chained": ["C"], "unowned": ["C"]}
    assert await lc.name_marker_state(config_dir, "C") == lc.NAME_RENAMING
    assert await lc.reconcile_rename(config_dir, {"C"}, {"C": uid}) == frozenset()
    assert await lc.name_marker_state(config_dir, "C") == lc.NAME_FREE
    assert await roster.get_char_entry(PEER_X, "A") is None
    assert await roster.get_char_entry(PEER_X, "C") is not None


async def test_a_chain_extending_a_pending_rename_keeps_its_handed_over_name(tmp_path):
    from main_logic.visit.subjects import set_roster_marker

    uid = "c" * 32
    await seed_roster(tmp_path, own_char="A")
    earlier = {"old": "X", "new": "A", "uid": uid}
    await set_roster_marker(tmp_path, "pending_rename", earlier)
    # Chained rename A -> C (old name A is then assigned to another local character, handed_over) lands on this character's unreconciled
    # marker: add chained and handed_over together (mutation: dropping handed_over must fail)
    lc.record_renamed_characters_sync(tmp_path, [{"old": "A", "new": "C", "uid": uid, "handed_over": ["A"]}])
    peers = json.loads((tmp_path / "visit_peers.json").read_text(encoding="utf-8"))
    assert peers["pending_rename"] == {**earlier, "chained": ["C"], "unowned": ["C"], "handed_over": ["A"]}


def test_a_failing_retire_record_still_records_the_renames(tmp_path, monkeypatch):
    record = removed_characters_recorder(SimpleNamespace(config_dir=str(tmp_path)))
    renamed = [{"old": "A", "new": "C", "uid": "c" * 32}]
    calls = []

    def broken(*_a, **_k):
        raise OSError("visit_peers.json locked")

    monkeypatch.setattr(lc, "record_removed_characters_sync", broken)
    monkeypatch.setattr(lc, "record_renamed_characters_sync", lambda _d, items: calls.append(items) or 1)
    # The two steps are independent (mutation: failing the rename record after step one fails must fail); let the importer log failures as usual
    with pytest.raises(OSError):
        record([{"name": "B", "character_uid": "b" * 32}], frozenset(), renamed)
    assert calls == [renamed]


def test_a_snapshot_rename_onto_the_name_of_a_removed_local_character_retires_it_first(pair):
    _source_cm, target_cm = pair
    uid = _local_uid(target_cm)
    other = "d" * 32
    characters = target_cm.load_characters()
    characters["猫娘"]["新名字"] = {"_reserved": {"character_uid": other}}
    target_cm.save_characters(characters, bypass_write_fence=True)
    # Snapshot contains only the local character with the uid now under "new name"; the character previously named "new name" is gone. Its name is taken by
    # another local character, not a same-name uid replacement: record its retirement (mutation: treating it as preserved must fail) and report the rename; startup reconciliation
    # retires it first, then migrates it (mutation: continuing to skip the rename as before must fail)
    kept = {"新名字": {"_reserved": {"character_uid": uid}}}
    removed, _kept_local, renamed = operations._removed_local_characters(target_cm, kept)
    assert removed == [{"name": "新名字", "character_uid": other}]
    assert renamed == [{"old": "本地角色", "new": "新名字", "uid": uid}]


async def test_a_same_name_uid_replacement_retires_the_other_name_of_its_pending_rename(pair):
    from main_logic.visit.subjects import set_roster_marker
    from tests.unit.visit_memory_test_helpers import PEER_X, PEER_Y, TAG_Y

    _source_cm, target_cm = pair
    uid = _local_uid(target_cm)
    config_dir = Path(target_cm.config_dir)
    # The local character (uid U) has an unreconciled "old name -> local character" rename; the snapshot's "local character" has a new uid
    kept = {"本地角色": {"_reserved": {"character_uid": "d" * 32}}}
    assert operations._removed_local_characters(target_cm, kept)[0] == []      # Same name with a new uid: known behavior, not considered deleted
    replaced = operations._replaced_local_characters(target_cm, kept)
    assert replaced == [{"name": "本地角色", "character_uid": uid}]
    roster = await seed_roster(config_dir, own_char="旧名")
    await seed_roster(config_dir, peer_uid=PEER_Y, tag=TAG_Y, own_char="本地角色")
    await set_roster_marker(config_dir, "pending_rename", {"old": "旧名", "new": "本地角色", "uid": uid})
    record = removed_characters_recorder(target_cm)
    record([], frozenset({"本地角色"}), [], frozenset({"本地角色"}), replaced=replaced)
    peers = json.loads((config_dir / "visit_peers.json").read_text(encoding="utf-8"))
    # Old uid is gone: nobody owns its entries under "old name," so retire it (mutation: failing to report or process replaced must fail);
    # Keep entries under "local character" for the same-name character per known behavior; do not retire them
    assert peers["pending_retire"] == [lc.retire_item("旧名", uid)]
    assert await lc.replay_retires(config_dir, _names_loader({"本地角色"}, {"本地角色": "d" * 32}),
                                   retire_persona=None)
    assert await roster.get_char_entry(PEER_X, "旧名") is None
    assert await roster.get_char_entry(PEER_Y, "本地角色") is not None


async def test_handed_over_skips_names_another_local_character_held_before_the_import(tmp_path):
    from main_logic.visit.subjects import set_roster_marker

    marker = {"old": "A", "new": "B", "uid": "c" * 32}
    await set_roster_marker(tmp_path, "pending_rename", marker)
    # Before import, A belonged to another local character V (so the marker was already ambiguous); the snapshot renames V to new character W:
    # some entries under A belong to V, so they cannot all be migrated as part of this rename (mutation: ignoring the pre-import owner must fail)
    assert lc.record_handed_over_names_sync(tmp_path, {"A": "v" * 32}, []) == 0
    # The same when a local character takes A after V, which the snapshot renames or removes
    taker = {"old": "E", "new": "A", "uid": "w" * 32}
    assert lc.record_handed_over_names_sync(tmp_path, {}, [], [{"old": "A", "new": "G", "uid": "v" * 32}, taker]) == 0
    assert lc.record_handed_over_names_sync(tmp_path, {}, [{"name": "A", "character_uid": "v" * 32}], [taker]) == 0
    assert json.loads((tmp_path / "visit_peers.json").read_text(encoding="utf-8"))["pending_rename"] == marker
    # If nobody used the name before import, or it belonged to this character, record it normally
    assert lc.record_handed_over_names_sync(tmp_path, {"A": "c" * 32}, []) == 1


async def test_a_removed_uid_less_character_does_not_hide_unrelated_uid_less_markers(tmp_path):
    from main_logic.visit.subjects import set_roster_marker

    # Startup import may run before uid backfill, so a deleted character may have no uid. It must not treat every rename marker without a uid as its own
    # (mutation: comparing uid to None must fail)
    await set_roster_marker(tmp_path, "pending_rename", {"old": "A", "new": "B"})
    assert lc.record_handed_over_names_sync(
        tmp_path, {"A": None}, [{"name": "Z", "character_uid": None}]) == 1


def test_two_local_characters_trading_names_are_not_migrated(pair):
    _source_cm, target_cm = pair
    uid = _local_uid(target_cm)
    other = "d" * 32
    characters = target_cm.load_characters()
    characters["猫娘"]["新名字"] = {"_reserved": {"character_uid": other}}
    target_cm.save_characters(characters, bypass_write_fence=True)
    # Two local characters swap names: both sets of entries are stored by name and cannot be distinguished; report no rename and retire neither
    kept = {"新名字": {"_reserved": {"character_uid": uid}}, "本地角色": {"_reserved": {"character_uid": other}}}
    removed, _kept_local, renamed = operations._removed_local_characters(target_cm, kept)
    assert removed == [] and renamed == []


async def test_an_acyclic_chain_of_local_renames_migrates_in_dependency_order(pair):
    from tests.unit.visit_memory_test_helpers import PEER_X, PEER_Y, TAG_Y

    _source_cm, target_cm = pair
    uid, other = _local_uid(target_cm), "d" * 32
    config_dir = Path(target_cm.config_dir)
    characters = target_cm.load_characters()
    characters["猫娘"]["新名字"] = {"_reserved": {"character_uid": other}}
    target_cm.save_characters(characters, bypass_write_fence=True)
    # On another device: first rename "new name" (other) to "third name", then rename "local character" (uid) to "new name".
    # This is not a cycle: migrate other first, then uid, so both sets of entries remain attributable (mutation: treating it as a swap / failing to order must fail)
    kept = {"新名字": {"_reserved": {"character_uid": uid}}, "第三个名字": {"_reserved": {"character_uid": other}}}
    removed, _kept_local, renamed = operations._removed_local_characters(target_cm, kept)
    assert removed == []
    assert renamed == [{"old": "新名字", "new": "第三个名字", "uid": other, "handed_over": ["新名字"]},
                       {"old": "本地角色", "new": "新名字", "uid": uid}]
    roster = await seed_roster(config_dir, own_char="本地角色")
    await seed_roster(config_dir, peer_uid=PEER_Y, tag=TAG_Y, own_char="新名字")
    lc.record_renamed_characters_sync(config_dir, renamed)
    unsettled = await lc.reconcile_renames(config_dir, {"新名字", "第三个名字"}, {"新名字": uid, "第三个名字": other})
    assert unsettled == frozenset()
    assert await roster.get_char_entry(PEER_Y, "第三个名字") is not None      # other’s entries follow it
    assert await roster.get_char_entry(PEER_X, "新名字") is not None          # uid’s entries follow it
    assert await roster.get_char_entry(PEER_Y, "新名字") is None              # uid did not inherit other’s entries
    assert await roster.get_char_entry(PEER_X, "本地角色") is None


async def test_a_rename_whose_old_name_goes_to_a_new_character_still_migrates(tmp_path):
    from tests.unit.visit_memory_test_helpers import PEER_X

    config_dir = tmp_path
    uid, newcomer = "c" * 32, "d" * 32
    roster = await seed_roster(config_dir, own_char="A")
    # Snapshot renames this character to C and gives A to a character that was not previously local: entries under A still belong to this character at this point
    record = removed_characters_recorder(SimpleNamespace(config_dir=str(config_dir)))
    record([], frozenset(), [{"old": "A", "new": "C", "uid": uid}], frozenset({"A"}))
    peers = json.loads((config_dir / "visit_peers.json").read_text(encoding="utf-8"))
    assert peers["pending_rename"] == {"old": "A", "new": "C", "uid": uid, "source": "cloudsave",
                                       "handed_over": ["A"]}
    unsettled = await lc.reconcile_renames(config_dir, {"A", "C"}, {"A": newcomer, "C": uid})
    # Mutation: failing to record handed_over / reconciliation ignoring handed_over must fail (new character A would inherit the old character's peers)
    assert unsettled == frozenset()
    assert await roster.get_char_entry(PEER_X, "A") is None
    assert await roster.get_char_entry(PEER_X, "C") is not None


async def test_a_pending_rename_whose_name_goes_to_a_new_character_is_marked_handed_over(tmp_path):
    from main_logic.visit.subjects import set_roster_marker
    from tests.unit.visit_memory_test_helpers import PEER_X, PEER_Y, TAG_Y

    config_dir = tmp_path
    uid, newcomer = "c" * 32, "d" * 32
    roster = await seed_roster(config_dir, own_char="A")
    await seed_roster(config_dir, peer_uid=PEER_Y, tag=TAG_Y, own_char="B")
    # A -> B was partially migrated; the snapshot renames it to C and gives B to a new character
    await set_roster_marker(config_dir, "pending_rename", {"old": "A", "new": "B", "uid": uid})
    record = removed_characters_recorder(SimpleNamespace(config_dir=str(config_dir)))
    record([], frozenset(), [{"old": "B", "new": "C", "uid": uid}], frozenset({"B"}))
    peers = json.loads((config_dir / "visit_peers.json").read_text(encoding="utf-8"))
    assert peers["pending_rename"]["handed_over"] == ["B"]
    unsettled = await lc.reconcile_renames(config_dir, {"B", "C"}, {"B": newcomer, "C": uid})
    # Mutation: failing to add handed_over to the existing marker must fail (partially migrated entries under B would be left for the new character B)
    assert unsettled == frozenset()
    assert await roster.get_char_entry(PEER_X, "C") is not None
    assert await roster.get_char_entry(PEER_Y, "C") is not None
    assert await roster.get_char_entry(PEER_Y, "B") is None


# ── A snapshot moving characters into names earlier renames have not left yet ──────────────────────


class _Machine:
    """Local characters ``{number: name}``, each with visit entries about its own peer, driven through renames and imports."""

    def __init__(self, root, names):
        self.root, self.names = root, dict(names)
        self.cm = SimpleNamespace(config_dir=str(root), get_runtime_config_path=lambda name: root / name)

    @staticmethod
    def uid(number):
        return f"{number:032x}"

    def uid_of(self):
        return {name: self.uid(number) for number, name in self.names.items()}

    async def load(self):
        return set(self.names.values()), self.uid_of()

    async def visit(self, *numbers):
        for number in numbers:
            await seed_roster(self.root, peer_uid=f"{number:024x}", own_char=self.names[number])

    async def rename(self, number, new, *, crash=False):
        marker = await lc.begin_rename(self.root, self.names[number], new, self.uid(number),
                                       names=set(self.names.values()), uid_of=self.uid_of())
        self.names[number] = new
        assert crash or await lc.settle_rename(self.root, marker, self.load)

    async def delete(self, number):
        item = await lc.begin_retire(self.root, self.names[number], self.uid(number), load_names=self.load)
        del self.names[number]
        return item

    async def retire(self):
        return await lc.replay_retires(self.root, self.load, retire_persona=None)

    async def reconcile(self):
        return await lc.reconcile_renames(self.root, *(await self.load()))

    def snapshot(self, moves, *, gone=(), commit=True, recorded=True):
        """Import a snapshot renaming ``moves`` (unknown numbers arrive as new characters) and dropping ``gone``."""
        def characters(names):
            return {name: {"_reserved": {"character_uid": self.uid(number)}} for number, name in names.items()}

        after = {number: name for number, name in {**self.names, **moves}.items() if number not in gone}
        (self.root / "characters.json").write_text(json.dumps({"猫娘": characters(self.names)}), encoding="utf-8")
        removed, kept_local, renamed = operations._removed_local_characters(self.cm, characters(after))
        # The import records every move, except when characters trade names and nothing can be told apart
        expected = {self.uid(number) for number in moves if number in self.names} if recorded else set()
        assert {entry["uid"] for entry in renamed} == expected
        removed_characters_recorder(self.cm)(
            removed, kept_local, renamed, fresh_names=operations._fresh_character_names(self.cm, characters(after)),
            replaced=operations._replaced_local_characters(self.cm, characters(after)))
        if commit:
            self.names = after

    def entries(self):
        """``{number: [the names the entries about its peer are under]}``."""
        peers = json.loads((self.root / "visit_peers.json").read_text(encoding="utf-8"))["accounts"]["a" * 24]["peers"]
        return {int(peer, 16): sorted(data["by_char"]) for peer, data in peers.items()}

    def markers(self):
        data = json.loads((self.root / "visit_peers.json").read_text(encoding="utf-8"))
        return [*([data["pending_rename"]] if "pending_rename" in data else []), *data.get("pending_rename_queue", [])]


async def test_a_name_an_unfinished_rename_still_holds_goes_to_another_local_character(tmp_path):
    machine = _Machine(tmp_path, {2: "A", 3: "D", 4: "E"})
    await machine.visit(2, 3, 4)
    await machine.rename(3, "B")
    await machine.rename(2, "D", crash=True)
    # 2's entries are still under A when the snapshot gives A to 4: they are 2's alone
    machine.snapshot({4: "A"})
    assert await machine.reconcile() == frozenset()
    assert machine.entries() == {2: ["D"], 3: ["B"], 4: ["A"]}
    # Mutation: taking A for reused leaves 2's entries under it, and deleting 4 deletes them too
    await machine.delete(4)
    assert await machine.retire()
    assert machine.entries() == {2: ["D"], 3: ["B"]}


@pytest.mark.parametrize("failing_step", [None, 0, 1, 2, 3])
async def test_characters_that_took_each_others_names_all_settle(tmp_path, monkeypatch, failing_step):
    from main_logic.visit.subjects import PeerRoster

    machine = _Machine(tmp_path, {2: "A", 3: "C"})
    await machine.visit(2, 3)
    await machine.rename(2, "E", crash=True)
    # 2's entries are under A, now 3's name; 3's are under C, now 2's name: neither can move in before the other leaves
    machine.snapshot({2: "C", 3: "A"})
    original, calls = PeerRoster.rename_char, []

    async def failing(self, old, new):
        calls.append((old, new))
        if len(calls) - 1 == failing_step:
            raise OSError("roster locked")
        return await original(self, old, new)

    monkeypatch.setattr(PeerRoster, "rename_char", failing)
    if failing_step is not None:
        with pytest.raises(OSError):
            await machine.reconcile()
        # Interrupted half-way: nothing is mixed, and the marker still holds every name the entries may be under
        assert all(len(at) == 1 for at in machine.entries().values())
    # Mutation: only waiting for each other (never settling), or migrating regardless (both under one name), must fail
    assert await machine.reconcile() == frozenset()
    assert machine.markers() == []
    assert machine.entries() == {2: ["C"], 3: ["A"]}
    await machine.delete(3)
    assert await machine.retire()
    assert machine.entries() == {2: ["C"]}


async def test_deleting_a_character_whose_entries_are_set_aside_retires_them(tmp_path, monkeypatch):
    from main_logic.visit.subjects import PeerRoster

    machine = _Machine(tmp_path, {2: "A", 3: "C"})
    await machine.visit(2, 3)
    await machine.rename(2, "E", crash=True)
    machine.snapshot({2: "C", 3: "A"})
    original = PeerRoster.rename_char

    async def failing(self, old, new):
        if new == "A":
            raise OSError("roster locked")
        return await original(self, old, new)

    with monkeypatch.context() as patch:
        patch.setattr(PeerRoster, "rename_char", failing)
        with pytest.raises(OSError):
            await machine.reconcile()
    # 2's entries wait under a name no character can have; the snapshot then drops 2
    (aside,) = machine.entries()[2]
    assert "/" in aside
    machine.snapshot({}, gone={2})
    assert await machine.retire() and await machine.reconcile() == frozenset()
    assert machine.entries() == {3: ["A"]}


async def test_a_character_with_a_queued_rename_gets_no_second_marker(tmp_path):
    machine = _Machine(tmp_path, {1: "E", 2: "D", 3: "A", 4: "B"})
    await machine.visit(1, 2, 3, 4)
    await machine.delete(3)
    # 4 waits for the retirement of A, and 2 waits for 4 to leave B
    machine.snapshot({1: "C", 4: "A", 5: "E"})
    assert await machine.reconcile()
    machine.snapshot({2: "B"})
    assert await machine.reconcile()
    # Both go back; mutation: a second marker B -> D for 2 carries off what 4 has under B
    machine.snapshot({2: "D", 4: "B"})
    assert len(machine.markers()) == 2
    await machine.retire()
    assert await machine.reconcile() == frozenset()
    assert machine.entries() == {1: ["C"], 2: ["D"], 4: ["B"]}


async def test_a_rename_waits_for_the_one_that_still_has_entries_under_its_target(tmp_path):
    machine = _Machine(tmp_path, {1: "B", 3: "E", 9: "C"})
    await machine.visit(1, 3, 9)
    await machine.delete(9)
    # 1 waits for the retirement of C with its entries under B, by now the name of a new character
    machine.snapshot({1: "C", 2: "B"})
    assert await machine.reconcile()
    await machine.rename(3, "F", crash=True)
    machine.snapshot({1: "E", 2: "D", 3: "B"})
    machine.snapshot({1: "H"})
    await machine.retire()
    # Mutation: moving 3 into B before 1 left it takes both to B, and then to H
    assert await machine.reconcile() == frozenset()
    assert machine.entries() == {1: ["H"], 3: ["B"]}


async def test_the_order_of_the_markers_does_not_decide_who_moves_first(tmp_path):
    machine = _Machine(tmp_path, {1: "B", 2: "E", 9: "C"})
    await machine.visit(1, 2, 9)
    await machine.delete(9)
    machine.snapshot({1: "C"})
    # The unrelated 2 takes the slot ahead of the waiting 1, then the snapshot chains it onto B
    await machine.rename(2, "F", crash=True)
    machine.snapshot({2: "B"})
    first, second = machine.markers()
    assert (first["uid"], second["uid"]) == (machine.uid(2), machine.uid(1))
    # Still waiting for the retirement: nobody moves into B meanwhile
    assert await machine.reconcile()
    assert machine.entries()[2] == ["E"] and machine.entries()[1] == ["B"]
    await machine.retire()
    assert await machine.reconcile() == frozenset()
    assert machine.entries() == {1: ["C"], 2: ["B"]}


async def test_removing_the_holder_of_a_lent_name_keeps_the_entries_under_it(tmp_path):
    machine = _Machine(tmp_path, {1: "A", 2: "B"})
    await machine.visit(1, 2)
    await machine.rename(1, "D", crash=True)
    machine.snapshot({2: "A"})
    # The next snapshot removes 2 before recovery ran: A holds only 1's entries, B only 2's (mutation: clearing A loses 1's)
    machine.snapshot({}, gone={2})
    assert await machine.retire()
    assert await machine.reconcile() == frozenset()
    assert machine.entries() == {1: ["D"]}


async def _behind_a_rename_waiting_for_a_retirement(root):
    """1 waits for the retirement of C with its entries under B; 2, called B meanwhile, has its own under E."""
    machine = _Machine(root, {1: "B", 2: "E", 8: "F", 9: "C"})
    await machine.visit(1, 2, 8, 9)
    await machine.delete(9)
    machine.snapshot({1: "C", 2: "B"})
    assert await machine.reconcile()
    return machine


async def test_leaving_a_lent_name_ends_the_wait_for_it(tmp_path):
    machine = await _behind_a_rename_waiting_for_a_retirement(tmp_path)
    machine.snapshot({2: "G"})
    # B is 1's business alone from here on (mutation: 2 staying behind 1 for a name it left must fail)
    assert await machine.reconcile() == frozenset({"B", "C"})
    assert machine.entries()[2] == ["G"] and machine.entries()[1] == ["B"]
    # A name that never held 2's entries is not lent by 2 when it goes on to a new character
    marker = {"old": "X", "new": "B", "uid": machine.uid(2), "chained": ["Y"], "unowned": ["B", "Y"]}
    other = tmp_path / "other"
    other.mkdir()
    (other / "visit_peers.json").write_text(json.dumps({"pending_rename": marker}), encoding="utf-8")
    assert lc.record_handed_over_names_sync(other, {"B": machine.uid(2)}, []) == 0


async def test_deleting_a_character_that_left_a_lent_name_keeps_the_entries_under_it(tmp_path):
    machine = await _behind_a_rename_waiting_for_a_retirement(tmp_path)
    await machine.delete(8)
    # 2 leaves B for F and waits for its retirement; B, now nobody's name, still has 1's entries
    machine.snapshot({2: "F"})
    assert await machine.reconcile()
    await machine.delete(2)
    # Mutation: retiring every name of 2's rename, the lent one included, deletes what 1 has
    assert await machine.retire()
    assert await machine.reconcile() == frozenset()
    assert machine.entries() == {1: ["C"]}


async def test_a_new_character_leaving_a_lent_name_takes_nothing_along(tmp_path):
    machine = _Machine(tmp_path, {1: "B", 9: "C"})
    await machine.visit(1, 9)
    await machine.delete(9)
    machine.snapshot({1: "C", 2: "B"})
    machine.snapshot({3: "G"})
    await machine.visit(3)
    # 1 has to wait for 3 to leave G, and 2 is reconciled before 3 (mutation: a marker B -> D for 2 takes 1's entries)
    machine.snapshot({1: "G", 2: "D", 3: "H"})
    await machine.retire()
    assert await machine.reconcile() == frozenset()
    assert machine.entries() == {1: ["G"], 3: ["H"]}


async def test_entries_made_under_an_intermediate_name_follow(tmp_path, monkeypatch):
    from main_logic.visit.subjects import PeerRoster

    machine = _Machine(tmp_path, {1: "B"})
    await machine.visit(1)
    machine.snapshot({1: "C"})
    machine.snapshot({1: "F"})

    async def failing(self, old, new):
        raise OSError("roster locked")

    with monkeypatch.context() as patch:
        patch.setattr(PeerRoster, "rename_char", failing)
        with pytest.raises(OSError):
            await machine.reconcile()
    # The migration failed and 1 went on visiting as F: those entries are its own (mutation: never counting F as its name leaves them)
    await machine.visit(1)
    machine.snapshot({1: "G"})
    assert await machine.reconcile() == frozenset()
    assert machine.entries() == {1: ["G"]}


async def test_a_name_a_rolled_back_import_recorded_is_not_migrated_from(tmp_path, monkeypatch):
    from main_logic.visit.spool import VisitSpool

    machine = _Machine(tmp_path, {3: "C", 5: "B"})
    await machine.visit(3, 5)
    machine.snapshot({3: "B", 5: "D"})

    async def failing(cls, *_args, **_kw):
        raise OSError("spool locked")

    with monkeypatch.context() as patch:
        patch.setattr(VisitSpool, "rename_own_char", classmethod(failing))
        with pytest.raises(OSError):
            await machine.reconcile()
    # 5 -> C rolled back: 5 never was C, where 3's entries still are (mutation: counting C as 5's own takes them to D)
    machine.snapshot({5: "C"}, commit=False)
    assert await machine.reconcile() == frozenset()
    assert machine.entries() == {3: ["B"], 5: ["D"]}


async def test_an_import_after_a_rolled_back_one_starts_the_rename_over(tmp_path):
    machine = _Machine(tmp_path, {2: "D", 3: "A"})
    await machine.visit(2, 3)
    machine.snapshot({2: "E", 3: "D"}, commit=False)
    # 3 never left A, and D is still 2's (mutation: keeping D among 3's names leaves the marker ambiguous for good)
    machine.snapshot({3: "E"})
    assert await machine.reconcile() == frozenset()
    assert machine.markers() == []
    assert machine.entries() == {2: ["D"], 3: ["E"]}


@pytest.mark.parametrize("onward", [False, True])
async def test_entries_made_under_a_name_the_character_came_back_from_follow(tmp_path, onward):
    machine = _Machine(tmp_path, {1: "A"})
    await machine.visit(1)
    machine.snapshot({1: "B"})
    # The import committed and 1 visits as B before any recovery succeeded; the next snapshot calls it A again
    await machine.visit(1)
    machine.snapshot({1: "A"})
    if onward:
        machine.snapshot({1: "C"})
    # Mutation: taking this for an import that rolled back forgets B and leaves the entries there
    assert await machine.reconcile() == frozenset()
    assert machine.markers() == []
    assert machine.entries() == {1: ["C" if onward else "A"]}


@pytest.mark.parametrize("moves", [
    pytest.param([{1: "B"}, {1: "A"}], id="back"),
    pytest.param([{1: "B"}, {1: "D"}, {1: "A"}], id="back-from-a-later-name"),
    pytest.param([{1: "B"}, {1: "D"}], id="onward"),
    pytest.param([{1: "B"}, {1: "C", 2: "A"}], id="trading-names"),
])
async def test_entries_of_a_deleted_character_never_follow_one_that_passed_through_its_name(tmp_path, moves):
    machine = _Machine(tmp_path, {1: "A", 2: "C", 9: "B"})
    await machine.visit(1, 2, 9)
    await machine.delete(9)
    for move in moves:
        machine.snapshot(move)
    # B still holds what the deleted 9 left, waiting for its retirement (mutation: moving every name of 1 gives it to 1)
    assert await machine.reconcile() == frozenset()
    assert machine.entries() == {1: [machine.names[1]], 2: [machine.names[2]], 9: ["B"]}
    assert await machine.retire()
    assert machine.entries() == {1: [machine.names[1]], 2: [machine.names[2]]}


async def test_a_character_takes_its_entries_from_its_own_old_name_before_a_retirement_clears_it(tmp_path):
    from main_logic.visit.subjects import add_roster_marker_item

    machine = _Machine(tmp_path, {1: "A"})
    await machine.visit(1)
    await machine.rename(1, "D", crash=True)
    # A character that had A in the meantime was deleted: 1's own entries are there since before it (mutation: leaving them loses them)
    await add_roster_marker_item(tmp_path, "pending_retire", lc.retire_item("A", machine.uid(4)))
    assert await machine.reconcile() == frozenset()
    assert await machine.retire()
    assert machine.entries() == {1: ["D"]}


async def test_a_failed_delete_does_not_leave_the_characters_entries_behind(tmp_path, monkeypatch):
    from main_logic.visit.subjects import remove_roster_marker_item

    machine = _Machine(tmp_path, {1: "A", 8: "C"})
    await machine.visit(1, 8)
    machine.snapshot({1: "B"})

    async def failing(*_args):
        raise OSError("roster locked")

    with monkeypatch.context() as patch:
        patch.setattr(lc, "clear_roster_marker", failing)
        with pytest.raises(OSError):
            await machine.reconcile()
    # 1's entries are under B; it moves on to C and waits for the deleted 8 to be retired there
    deleted = await machine.delete(8)
    machine.snapshot({1: "C"})
    # Deleting 1 records all its names, then fails: only the item of its current name is withdrawn
    item = await machine.delete(1)
    machine.names[1] = "C"
    await remove_roster_marker_item(tmp_path, "pending_retire", item)
    names, uid_of = await machine.load()
    assert await lc.settle_retire(tmp_path, deleted, names=names, uid_of=uid_of, retire_persona=None)
    # Mutation: taking its own withdrawn retirement of B for a deleted character's leaves the entries there for good
    await machine.rename(1, "H")
    assert await machine.retire()
    assert machine.entries() == {1: ["H"]}


@pytest.mark.parametrize("half_retired", [False, True])
@pytest.mark.parametrize("onward", ["A", "D", "C"])
async def test_only_its_own_visits_follow_from_a_name_still_being_retired(tmp_path, monkeypatch, onward, half_retired):
    from main_logic.visit.spool import VisitSpool
    from tests.unit.visit_memory_test_helpers import ln, make_visit, vid

    machine = _Machine(tmp_path, {1: "A", 2: "C", 9: "B"})
    await machine.visit(1, 2, 9)
    # A transcript of the deleted 9 from before files carried a uid is found by its name alone
    legacy = tmp_path / "visit_spool" / f"{vid(2)}.jsonl"
    legacy.parent.mkdir(exist_ok=True)
    legacy.write_text(json.dumps({"v": 1, "visit_id": vid(2), "own_char": "B"}) + "\n", encoding="utf-8")
    await make_visit(tmp_path, vid(3), [ln(1)], own_char="B", own_char_uid=machine.uid(9))
    await machine.delete(9)
    if half_retired:
        async def failing(cls, *_args, **_kw):
            raise OSError("spool locked")

        with monkeypatch.context() as patch:
            patch.setattr(VisitSpool, "retire_char", classmethod(failing))
            assert not await machine.retire()
        # The roster is cleared, the transcript is not
        (item,) = json.loads((tmp_path / "visit_peers.json").read_text(encoding="utf-8"))["pending_retire"]
        assert item["roster_done"] is True
    machine.snapshot({1: "B"})
    await make_visit(tmp_path, vid(1), [ln(1)], own_char="B", own_char_uid=machine.uid(1))
    # Back, onward, or into a circle: 2 takes the old name while 1 takes 2's
    machine.snapshot({1: onward, **({2: "A"} if onward == "C" else {})})
    assert await machine.reconcile() == frozenset()
    assert (await VisitSpool(tmp_path, vid(1)).read_state())["own_char"] == onward
    # Mutation: renaming every file under B takes 9's along, where its retirement no longer finds it
    assert json.loads(legacy.read_text(encoding="utf-8").splitlines()[0])["own_char"] == "B"
    assert (await VisitSpool(tmp_path, vid(3)).read_state())["own_char"] == "B"
    assert await machine.retire()
    assert not legacy.exists() and await VisitSpool(tmp_path, vid(3)).read_state() is None
    assert (await VisitSpool(tmp_path, vid(1)).read_state())["own_char"] == onward


async def test_a_removal_that_rolled_back_does_not_leave_live_entries_behind(tmp_path, monkeypatch):
    machine = _Machine(tmp_path, {1: "A"})
    await machine.visit(1)
    machine.snapshot({1: "B"})

    async def failing(*_args):
        raise OSError("roster locked")

    with monkeypatch.context() as patch:
        patch.setattr(lc, "clear_roster_marker", failing)
        with pytest.raises(OSError):
            await machine.reconcile()
    assert machine.entries() == {1: ["B"]}
    # The import that was to drop 1 rolled back: its retirement of B clears nothing any more
    machine.snapshot({}, gone={1}, commit=False)
    machine.snapshot({1: "C"})
    # Reconciled before that retirement is replayed (mutation: taking B's entries for a deleted character's strands them)
    assert await machine.reconcile() == frozenset()
    assert await machine.retire()
    assert machine.entries() == {1: ["C"]}


async def test_removing_a_character_never_clears_a_name_a_rolled_back_import_was_to_give_it(tmp_path):
    machine = _Machine(tmp_path, {1: "A", 3: "B"})
    await machine.visit(1, 3)
    machine.snapshot({1: "B"}, gone={3}, commit=False)
    # 1 never was B: removing it now must leave 3's entries there alone (mutation: retiring every name of its marker loses them)
    machine.snapshot({3: "A"}, gone={1})
    assert await machine.retire()
    assert await machine.reconcile() == frozenset()
    assert machine.entries() == {3: ["A"]}


async def test_entries_made_under_a_name_once_its_retirement_is_done_follow(tmp_path):
    machine = _Machine(tmp_path, {1: "A", 9: "B"})
    await machine.visit(1, 9)
    await machine.delete(9)
    machine.snapshot({1: "B"})
    assert await machine.retire()
    await machine.visit(1)
    machine.snapshot({1: "A"})
    assert await machine.reconcile() == frozenset()
    assert machine.entries() == {1: ["A"]}


async def test_renaming_a_character_whose_rename_waits_for_a_queued_one_settles_both(tmp_path):
    machine = _Machine(tmp_path, {1: "B", 2: "E"})
    await machine.visit(1, 2)
    machine.snapshot({1: "C", 2: "B"})
    # 2's marker is in the slot, waiting for the queued 1 to leave B (mutation: calling that ambiguous refuses the rename)
    data = json.loads((tmp_path / "visit_peers.json").read_text(encoding="utf-8"))
    data["pending_rename"], data["pending_rename_queue"] = data["pending_rename_queue"][0], [data["pending_rename"]]
    (tmp_path / "visit_peers.json").write_text(json.dumps(data), encoding="utf-8")
    await machine.rename(2, "G")
    assert machine.markers() == []
    assert machine.entries() == {1: ["C"], 2: ["G"]}


async def _behind_a_rename_stuck_for_good(root):
    """3's rename E -> C is ambiguous for good, 4 being called C: their snapshot traded names, which is never recorded."""
    machine = _Machine(root, {1: "A", 2: "Y", 3: "E", 4: "X", 6: "F"})
    await machine.visit(1, 2, 3, 6)
    await machine.rename(3, "C", crash=True)
    machine.snapshot({3: "X", 4: "C"}, recorded=False)
    return machine


@pytest.mark.parametrize("steps", [
    pytest.param([{1: "E"}, {2: "A"}], id="directly"),
    pytest.param([{6: "E"}, {1: "F"}, {2: "A"}], id="over-another-rename"),
])
async def test_the_holder_of_a_lent_name_can_be_deleted_while_the_lender_waits_for_good(tmp_path, steps):
    machine = await _behind_a_rename_stuck_for_good(tmp_path)
    for step in steps:
        machine.snapshot(step)
    # 1 left A to 2 but cannot move on until 3 or 4 is deleted: say so (mutation: answering "retry later" names nobody)
    with pytest.raises(lc.RenamePendingElsewhere) as caught:
        await machine.rename(2, "Z")
    assert caught.value.ambiguous == ("X", "C")
    # Deleting 2 goes ahead (mutation: refusing it leaves no way out) and keeps what 1 has under A
    await machine.delete(2)
    assert await machine.retire()
    assert machine.entries()[1] == ["A"]
    await machine.delete(4)
    assert await machine.retire()
    assert await machine.reconcile() == frozenset()
    assert machine.markers() == []
    assert machine.entries()[1] == [machine.names[1]] and machine.entries()[3] == ["X"]


async def test_a_name_an_ambiguous_rename_only_reserves_still_says_whom_to_delete(tmp_path):
    machine = await _behind_a_rename_stuck_for_good(tmp_path)
    machine.snapshot({3: "G"}, commit=False)
    assert await lc.name_marker_state(tmp_path, "G") == lc.NAME_RENAMING
    pending = []
    await lc.reconcile_renames(tmp_path, *(await machine.load()), pending_markers=pending)
    # Mutation: leaving G out answers "retry later" for a name that only a deletion frees
    ((marker, held),) = pending
    assert "G" in held
    assert lc.conflicting_characters(marker, held, machine.uid_of()) == ("X", "C")
    # Whoever really gets that name has nothing to do with the conflict: it is not named, and its own rename settles
    taken = {**marker, "old": "E", "new": "G", "chained": ["C"], "unowned": ["G"]}
    assert lc.conflicting_characters(taken, held, {**machine.uid_of(), "G": machine.uid(6)}) == ("X", "C")
    machine.snapshot({6: "G"})
    await machine.reconcile()
    assert machine.entries()[6] == ["G"]
