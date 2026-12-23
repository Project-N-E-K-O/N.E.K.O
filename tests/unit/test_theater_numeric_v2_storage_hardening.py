"""Numeric v2 storage hardening: portable delete manifests, share-violation retries, quarantine privacy."""

from __future__ import annotations

import asyncio
import errno
import json
import os
from pathlib import Path
import shutil
import threading
from types import SimpleNamespace

import pytest

from services.theater import numeric_v2_archive, numeric_v2_maintenance, numeric_v2_store
from services.theater.numeric_v2_registry import NumericV2PackageRegistry
from services.theater.numeric_v2_runtime import NumericV2Engine, NumericV2Runtime
from services.theater.numeric_v2_store import update_numeric_v2_character_bindings
from tests.unit.test_theater_numeric_v2_runtime import _binding, _branch_story, _opening


def test_completed_maintenance_does_not_resolve_unrelated_character_ids(tmp_path, monkeypatch):
    monkeypatch.setattr(numeric_v2_maintenance, '_MAINTAINED_ROOTS', {str(tmp_path.resolve())})

    def fail_ids():
        raise PermissionError('unrelated old character cannot be written')

    assert numeric_v2_maintenance.maintain_numeric_v2_storage_once(
        tmp_path, NumericV2PackageRegistry(tmp_path / 'packages'), character_ids_by_name=fail_ids) is None


def _break_manifest_reads(monkeypatch):
    """Make reading any persisted manifest fail the way a broken share would."""

    original = Path.read_text

    def failing_read(self, *args, **kwargs):
        if self.name == "manifest.json":
            raise OSError(5, "manifest unreadable")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", failing_read)


def test_unreadable_delete_manifest_blocks_the_story_its_directory_names(tmp_path, monkeypatch):
    """A manifest this pass cannot read still blocks its story from the cleanup (5027901453)."""

    transactions = tmp_path / "numeric_v2" / "delete_transactions"
    transaction = transactions / ("stale_story-" + "a" * 32)
    transaction.mkdir(parents=True)
    (transaction / "manifest.json").write_text("{}", encoding="utf-8")
    _break_manifest_reads(monkeypatch)

    blocked = numeric_v2_maintenance.recover_numeric_v2_delete_transactions(tmp_path)

    assert blocked == {"stale_story"}


def test_unattributable_delete_transaction_fails_the_recovery_pass(tmp_path, monkeypatch):
    """A transaction that cannot be read or attributed must stop the pass, not pass silently."""

    transactions = tmp_path / "numeric_v2" / "delete_transactions"
    transaction = transactions / "not_one_of_ours"
    transaction.mkdir(parents=True)
    (transaction / "manifest.json").write_text("{}", encoding="utf-8")
    _break_manifest_reads(monkeypatch)

    with pytest.raises(OSError):
        numeric_v2_maintenance.recover_numeric_v2_delete_transactions(tmp_path)


def test_maintenance_barrier_kept_from_an_earlier_pass_still_guards_the_cleanup(tmp_path, monkeypatch):
    """A story blocked by an earlier pass must keep its receipts even when this pass cannot read it."""

    root = tmp_path / "theater"
    (root / "numeric_v2").mkdir(parents=True)
    key = str(root.resolve())
    monkeypatch.setattr(numeric_v2_maintenance, "_MAINTAINED_ROOTS", set())
    monkeypatch.setattr(
        numeric_v2_maintenance, "_RECOVERY_BLOCKED_STORIES", {key: frozenset({"stale_story"})},
    )
    # This pass cannot read the stale story's manifest, so it reports no failure of its own.
    monkeypatch.setattr(
        numeric_v2_maintenance, "recover_numeric_v2_delete_transactions",
        lambda *args, **kwargs: set(),
    )
    audit_skips = []
    cleanup_skips = []

    def record_audit(theater_root, registry, *, character_ids_by_name, skip_story_ids=None):
        audit_skips.append(set(skip_story_ids or ()))
        return {}

    def record_cleanup(self, active_session_ids, *, skip_story_ids=None):
        cleanup_skips.append(set(skip_story_ids or ()))
        return {"receipts_removed": 0, "pointers_removed": 0}

    monkeypatch.setattr(numeric_v2_maintenance, "audit_numeric_v2_storage", record_audit)
    monkeypatch.setattr(
        numeric_v2_archive.NumericV2ArchiveStore, "cleanup_receipts", record_cleanup,
    )
    numeric_v2_maintenance.maintain_numeric_v2_storage_once(
        root, NumericV2PackageRegistry(root / "numeric_v2" / "packages"), character_ids_by_name={},
    )

    assert audit_skips == [{"stale_story"}]
    assert cleanup_skips == [{"stale_story"}], "the kept barrier must reach the receipt cleanup"
    assert numeric_v2_maintenance._RECOVERY_BLOCKED_STORIES[key] == frozenset({"stale_story"})


async def _prepared_interrupted_delete(theater_root):
    story = _branch_story()
    story_id = story["meta"]["story_id"]
    registry = NumericV2PackageRegistry(theater_root / "numeric_v2" / "packages")
    registry.import_package(story)
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(story), theater_root)
    stored = await runtime.start_session(
        session_id="runtime_delete_migrated",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    transaction_dir, manifest_path, manifest = numeric_v2_maintenance._prepare_delete_transaction(
        theater_root, registry, story_id,
    )
    # Simulate the crash after the destructive phase started.
    await numeric_v2_store.delete_numeric_v2_sessions(theater_root, story_id=story_id)
    registry.delete_package(story_id)
    return story_id, stored.session.session_id, manifest_path, manifest


def _migrate(old_root, new_root):
    shutil.copytree(old_root, new_root)
    shutil.rmtree(old_root)


@pytest.mark.asyncio
async def test_delete_manifest_is_portable_across_storage_root_migration(tmp_path):
    old_root = tmp_path / "old" / "theater"
    new_root = tmp_path / "new" / "theater"
    story_id, session_id, manifest_path, manifest = await _prepared_interrupted_delete(old_root)
    assert not any(
        str(value).startswith(str(tmp_path))
        for value in manifest.values()
        if isinstance(value, str)
    )

    _migrate(old_root, new_root)
    numeric_v2_maintenance.recover_numeric_v2_delete_transactions(new_root)

    assert (new_root / "numeric_v2" / "packages" / f"{story_id}.json").is_file()
    assert (new_root / "numeric_v2" / "sessions" / f"{session_id}.json").is_file()
    assert not old_root.exists()
    assert not list((new_root / "numeric_v2" / "delete_transactions").iterdir())


@pytest.mark.asyncio
async def test_legacy_absolute_manifest_is_mapped_onto_current_root(tmp_path):
    old_root = tmp_path / "old" / "theater"
    new_root = tmp_path / "new" / "theater"
    story_id, session_id, manifest_path, manifest = await _prepared_interrupted_delete(old_root)
    legacy = dict(manifest)
    for key in numeric_v2_maintenance._MANIFEST_PATH_KEYS:
        legacy[key] = str(old_root / manifest[key])
    manifest_path.write_text(json.dumps(legacy), encoding="utf-8")

    _migrate(old_root, new_root)
    numeric_v2_maintenance.recover_numeric_v2_delete_transactions(new_root)

    assert (new_root / "numeric_v2" / "packages" / f"{story_id}.json").is_file()
    assert (new_root / "numeric_v2" / "sessions" / f"{session_id}.json").is_file()
    assert not old_root.exists()


@pytest.mark.asyncio
async def test_unmappable_legacy_manifest_is_kept_and_never_restored_elsewhere(tmp_path):
    old_root = tmp_path / "old" / "theater"
    new_root = tmp_path / "new" / "theater"
    story_id, session_id, manifest_path, manifest = await _prepared_interrupted_delete(old_root)
    legacy = dict(manifest)
    legacy["session_root"] = str(tmp_path / "elsewhere" / "sessions")
    manifest_path.write_text(json.dumps(legacy), encoding="utf-8")

    _migrate(old_root, new_root)
    numeric_v2_maintenance.recover_numeric_v2_delete_transactions(new_root)

    assert not (tmp_path / "elsewhere").exists()
    assert not (new_root / "numeric_v2" / "packages" / f"{story_id}.json").exists()
    assert len(list((new_root / "numeric_v2" / "delete_transactions").iterdir())) == 1
    # Recovery keeps this manifest for manual recovery and frees its story, so the app must not
    # answer "pending" for it: the delete that would clear the transaction is refused by that same
    # answer, and no restart ever replays the manifest (5028571211).
    assert numeric_v2_maintenance.numeric_v2_story_recovery_pending(new_root, story_id) is False


def test_unknown_delete_transaction_state_does_not_lock_the_story(tmp_path, monkeypatch):
    """A state this version does not know is kept, not replayed, by recovery (5028571211)."""

    monkeypatch.setattr(numeric_v2_maintenance, "_RECOVERY_BLOCKED_STORIES", {})
    transaction = _pending_delete_transaction(tmp_path, name=f"story_future-{'1' * 32}")
    (transaction / "manifest.json").write_text(json.dumps({
        "schema": numeric_v2_maintenance.DELETE_TRANSACTION_SCHEMA,
        "story_id": "story_future",
        "state": "compacting",
    }), encoding="utf-8")

    assert numeric_v2_maintenance.numeric_v2_story_recovery_pending(
        tmp_path, "story_future",
    ) is False
    blocked = numeric_v2_maintenance.recover_numeric_v2_delete_transactions(tmp_path)

    assert blocked == set()
    assert transaction.is_dir(), "the backup must stay for manual recovery"
    assert numeric_v2_maintenance.numeric_v2_story_recovery_pending(
        tmp_path, "story_future",
    ) is False


def test_a_prepared_delete_transaction_still_keeps_its_story_pending(tmp_path, monkeypatch):
    """The parity fix must not drop the block a replayable transaction still needs (5028571211)."""

    monkeypatch.setattr(numeric_v2_maintenance, "_RECOVERY_BLOCKED_STORIES", {})
    transaction = _pending_delete_transaction(tmp_path, name=f"story_replay-{'2' * 32}")
    (transaction / "manifest.json").write_text(json.dumps({
        "schema": numeric_v2_maintenance.DELETE_TRANSACTION_SCHEMA,
        "story_id": "story_replay",
        "state": "prepared",
    }), encoding="utf-8")

    assert numeric_v2_maintenance.numeric_v2_story_recovery_pending(
        tmp_path, "story_replay",
    ) is True
    assert numeric_v2_maintenance.numeric_v2_story_recovery_pending(
        tmp_path, "story_other",
    ) is False


def test_manifest_path_rejects_parent_traversal(tmp_path):
    with pytest.raises(numeric_v2_maintenance._UnresolvableManifestPathError):
        numeric_v2_maintenance._manifest_path({"session_root": "../escape"}, "session_root", tmp_path)
    with pytest.raises(numeric_v2_maintenance._UnresolvableManifestPathError):
        numeric_v2_maintenance._manifest_path(
            {"session_root": str(tmp_path / ".." / "escape")}, "session_root", tmp_path,
        )


def _flaky(monkeypatch, target_owner, name, *, failures, predicate):
    original = getattr(target_owner, name)
    calls = {"failed": 0}

    def flaky(*args, **kwargs):
        if predicate(*args) and calls["failed"] < failures:
            calls["failed"] += 1
            raise PermissionError(32, "The process cannot access the file")
        return original(*args, **kwargs)

    monkeypatch.setattr(target_owner, name, flaky)
    return calls


def _simulate_windows(monkeypatch):
    monkeypatch.setattr(numeric_v2_archive, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(numeric_v2_archive, "time", SimpleNamespace(sleep=lambda _: None))


def test_story_session_index_retries_windows_share_violation(tmp_path, monkeypatch):
    _simulate_windows(monkeypatch)
    index = tmp_path / "numeric_v2" / "story_sessions.json"
    replace_calls = _flaky(
        monkeypatch, os, "replace", failures=2,
        predicate=lambda source, target, *rest: Path(target) == index,
    )
    numeric_v2_store._write_story_session_slots(index, {"story": {"char": "session"}})
    read_calls = _flaky(
        monkeypatch, Path, "read_text", failures=2,
        predicate=lambda path, *rest: path == index,
    )

    assert numeric_v2_store._read_story_session_slots(index) == {"story": {"char": "session"}}
    assert replace_calls["failed"] == 2
    assert read_calls["failed"] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("exclusive", [True, False])
async def test_session_file_io_retries_windows_share_violation(tmp_path, monkeypatch, exclusive):
    story = _branch_story()
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(story), tmp_path)
    stored = await runtime.start_session(
        session_id="runtime_share_violation",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    store = runtime.store
    target = store._path(
        "runtime_share_violation_copy" if exclusive else "runtime_share_violation"
    )
    _simulate_windows(monkeypatch)
    replace_calls = _flaky(
        monkeypatch, os, "replace", failures=2,
        predicate=lambda source, destination, *rest: Path(destination) == target,
    )
    store._write(target, stored, exclusive=exclusive)
    read_calls = _flaky(
        monkeypatch, Path, "read_text", failures=2,
        predicate=lambda candidate, *rest: candidate == target,
    )

    assert store._read(target).session.session_id == stored.session.session_id
    assert replace_calls["failed"] == 2
    assert read_calls["failed"] == 2


_OTHER_CHARACTER = "character_22222222222222222222222222222222"


def _quarantine_copy(theater_root, source, session_id, *, reason="invalid", mutate=None, raw=None):
    """Place one session-quarantine file named exactly like the startup audit does."""
    quarantine_root = theater_root / "numeric_v2" / "quarantine"
    staging = theater_root / "staging"
    staging.mkdir(exist_ok=True)
    # The audit quarantines ``sessions/<session_id>.json`` and keeps that name as the suffix.
    staged = staging / f"{session_id}.json"
    if raw is not None:
        staged.write_text(raw, encoding="utf-8")
    else:
        payload = json.loads(source.read_text(encoding="utf-8"))
        if mutate is not None:
            mutate(payload)
        staged.write_text(json.dumps(payload), encoding="utf-8")
    before = set(quarantine_root.glob("*")) if quarantine_root.is_dir() else set()
    numeric_v2_maintenance._quarantine_session(staged, quarantine_root, reason)
    (created,) = set(quarantine_root.glob("*")) - before
    return created


async def _quarantine_fixture(theater_root):
    """One live Lan session plus quarantined copies: own, other character, other story, unknown."""
    story = _branch_story()
    story_id = story["meta"]["story_id"]
    registry = NumericV2PackageRegistry(theater_root / "numeric_v2" / "packages")
    registry.import_package(story)
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(story), theater_root)
    stored = await runtime.start_session(
        session_id="runtime_quarantine_live",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    source = runtime.store._path(stored.session.session_id)

    def rebind(session_id, **binding):
        def mutate(payload):
            payload["session"]["session_id"] = session_id
            payload["session"]["catgirl_binding"].update(binding)
        return mutate

    def restory(payload):
        payload["session"]["session_id"] = "runtime_other_story"
        payload["session"]["story_package_id"] = "other_story"

    files = {
        # Duplicate of the live session: attributable by its name/session id.
        "duplicate": _quarantine_copy(
            theater_root, source, stored.session.session_id, reason="duplicate",
        ),
        "own": _quarantine_copy(
            theater_root, source, "runtime_own_old", mutate=rebind("runtime_own_old"),
        ),
        "other_character": _quarantine_copy(
            theater_root, source, "runtime_other_char",
            mutate=rebind("runtime_other_char", character_id=_OTHER_CHARACTER, catgirl_name="Other"),
        ),
        "other_story": _quarantine_copy(
            theater_root, source, "runtime_other_story", mutate=restory,
        ),
        "unknown": _quarantine_copy(theater_root, source, "runtime_corrupt", raw="{broken"),
        # Unparseable, but its name still records an in-scope session id.
        "corrupt_live": _quarantine_copy(
            theater_root, source, stored.session.session_id, raw="{broken",
        ),
        # Another character that once used the same display name.
        "same_name_other": _quarantine_copy(
            theater_root, source, "runtime_same_name",
            mutate=rebind("runtime_same_name", character_id=_OTHER_CHARACTER),
        ),
    }
    return story_id, registry, runtime, stored, files


@pytest.mark.asyncio
async def test_quarantined_session_attribution_follows_archive_policy(tmp_path):
    story_id, _registry, _runtime, stored, files = await _quarantine_fixture(tmp_path)
    store = numeric_v2_archive.NumericV2ArchiveStore(tmp_path)

    character_scope = dict(
        character_id=_binding()["character_id"],
        legacy_catgirl_name="Lan",
        session_ids=[stored.session.session_id],
    )
    assert set(store.quarantined_session_paths(**character_scope, include_unattributable=True)) == {
        files["duplicate"], files["own"], files["other_story"], files["unknown"],
        files["corrupt_live"],
    }
    assert set(store.quarantined_session_paths(**character_scope)) == {
        files["duplicate"], files["own"], files["other_story"], files["corrupt_live"],
    }
    # Package delete: story scope, attributable only.
    assert set(store.quarantined_session_paths(
        story_id=story_id, session_ids=[stored.session.session_id],
    )) == {
        files["duplicate"], files["own"], files["other_character"], files["corrupt_live"],
        files["same_name_other"],
    }


@pytest.mark.asyncio
async def test_a_renamed_character_still_owns_quarantined_copies_named_for_its_old_name(tmp_path):
    """A rename never touches the quarantine, so its copies keep the old name (5028571231)."""

    story_id, _registry, _runtime, stored, files = await _quarantine_fixture(tmp_path)
    store = numeric_v2_archive.NumericV2ArchiveStore(tmp_path)
    character = _binding()
    session_id = stored.session.session_id

    def keep_only_the_old_name(payload):
        payload["session"]["catgirl_binding"].pop("character_id", None)

    renamed = _quarantine_copy(
        tmp_path, files["duplicate"], session_id, mutate=keep_only_the_old_name,
    )

    def name_somebody_else(payload):
        binding = payload["session"]["catgirl_binding"]
        binding.pop("character_id", None)
        binding["catgirl_name"] = "Someone Else"
        payload["session"]["session_id"] = "runtime_foreign_name"

    foreign = _quarantine_copy(
        tmp_path, files["duplicate"], "runtime_foreign_name", mutate=name_somebody_else,
    )

    store.public_archive_quarantine_root.mkdir(parents=True, exist_ok=True)
    archive = (
        store.public_archive_quarantine_root
        / numeric_v2_archive.quarantined_file_name("invalid", f"{store._session_key(session_id)}.json")
    )
    store._write(archive, {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": story_id,
        "session_id": session_id,
        "catgirl_name": character["catgirl_name"],
        "revision": 2,
        "turns": [],
    })

    scope = dict(
        character_id=character["character_id"],
        legacy_catgirl_name="新名字",
        session_ids=[session_id],
        include_unattributable=True,
    )

    assert renamed in store.quarantined_session_paths(**scope)
    assert archive in store.quarantined_public_archive_paths(story_id=story_id, **scope)
    # A file that names somebody else and records no id of its own is not handed to
    # ``include_unattributable``: that would erase another character's transcript.
    assert foreign not in store.quarantined_session_paths(**scope)
    # An explicit character id that differs still vetoes, so the 5017134743 mis-delete stays fixed.
    assert files["other_character"] not in store.quarantined_session_paths(**scope)

@pytest.mark.asyncio
async def test_quarantined_session_name_keeps_attributing_the_legacy_long_nonce(tmp_path):
    _story_id, _registry, _runtime, stored, files = await _quarantine_fixture(tmp_path)
    store = numeric_v2_archive.NumericV2ArchiveStore(tmp_path)
    session_id = stored.session.session_id
    # Unparseable, so only the name can attribute it; files quarantined before the
    # nonce was shortened carry a full 32-hex uuid.
    legacy = files["corrupt_live"].with_name(f"invalid-1700000000000-{'a' * 32}-{session_id}.json")
    files["corrupt_live"].rename(legacy)

    assert legacy in store.quarantined_session_paths(session_ids=[session_id])
    assert files["unknown"] not in store.quarantined_session_paths(session_ids=[session_id])


def test_quarantined_public_archive_name_fits_windows_path_budget():
    # Without long-path support Windows fails a move past 260 characters, and
    # the theater root sits under the user's documents folder.
    original = f"{'e' * 64}.json"
    name = numeric_v2_archive.quarantined_file_name("invalid", original)

    assert name.endswith(f"-{original}")
    assert numeric_v2_archive._QUARANTINED_ARCHIVE_KEY_RE.search(name).group(1) == "e" * 64
    assert len(name) <= 100


@pytest.mark.asyncio
@pytest.mark.parametrize("fail_commit", [False, True])
async def test_package_delete_erases_attributable_quarantined_sessions_recoverably(
    tmp_path, monkeypatch, fail_commit,
):
    story_id, registry, _runtime, _stored, files = await _quarantine_fixture(tmp_path)
    contents = {name: path.read_bytes() for name, path in files.items()}
    if fail_commit:
        monkeypatch.setattr(
            registry, "delete_package", lambda _story_id: (_ for _ in ()).throw(OSError("busy")),
        )
        with pytest.raises(OSError):
            await numeric_v2_maintenance.delete_numeric_v2_story_transactionally(
                tmp_path, registry, story_id,
            )
        assert {name: path.read_bytes() for name, path in files.items()} == contents
        return

    await numeric_v2_maintenance.delete_numeric_v2_story_transactionally(tmp_path, registry, story_id)

    assert not files["duplicate"].exists()
    assert not files["own"].exists()
    assert not files["other_character"].exists()
    assert not files["corrupt_live"].exists()
    # Another story's copy and the unattributable one survive a package delete.
    assert files["other_story"].read_bytes() == contents["other_story"]
    assert files["unknown"].read_bytes() == contents["unknown"]


@pytest.mark.asyncio
async def test_package_delete_stops_when_receipts_cannot_be_backed_up(tmp_path, monkeypatch):
    """An unlistable receipt root must abort the backup instead of deleting without copies."""

    story = _branch_story()
    story_id = story["meta"]["story_id"]
    registry = NumericV2PackageRegistry(tmp_path / "numeric_v2" / "packages")
    registry.import_package(story)
    store = numeric_v2_archive.NumericV2ArchiveStore(tmp_path)
    store.root.mkdir(parents=True, exist_ok=True)
    receipt_id = "theater_end_" + "5" * 40
    store._write(store._receipt_path(receipt_id), {
        "schema": "neko.theater.numeric.v2.end-receipt",
        "receipt_id": receipt_id,
        "story_id": story_id,
        "session_id": "receipt_backup_scan",
        "revision": 0,
        "character_id": _binding()["character_id"],
        "status": "written",
    })
    real_scandir = os.scandir

    def guarded_scandir(path="."):
        # shutil.rmtree on POSIX lists through an integer directory descriptor; passing that to
        # Path() would raise TypeError and mask the cleanup path this test is about.
        if isinstance(path, int):
            return real_scandir(path)
        if Path(path) == store.root:
            raise OSError(5, "I/O error")
        return real_scandir(path)

    # Path.glob used to hide this failure, leaving the receipt out of the backup the rollback needs.
    monkeypatch.setattr("services.theater.numeric_v2_archive.os.scandir", guarded_scandir)
    with pytest.raises(numeric_v2_archive.NumericV2ArchiveError):
        numeric_v2_maintenance._prepare_delete_transaction(tmp_path, registry, story_id)
    with pytest.raises(numeric_v2_store.NumericV2StoreError) as excinfo:
        await numeric_v2_maintenance.delete_numeric_v2_story_transactionally(tmp_path, registry, story_id)
    assert str(excinfo.value) == "numeric_story_delete_backup_failed"
    assert (tmp_path / "numeric_v2" / "packages" / f"{story_id}.json").is_file()
    assert store._receipt_path(receipt_id).is_file()
    leftover = tmp_path / "numeric_v2" / "delete_transactions"
    assert not leftover.exists() or not list(leftover.iterdir())


@pytest.mark.asyncio
async def test_interrupted_package_delete_restores_quarantined_sessions(tmp_path):
    story_id, registry, _runtime, _stored, files = await _quarantine_fixture(tmp_path)
    contents = {name: path.read_bytes() for name, path in files.items()}
    _dir, _manifest_path, manifest = numeric_v2_maintenance._prepare_delete_transaction(
        tmp_path, registry, story_id,
    )
    for name in manifest["quarantined_session_files"]:
        (tmp_path / "numeric_v2" / "quarantine" / name).unlink()

    numeric_v2_maintenance.recover_numeric_v2_delete_transactions(tmp_path)

    assert {name: path.read_bytes() for name, path in files.items()} == contents


@pytest.mark.asyncio
async def test_forget_erases_story_character_quarantined_sessions(tmp_path):
    story_id, _registry, _runtime, stored, files = await _quarantine_fixture(tmp_path)
    store = numeric_v2_archive.NumericV2ArchiveStore(tmp_path)

    pending = store.prepare_forget(
        story_id=story_id,
        character_id=_binding()["character_id"],
        legacy_catgirl_name="Lan",
        session=stored.session,
    )
    store.delete_forget_files(pending)

    assert not files["duplicate"].exists()
    assert not files["own"].exists()
    assert not files["unknown"].exists()
    assert not files["corrupt_live"].exists()
    assert files["other_character"].is_file()
    assert files["same_name_other"].is_file()
    assert files["other_story"].is_file()


def test_forget_rejects_path_like_quarantined_session_names(tmp_path):
    store = numeric_v2_archive.NumericV2ArchiveStore(tmp_path)
    with pytest.raises(numeric_v2_archive.NumericV2ArchiveError):
        store.delete_forget_files({
            "archive_files": [],
            "receipt_files": [],
            "quarantined_session_files": ["../sessions/live.json"],
        })


@pytest.mark.asyncio
async def test_character_delete_snapshots_and_erases_quarantined_sessions(tmp_path):
    from main_routers.characters_router import crud

    _story_id, _registry, _runtime, stored, files = await _quarantine_fixture(tmp_path)
    purge = await crud.collect_numeric_v2_character_purge(
        tmp_path, character_id=_binding()["character_id"], legacy_catgirl_name="Lan",
    )
    erased = {
        files["duplicate"], files["own"], files["other_story"], files["unknown"],
        files["corrupt_live"],
    }
    assert set(purge.quarantined_session_paths) == erased
    assert erased <= set(purge.snapshot_targets())

    await crud.purge_numeric_v2_character_data(purge)

    assert not any(path.exists() for path in erased)
    assert files["other_character"].is_file()
    assert files["same_name_other"].is_file()


@pytest.mark.asyncio
async def test_character_delete_scan_runs_off_event_loop(tmp_path, monkeypatch):
    from main_routers.characters_router import crud

    await _quarantine_fixture(tmp_path)
    loop_thread = threading.get_ident()
    observed: dict[str, list[int]] = {}

    def record(owner, name):
        original = getattr(owner, name)

        def wrapper(*args, **kwargs):
            observed.setdefault(name, []).append(threading.get_ident())
            return original(*args, **kwargs)

        monkeypatch.setattr(owner, name, wrapper)

    record(crud, "list_numeric_v2_sessions")
    record(crud, "list_numeric_v2_public_archives")
    record(numeric_v2_archive.NumericV2ArchiveStore, "receipt_paths_for_scope")
    purge = await crud.collect_numeric_v2_character_purge(
        tmp_path, character_id=_binding()["character_id"], legacy_catgirl_name="Lan",
    )

    assert purge.session_paths
    assert set(observed) == {
        "list_numeric_v2_sessions", "list_numeric_v2_public_archives", "receipt_paths_for_scope",
    }
    assert all(ident != loop_thread for idents in observed.values() for ident in idents)


_OFF_LOOP_IO = (
    "list_numeric_v2_sessions",
    "_read_story_session_slots",
    "_atomic_write_json_payload",
    "_write_story_session_slots",
)


@pytest.mark.asyncio
async def test_character_binding_update_runs_file_io_off_event_loop(tmp_path, monkeypatch):
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(_branch_story()), tmp_path)
    stored = await runtime.start_session(
        session_id="runtime_rename_off_loop",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    loop_thread = threading.get_ident()
    observed: dict[str, list[int]] = {}

    def record(name):
        original = getattr(numeric_v2_store, name)

        def wrapper(*args, **kwargs):
            observed.setdefault(name, []).append(threading.get_ident())
            return original(*args, **kwargs)

        monkeypatch.setattr(numeric_v2_store, name, wrapper)

    for name in _OFF_LOOP_IO:
        record(name)
    renamed = {**_binding(), "catgirl_name": "Lan Renamed"}

    assert await update_numeric_v2_character_bindings(
        tmp_path,
        character_id=_binding()["character_id"],
        legacy_catgirl_name="Lan",
        catgirl_binding=renamed,
    ) == 1

    assert set(observed) == set(_OFF_LOOP_IO)
    assert all(ident != loop_thread for idents in observed.values() for ident in idents)
    restored = await runtime.restore_story_session(renamed)
    assert restored is not None
    assert restored.session.session_id == stored.session.session_id
    assert restored.session.catgirl_binding["catgirl_name"] == "Lan Renamed"


@pytest.mark.asyncio
async def test_cancelled_character_binding_update_keeps_session_lock_until_write_ends(
    tmp_path, monkeypatch,
):
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(_branch_story()), tmp_path)
    stored = await runtime.start_session(
        session_id="runtime_rename_cancel",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    writing = threading.Event()
    release = threading.Event()
    original_write = numeric_v2_store._atomic_write_json_payload

    def blocking_write(path, payload):
        writing.set()
        assert release.wait(timeout=5)
        return original_write(path, payload)

    monkeypatch.setattr(numeric_v2_store, "_atomic_write_json_payload", blocking_write)
    renamed = {**_binding(), "catgirl_name": "Lan Renamed"}
    update = asyncio.create_task(update_numeric_v2_character_bindings(
        tmp_path,
        character_id=_binding()["character_id"],
        legacy_catgirl_name="Lan",
        catgirl_binding=renamed,
    ))
    assert await asyncio.to_thread(writing.wait, 5)
    update.cancel()
    load = asyncio.create_task(runtime.store.load(stored.session.session_id))
    await asyncio.sleep(0.05)
    # The session path lock stays with the cancelled rename until its worker ends.
    assert not update.done()
    assert not load.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await update
    loaded = await load
    assert loaded is not None
    assert loaded.session.catgirl_binding["catgirl_name"] == "Lan Renamed"


@pytest.fixture
def locked_temporary_files(monkeypatch):
    """Simulate Windows: a temp file another process holds open cannot be unlinked."""

    original_unlink = Path.unlink

    def unlink(self, *args, **kwargs):
        if self.name.endswith(".tmp"):
            raise PermissionError(13, "file is being used by another process", str(self))
        return original_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)


@pytest.mark.asyncio
async def test_locked_temp_file_does_not_mask_session_exists(tmp_path, locked_temporary_files):
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(_branch_story()), tmp_path)
    stored = await runtime.start_session(
        session_id="runtime_locked_temp",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    with pytest.raises(numeric_v2_store.NumericV2SessionExistsError):
        runtime.store._write(runtime.store._path("runtime_locked_temp"), stored, exclusive=True)


def test_locked_temp_file_does_not_mask_package_exists(tmp_path, monkeypatch, locked_temporary_files):
    from services.theater.numeric_v2_registry import NumericV2PackageExistsError

    registry = NumericV2PackageRegistry(tmp_path / "packages")
    registry.import_package(_branch_story())
    original_lexists = os.path.lexists
    checks = []

    def lexists(path):
        # Another importer publishes between the fast check and the locked one.
        checks.append(path)
        return original_lexists(path) if len(checks) > 1 else False

    monkeypatch.setattr(os.path, "lexists", lexists)
    with pytest.raises(NumericV2PackageExistsError):
        registry.import_package(_branch_story())


@pytest.mark.parametrize("writer", ["archive", "index", "payload", "manifest"])
def test_locked_temp_file_does_not_mask_replace_failure(tmp_path, monkeypatch, locked_temporary_files, writer):
    def failing_replace(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "replace", failing_replace)
    target = tmp_path / "target.json"
    if writer == "archive":
        with pytest.raises(numeric_v2_archive.NumericV2ArchiveError, match="write_failed"):
            numeric_v2_archive.NumericV2ArchiveStore._write(target, {"a": 1})
    elif writer == "index":
        with pytest.raises(OSError, match="No space left"):
            numeric_v2_store._write_story_session_slots(target, {})
    elif writer == "payload":
        with pytest.raises(OSError, match="No space left"):
            numeric_v2_store._atomic_write_json_payload(target, {"a": 1})
    else:
        with pytest.raises(OSError, match="No space left"):
            numeric_v2_maintenance._atomic_write_manifest(target, {"a": 1})



@pytest.mark.asyncio
async def test_character_delete_erases_her_queued_memory_retractions(tmp_path):
    """Queued retractions target a memory that the character delete removes anyway."""
    from main_routers.characters_router import crud

    store = numeric_v2_archive.NumericV2ArchiveStore(tmp_path)

    def queue(character_id, request_id):
        store.queue_retractions({
            "story_id": "story", "session_id": f"session_{request_id}", "status": "pending",
            "receipt_id": "theater_end_" + "0" * 40, "character_id": character_id,
            "catgirl_name": "Lan", "archive_request_id": request_id, "archive_attempt": 1,
            "archive_through_revision": 2,
        })

    queue(_binding()["character_id"], "own_request")
    queue("character_" + "f" * 32, "other_request")
    purge = await crud.collect_numeric_v2_character_purge(
        tmp_path, character_id=_binding()["character_id"], legacy_catgirl_name="Lan",
    )
    intent_path = store._retract_intent_path("own_request")
    assert intent_path in purge.purge_targets()
    # Workshop unsubscribe persists the same list as a purge intent first.
    numeric_v2_maintenance.write_character_purge_intent(
        tmp_path, character_id=_binding()["character_id"], legacy_catgirl_name="Lan",
        targets=purge.purge_targets(),
    )

    await crud.purge_numeric_v2_character_data(purge)

    assert not intent_path.exists()
    assert store._retract_intent_path("other_request").is_file()


def test_publish_verdict_matches_the_commit_guard_for_an_unorderable_confirmation(tmp_path):
    store = numeric_v2_archive.NumericV2ArchiveStore(tmp_path)
    receipt_id = "theater_end_" + "b" * 40
    receipt = {
        "schema": "neko.theater.numeric.v2.receipt",
        "receipt_id": receipt_id,
        "session_id": "session-unorderable",
        "story_id": "story",
        "character_id": "character",
        "catgirl_name": "Lan",
        "revision": "?",
        "archive_through_revision": "?",
        "status": "written",
        "opening_performed_at": "2026-12-23T00:00:00",
    }
    staged = {
        "schema": "neko.theater.numeric.v2.public-archive",
        "story_id": "story",
        "session_id": "session-unorderable",
        "character_id": "character",
        "catgirl_name": "Lan",
        "opening": {"performed_at": "2026-12-23T00:00:00"},
        "turns": [],
    }
    store._write(store._staged_archive_path(receipt_id), staged)
    # The committer refuses to publish anything under a watermark it cannot order, so a restart
    # that read this copy as publishable would answer "still pending" on every retry, forever.
    assert store._unorderable_confirmed_revision(receipt) is True
    assert store.staged_archive_verdict(receipt) == "unverifiable"

    legacy = {
        key: value for key, value in receipt.items()
        if key not in {"revision", "archive_through_revision"}
    }
    legacy["receipt_id"] = "theater_end_" + "c" * 40
    store._write(store._staged_archive_path(legacy["receipt_id"]), staged)
    # A pre-upgrade receipt records no watermark at all and must keep publishing.
    assert store.staged_archive_verdict(legacy) == "publishable"


def _pending_delete_transaction(tmp_path, name="tx_pending"):
    transaction = tmp_path / "numeric_v2" / "delete_transactions" / name
    (transaction / "manifest.json").parent.mkdir(parents=True, exist_ok=True)
    return transaction


def test_unreadable_delete_manifest_keeps_the_story_pending(tmp_path, monkeypatch):
    """A manifest the file system refuses to read must not read as "nothing pending" (review 5025538382)."""

    monkeypatch.setattr(numeric_v2_maintenance, "_RECOVERY_BLOCKED_STORIES", {})
    transaction = _pending_delete_transaction(tmp_path, name=f"story_pending-{'0' * 32}")
    # A directory in the manifest's place is an unreadable manifest on every platform, and reads the
    # same way a transient share violation does.
    (transaction / "manifest.json").mkdir(parents=True)

    assert numeric_v2_maintenance.numeric_v2_story_recovery_pending(
        tmp_path, "story_pending",
    ) is True
    # The directory is named for that story, so an unrelated story must stay publishable (5026624275).
    assert numeric_v2_maintenance.numeric_v2_story_recovery_pending(tmp_path, "other_story") is False


def test_unreadable_manifest_does_not_block_a_story_whose_id_is_a_prefix(tmp_path, monkeypatch):
    """Story ids may contain hyphens, so a prefix must not borrow another story's block (5026758642)."""

    monkeypatch.setattr(numeric_v2_maintenance, "_RECOVERY_BLOCKED_STORIES", {})
    transaction = _pending_delete_transaction(tmp_path, name=f"story-extra-{'0' * 32}")
    (transaction / "manifest.json").mkdir(parents=True)

    assert numeric_v2_maintenance.numeric_v2_story_recovery_pending(tmp_path, "story-extra") is True
    assert numeric_v2_maintenance.numeric_v2_story_recovery_pending(tmp_path, "story") is False


def test_unlistable_delete_transaction_directory_keeps_the_story_pending(tmp_path, monkeypatch):
    """A transaction directory that cannot be listed fails closed instead of yielding no items (review 5025593145)."""

    monkeypatch.setattr(numeric_v2_maintenance, "_RECOVERY_BLOCKED_STORIES", {})
    transactions = tmp_path / "numeric_v2" / "delete_transactions"
    transactions.mkdir(parents=True)
    original_iterdir = Path.iterdir

    def refuse_this_directory(self):
        if self == transactions:
            raise PermissionError("delete transaction storage is busy")
        return original_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", refuse_this_directory)

    assert numeric_v2_maintenance.numeric_v2_story_recovery_pending(
        tmp_path, "story_pending",
    ) is True


def test_damaged_delete_manifest_is_left_to_startup_recovery(tmp_path, monkeypatch):
    """A manifest startup recovery cannot parse is skipped here too, so the story stays publishable (review 5025593162)."""

    monkeypatch.setattr(numeric_v2_maintenance, "_RECOVERY_BLOCKED_STORIES", {})
    transaction = _pending_delete_transaction(tmp_path)
    (transaction / "manifest.json").write_text("{not json", encoding="utf-8")

    assert numeric_v2_maintenance.numeric_v2_story_recovery_pending(
        tmp_path, "story_pending",
    ) is False


@pytest.mark.asyncio
async def test_recovered_delete_transaction_is_settled_before_cleanup(tmp_path, monkeypatch):
    """A recovered transaction must stop blocking even when its directory cannot be removed (review 5025538394)."""

    monkeypatch.setattr(numeric_v2_maintenance, "_RECOVERY_BLOCKED_STORIES", {})
    story_id, _session_id, manifest_path, _manifest = await _prepared_interrupted_delete(tmp_path)
    original_rmtree = shutil.rmtree

    def leave_the_directory_behind(path, *args, **kwargs):
        # ``ignore_errors=True`` looks exactly like this: the call returns and the directory survives,
        # which is what a Windows share violation leaves behind.
        if Path(path) == manifest_path.parent:
            return
        return original_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(numeric_v2_maintenance.shutil, "rmtree", leave_the_directory_behind)
    blocked = numeric_v2_maintenance.recover_numeric_v2_delete_transactions(tmp_path)

    assert blocked == set()
    assert json.loads(manifest_path.read_text(encoding="utf-8"))["state"] == "rolled_back"
    assert (tmp_path / "numeric_v2" / "packages" / f"{story_id}.json").is_file()
    assert numeric_v2_maintenance.numeric_v2_story_recovery_pending(tmp_path, story_id) is False


def test_recovered_story_loses_its_in_memory_block(tmp_path, monkeypatch):
    """A story this pass restored must not stay blocked until the next process start (review 5025593176)."""

    key = str(tmp_path.resolve())
    monkeypatch.setattr(numeric_v2_maintenance, "_MAINTAINED_ROOTS", set())
    monkeypatch.setattr(
        numeric_v2_maintenance, "_RECOVERY_BLOCKED_STORIES", {key: frozenset({"story_waits"})},
    )

    def recover(theater_root, recovered=None):
        if recovered is not None:
            recovered.add("story_waits")
        return set()

    monkeypatch.setattr(
        numeric_v2_maintenance, "recover_numeric_v2_delete_transactions", recover,
    )
    numeric_v2_maintenance.maintain_numeric_v2_storage_once(
        tmp_path, NumericV2PackageRegistry(tmp_path / "packages"), character_ids_by_name={},
    )

    assert numeric_v2_maintenance._RECOVERY_BLOCKED_STORIES.get(key, frozenset()) == frozenset()
    assert numeric_v2_maintenance.numeric_v2_story_recovery_pending(tmp_path, "story_waits") is False


@pytest.mark.asyncio
async def test_restored_delete_files_are_flushed_before_the_transaction_is_settled(tmp_path, monkeypatch):
    """A settled manifest is fsynced, so each restored copy must reach the disk first (review 6471424502)."""

    monkeypatch.setattr(numeric_v2_maintenance, "_RECOVERY_BLOCKED_STORIES", {})
    story_id, _session_id, manifest_path, _manifest = await _prepared_interrupted_delete(tmp_path)
    events = []
    original_flush = numeric_v2_maintenance._flush_path_to_disk
    original_write = numeric_v2_maintenance._atomic_write_manifest

    def record_flush(path, **kwargs):
        events.append(("flush", Path(path)))
        return original_flush(path, **kwargs)

    def record_write(path, payload):
        events.append(("settle", Path(path)))
        return original_write(path, payload)

    monkeypatch.setattr(numeric_v2_maintenance, "_flush_path_to_disk", record_flush)
    monkeypatch.setattr(numeric_v2_maintenance, "_atomic_write_manifest", record_write)
    numeric_v2_maintenance.recover_numeric_v2_delete_transactions(tmp_path)

    package = tmp_path / "numeric_v2" / "packages" / f"{story_id}.json"
    flushed = [path for kind, path in events if kind == "flush"]
    assert package in flushed
    assert package.parent in flushed
    settle_at = events.index(("settle", manifest_path))
    assert settle_at == len(events) - 1
    assert all(kind == "flush" for kind, _path in events[:settle_at])


def test_flush_path_to_disk_commits_a_file_through_a_writable_handle(tmp_path, monkeypatch):
    """Windows only flushes a handle opened for writing; a read-only open is a silent no-op (review 5026363208)."""

    target = tmp_path / "restored.json"
    target.write_text("{}", encoding="utf-8")
    flags, synced = [], []
    original_open = os.open
    original_fsync = os.fsync

    def record_open(path, flag, *args, **kwargs):
        flags.append(flag)
        return original_open(path, flag, *args, **kwargs)

    def record_fsync(descriptor):
        original_fsync(descriptor)
        synced.append(descriptor)

    monkeypatch.setattr(numeric_v2_maintenance.os, "open", record_open)
    monkeypatch.setattr(numeric_v2_maintenance.os, "fsync", record_fsync)
    numeric_v2_maintenance._flush_path_to_disk(target, directory=False)

    binary = getattr(os, "O_BINARY", 0)
    expected = (os.O_RDWR if os.name == "nt" else os.O_RDONLY) | binary
    assert flags == [expected]
    # fsync must actually commit: a handle the platform refuses to flush raises here.
    assert len(synced) == 1


def test_flush_path_to_disk_skips_the_directory_on_windows(tmp_path, monkeypatch):
    """A directory handle cannot be flushed on Windows, so the call must not even try (review 5026363208)."""

    flags = []
    original_open = os.open

    def record_open(path, flag, *args, **kwargs):
        flags.append(flag)
        return original_open(path, flag, *args, **kwargs)

    monkeypatch.setattr(numeric_v2_maintenance.os, "open", record_open)
    numeric_v2_maintenance._flush_path_to_disk(tmp_path, directory=True)

    assert (flags == []) is (os.name == "nt")


def test_flush_path_to_disk_propagates_a_failing_file_flush(tmp_path, monkeypatch):
    """A file that cannot be flushed must fail instead of letting the caller settle (review 5026379935)."""

    target = tmp_path / "restored.json"
    target.write_text("{}", encoding="utf-8")

    def refuse(descriptor):
        raise OSError(errno.EIO, "flush failed")

    monkeypatch.setattr(numeric_v2_maintenance.os, "fsync", refuse)

    with pytest.raises(OSError):
        numeric_v2_maintenance._flush_path_to_disk(target, directory=False)


@pytest.mark.asyncio
async def test_unflushable_restored_file_keeps_the_transaction(tmp_path, monkeypatch):
    """A rollback whose copy never reached the disk must keep the transaction and block the story."""

    monkeypatch.setattr(numeric_v2_maintenance, "_RECOVERY_BLOCKED_STORIES", {})
    story_id, _session_id, manifest_path, _manifest = await _prepared_interrupted_delete(tmp_path)
    original_flush = numeric_v2_maintenance._flush_path_to_disk

    def refuse_files(path, *, directory):
        if not directory:
            raise OSError(errno.EIO, "flush failed")
        return original_flush(path, directory=directory)

    monkeypatch.setattr(numeric_v2_maintenance, "_flush_path_to_disk", refuse_files)
    blocked = numeric_v2_maintenance.recover_numeric_v2_delete_transactions(tmp_path)

    assert blocked == {story_id}
    assert json.loads(manifest_path.read_text(encoding="utf-8"))["state"] == "prepared"
    assert manifest_path.parent.is_dir()
    assert numeric_v2_maintenance.numeric_v2_story_recovery_pending(tmp_path, story_id) is True


@pytest.mark.asyncio
async def test_retried_rollback_flushes_a_target_it_did_not_restore(tmp_path, monkeypatch):
    """A target an earlier attempt restored is still flushed, without overwriting it (review 5026379935)."""

    monkeypatch.setattr(numeric_v2_maintenance, "_RECOVERY_BLOCKED_STORIES", {})
    story_id, _session_id, manifest_path, _manifest = await _prepared_interrupted_delete(tmp_path)
    package = tmp_path / "numeric_v2" / "packages" / f"{story_id}.json"
    # A newer import landed between the attempts; it must neither be overwritten nor left unflushed.
    package.write_text('{"newer": true}', encoding="utf-8")
    events = []
    original_flush = numeric_v2_maintenance._flush_path_to_disk

    def record_flush(path, *, directory):
        events.append((Path(path), directory))
        return original_flush(path, directory=directory)

    monkeypatch.setattr(numeric_v2_maintenance, "_flush_path_to_disk", record_flush)
    blocked = numeric_v2_maintenance.recover_numeric_v2_delete_transactions(tmp_path)

    assert (package, False) in events
    assert (package.parent, True) in events
    assert package.read_text(encoding="utf-8") == '{"newer": true}'
    assert blocked == set()
    # The rollback succeeded, so the settled transaction directory is gone.
    assert not manifest_path.parent.exists()


@pytest.mark.asyncio
async def test_interrupted_restore_never_publishes_a_partial_target(tmp_path, monkeypatch):
    """A copy that dies halfway must not leave a truncated target a retry accepts (5026758635)."""

    monkeypatch.setattr(numeric_v2_maintenance, "_RECOVERY_BLOCKED_STORIES", {})
    story_id, _session_id, manifest_path, _manifest = await _prepared_interrupted_delete(tmp_path)
    package = tmp_path / "numeric_v2" / "packages" / f"{story_id}.json"
    real_copy = numeric_v2_maintenance.shutil.copyfileobj
    interrupted = {"count": 0}

    def break_the_package_copy(source, destination, *args, **kwargs):
        if Path(getattr(source, "name", "")).name == "package.json":
            interrupted["count"] += 1
            destination.write(b"{")
            raise OSError(errno.EIO, "copy interrupted")
        return real_copy(source, destination, *args, **kwargs)

    monkeypatch.setattr(numeric_v2_maintenance.shutil, "copyfileobj", break_the_package_copy)
    blocked = numeric_v2_maintenance.recover_numeric_v2_delete_transactions(tmp_path)

    assert interrupted["count"] == 1
    assert blocked == {story_id}
    # Nothing half written was published under the real name, so the package stays restorable.
    assert not package.exists()
    assert json.loads(manifest_path.read_text(encoding="utf-8"))["state"] == "prepared"


def test_restore_publishes_the_whole_file_without_leaving_a_staging_copy(tmp_path):
    """The staged copy takes the real name and then disappears from the directory."""

    backup = tmp_path / "sessions" / "abc.json"
    backup.parent.mkdir(parents=True)
    backup.write_text('{"session_id": "abc"}', encoding="utf-8")
    target = tmp_path / "restored" / "abc.json"
    target.parent.mkdir(parents=True)

    numeric_v2_maintenance._restore_missing_file(backup, target)

    assert target.read_text(encoding="utf-8") == '{"session_id": "abc"}'
    assert [path.name for path in target.parent.iterdir()] == ["abc.json"]


def test_restore_falls_back_when_hard_links_are_unavailable(tmp_path, monkeypatch):
    """A filesystem without hard links still gets the complete file under the real name."""

    backup = tmp_path / "sessions" / "abc.json"
    backup.parent.mkdir(parents=True)
    backup.write_text('{"session_id": "abc"}', encoding="utf-8")
    target = tmp_path / "restored" / "abc.json"
    target.parent.mkdir(parents=True)

    def refuse_link(source, destination):
        raise OSError(errno.EPERM, "hard links unsupported")

    monkeypatch.setattr(numeric_v2_maintenance.os, "link", refuse_link)
    numeric_v2_maintenance._restore_missing_file(backup, target)

    assert target.read_text(encoding="utf-8") == '{"session_id": "abc"}'
    assert [path.name for path in target.parent.iterdir()] == ["abc.json"]


def test_restore_keeps_a_file_that_appears_while_the_copy_is_staged(tmp_path, monkeypatch):
    """A newer file that lands mid-restore keeps the name; the staged copy is only dropped."""

    backup = tmp_path / "sessions" / "abc.json"
    backup.parent.mkdir(parents=True)
    backup.write_text('{"session_id": "abc"}', encoding="utf-8")
    target = tmp_path / "restored" / "abc.json"
    target.parent.mkdir(parents=True)
    original_flush = numeric_v2_maintenance._flush_path_to_disk

    def land_a_newer_file(path, *, directory):
        original_flush(path, directory=directory)
        if Path(path).name.endswith(".restore"):
            target.write_text('{"newer": true}', encoding="utf-8")

    monkeypatch.setattr(numeric_v2_maintenance, "_flush_path_to_disk", land_a_newer_file)
    numeric_v2_maintenance._restore_missing_file(backup, target)

    assert target.read_text(encoding="utf-8") == '{"newer": true}'
    assert [path.name for path in target.parent.iterdir()] == ["abc.json"]


def test_restore_drops_a_staging_copy_left_by_an_interrupted_attempt(tmp_path):
    """A publish that died before dropping its copy must not keep the deleted body on disk."""

    backup = tmp_path / "sessions" / "abc.json"
    backup.parent.mkdir(parents=True)
    backup.write_text('{"session_id": "abc"}', encoding="utf-8")
    target = tmp_path / "restored" / "abc.json"
    target.parent.mkdir(parents=True)
    target.write_text('{"session_id": "abc"}', encoding="utf-8")
    staged = target.parent / f".{target.name}.restore"
    staged.write_text('{"session_id": "abc"}', encoding="utf-8")

    numeric_v2_maintenance._restore_missing_file(backup, target)

    assert [path.name for path in target.parent.iterdir()] == ["abc.json"]
    assert target.read_text(encoding="utf-8") == '{"session_id": "abc"}'


def test_restore_creates_the_staging_copy_private(tmp_path, monkeypatch):
    """Losing the publish race must not leave a body every local user can read (5027484318)."""

    backup = tmp_path / "sessions" / "abc.json"
    backup.parent.mkdir(parents=True)
    backup.write_text('{"session_id": "abc"}', encoding="utf-8")
    target = tmp_path / "restored" / "abc.json"
    target.parent.mkdir(parents=True)
    real_open = numeric_v2_maintenance.os.open
    created = []

    def record_open(path, flags, mode=None, *args, **kwargs):
        if mode is None:
            return real_open(path, flags, *args, **kwargs)
        if str(path).endswith(".restore"):
            created.append(mode)
        return real_open(path, flags, mode, *args, **kwargs)

    monkeypatch.setattr(numeric_v2_maintenance.os, "open", record_open)
    numeric_v2_maintenance._restore_missing_file(backup, target)

    assert created == [0o600], "the staging copy must be created owner-only"
    assert target.read_text(encoding="utf-8") == '{"session_id": "abc"}'


def test_restore_keeps_a_read_only_backup_read_only(tmp_path):
    """The published copy keeps the backup's read-only protection, and staging still goes away."""

    backup = tmp_path / "sessions" / "abc.json"
    backup.parent.mkdir(parents=True)
    backup.write_text('{"session_id": "abc"}', encoding="utf-8")
    backup.chmod(0o444)
    target = tmp_path / "restored" / "abc.json"
    target.parent.mkdir(parents=True)

    numeric_v2_maintenance._restore_missing_file(backup, target)

    assert target.read_text(encoding="utf-8") == '{"session_id": "abc"}'
    assert target.stat().st_mode & 0o200 == 0, "a read-only backup must stay read-only"
    assert [path.name for path in target.parent.iterdir()] == ["abc.json"]


def test_restore_applies_the_backup_mode_before_the_copy_takes_its_name(tmp_path, monkeypatch):
    """A restore that dies right after the publish must not leave a writable file (5027522170)."""

    backup = tmp_path / "sessions" / "abc.json"
    backup.parent.mkdir(parents=True)
    backup.write_text('{"session_id": "abc"}', encoding="utf-8")
    backup.chmod(0o444)
    target = tmp_path / "restored" / "abc.json"
    target.parent.mkdir(parents=True)
    real_publish = numeric_v2_maintenance._publish_restored_file
    seen = []

    def record_publish(staged, destination):
        seen.append(Path(staged).stat().st_mode & 0o777)
        return real_publish(staged, destination)

    monkeypatch.setattr(numeric_v2_maintenance, "_publish_restored_file", record_publish)
    numeric_v2_maintenance._restore_missing_file(backup, target)

    assert seen == [0o444], "the copy must carry the backup's mode before it is published"
    assert target.read_text(encoding="utf-8") == '{"session_id": "abc"}'
    assert target.stat().st_mode & 0o200 == 0


def test_restore_repairs_the_mode_a_flush_left_widened(tmp_path):
    """A crash inside the flush's widening window must not settle the copy writable (5027578972)."""

    backup = tmp_path / "sessions" / "abc.json"
    backup.parent.mkdir(parents=True)
    backup.write_text('{"session_id": "abc"}', encoding="utf-8")
    backup.chmod(0o444)
    target = tmp_path / "restored" / "abc.json"
    target.parent.mkdir(parents=True)
    # What the retry sees after a crash between widening the mode and putting it back.
    target.write_text('{"session_id": "abc"}', encoding="utf-8")
    target.chmod(0o644)

    numeric_v2_maintenance._restore_missing_file(backup, target)

    assert target.read_text(encoding="utf-8") == '{"session_id": "abc"}'
    assert target.stat().st_mode & 0o200 == 0, "the copy must get the backup's read-only mode back"


def test_restore_fails_when_the_copy_cannot_be_read_for_comparison(tmp_path, monkeypatch):
    """A compare that cannot run must keep the transaction open, not settle a writable file."""

    backup = tmp_path / "sessions" / "abc.json"
    backup.parent.mkdir(parents=True)
    backup.write_text('{"session_id": "abc"}', encoding="utf-8")
    backup.chmod(0o444)
    target = tmp_path / "restored" / "abc.json"
    target.parent.mkdir(parents=True)
    target.write_text('{"session_id": "abc"}', encoding="utf-8")
    target.chmod(0o644)

    def refuse_open(*args, **kwargs):
        raise OSError(errno.EIO, "copy unreadable")

    monkeypatch.setattr(numeric_v2_maintenance, "open", refuse_open, raising=False)
    with pytest.raises(OSError):
        numeric_v2_maintenance._restore_missing_file(backup, target)

    assert target.read_text(encoding="utf-8") == '{"session_id": "abc"}'


def test_restore_leaves_a_newer_file_with_its_own_mode(tmp_path):
    """Only this transaction's own bytes are repaired; a newer file keeps its own mode."""

    backup = tmp_path / "sessions" / "abc.json"
    backup.parent.mkdir(parents=True)
    backup.write_text('{"session_id": "abc"}', encoding="utf-8")
    backup.chmod(0o444)
    target = tmp_path / "restored" / "abc.json"
    target.parent.mkdir(parents=True)
    target.write_text('{"newer": true}', encoding="utf-8")
    target.chmod(0o600)

    numeric_v2_maintenance._restore_missing_file(backup, target)

    assert target.read_text(encoding="utf-8") == '{"newer": true}'
    # Windows only models the write bit, so compare that: the backup's read-only mode must not land.
    assert target.stat().st_mode & 0o200, "a newer file must keep its own mode"


@pytest.mark.skipif(os.name == "nt", reason="Windows only models the read-only bit")
def test_restore_leaves_a_rebuilt_copy_its_own_narrower_mode(tmp_path):
    """Same bytes, a mode of the operator's own: not this transaction's restoration (5027901439)."""

    backup = tmp_path / "sessions" / "abc.json"
    backup.parent.mkdir(parents=True)
    backup.write_text('{}', encoding="utf-8")
    backup.chmod(0o444)
    target = tmp_path / "restored" / "abc.json"
    target.parent.mkdir(parents=True)
    target.write_text('{}', encoding="utf-8")
    target.chmod(0o600)

    numeric_v2_maintenance._restore_missing_file(backup, target)

    assert target.stat().st_mode & 0o777 == 0o600, "a rebuilt copy keeps the mode it was given"


def _mode_holder(mode):
    return SimpleNamespace(stat=lambda: SimpleNamespace(st_mode=mode))


def test_mode_guard_repairs_only_a_mode_a_flush_widened():
    """Only added write bits mark this transaction's copy; a rebuilt file keeps its mode."""

    guard = numeric_v2_maintenance._adds_only_write_bits
    assert guard(_mode_holder(0o644), _mode_holder(0o444)), "the flush's own widening"
    assert guard(_mode_holder(0o666), _mode_holder(0o444)), "Windows widens to full write bits"
    assert not guard(_mode_holder(0o600), _mode_holder(0o444)), "a rebuilt copy's own mode"
    assert not guard(_mode_holder(0o444), _mode_holder(0o444)), "nothing to repair"
    assert not guard(_mode_holder(0o544), _mode_holder(0o444)), "an exec bit nobody added"


def test_restore_flushes_the_repaired_mode_before_it_settles(tmp_path, monkeypatch):
    """The mode put back must be on disk before the rollback drops the backup (5027901448)."""

    # The read-only flush that carries the mode exists off Windows; take that branch here.
    monkeypatch.setattr(numeric_v2_maintenance, "_READ_ONLY_FLUSH_CARRIES_MODE", True)

    backup = tmp_path / "sessions" / "abc.json"
    backup.parent.mkdir(parents=True)
    backup.write_text('{"session_id": "abc"}', encoding="utf-8")
    backup.chmod(0o444)
    target = tmp_path / "restored" / "abc.json"
    target.parent.mkdir(parents=True)
    target.write_text('{"session_id": "abc"}', encoding="utf-8")
    target.chmod(0o644)

    events: list[tuple[str, object]] = []
    real_copystat = shutil.copystat
    real_flush = numeric_v2_maintenance._flush_path_to_disk

    def tracking_copystat(source, destination, *args, **kwargs):
        events.append(("copystat", destination))
        return real_copystat(source, destination, *args, **kwargs)

    def tracking_flush(path, *, directory):
        events.append(("flush-file" if not directory else "flush-dir", path))
        return real_flush(path, directory=directory)

    monkeypatch.setattr(numeric_v2_maintenance.shutil, "copystat", tracking_copystat)
    monkeypatch.setattr(numeric_v2_maintenance, "_flush_path_to_disk", tracking_flush)

    numeric_v2_maintenance._restore_missing_file(backup, target)

    repaired_at = events.index(("copystat", target))
    after = events[repaired_at + 1:]
    assert after and after[0] == ("flush-file", target), after
    assert target.stat().st_mode & 0o222 == 0


def test_restore_drops_a_read_only_copy_left_before_the_publish(tmp_path):
    """A read-only staging copy a lost publish left behind goes without widening the target."""

    backup = tmp_path / "sessions" / "abc.json"
    backup.parent.mkdir(parents=True)
    backup.write_text('{"session_id": "abc"}', encoding="utf-8")
    backup.chmod(0o444)
    target = tmp_path / "restored" / "abc.json"
    target.parent.mkdir(parents=True)
    target.write_text('{"session_id": "abc"}', encoding="utf-8")
    target.chmod(0o444)
    staged = target.parent / f".{target.name}.restore"
    staged.write_text('{"session_id": "abc"}', encoding="utf-8")
    staged.chmod(0o444)

    numeric_v2_maintenance._restore_missing_file(backup, target)

    assert [path.name for path in target.parent.iterdir()] == ["abc.json"]
    assert target.read_text(encoding="utf-8") == '{"session_id": "abc"}'
    assert target.stat().st_mode & 0o200 == 0


@pytest.mark.asyncio
async def test_online_delete_rollback_leaves_a_busy_file_unopened(tmp_path, monkeypatch):
    """The file that refuses the unlink refuses the open too; a first rollback must settle (5028571226)."""

    monkeypatch.setattr(numeric_v2_maintenance, "_RECOVERY_BLOCKED_STORIES", {})
    story = _branch_story()
    story_id = story["meta"]["story_id"]
    registry = NumericV2PackageRegistry(tmp_path / "numeric_v2" / "packages")
    registry.import_package(story)
    runtime = NumericV2Runtime(NumericV2Engine.from_mapping(story), tmp_path)
    stored = await runtime.start_session(
        session_id="runtime_busy_delete",
        catgirl_binding=_binding(),
        opening_performance=_opening(),
    )
    session_path = runtime.store._path(stored.session.session_id)
    body = session_path.read_text(encoding="utf-8")

    original_unlink = Path.unlink

    def refuse_the_unlink(self, *args, **kwargs):
        if Path(self) == session_path:
            raise PermissionError("held open by a sync client")
        return original_unlink(self, *args, **kwargs)

    original_open = os.open

    def refuse_the_open(path, *args, **kwargs):
        if Path(path) == session_path:
            raise PermissionError("held open by a sync client")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", refuse_the_unlink)
    monkeypatch.setattr(os, "open", refuse_the_open)

    # The original error still reaches the caller, but the rollback must have settled: the file was
    # never unlinked, so its bytes are untouched and nothing has to be settled on disk.
    with pytest.raises(PermissionError):
        numeric_v2_maintenance._delete_story_files(tmp_path, registry, story_id)

    assert session_path.read_text(encoding="utf-8") == body
    assert (tmp_path / "numeric_v2" / "packages" / f"{story_id}.json").is_file()
    assert not list((tmp_path / "numeric_v2" / "delete_transactions").iterdir())
    assert numeric_v2_maintenance.numeric_v2_story_recovery_pending(tmp_path, story_id) is False


@pytest.mark.asyncio
async def test_unsettled_recovery_never_reports_the_story_as_recovered(tmp_path, monkeypatch):
    """A failed settling write keeps the prepared manifest, so the story must stay blocked (review 6471717091)."""

    monkeypatch.setattr(numeric_v2_maintenance, "_RECOVERY_BLOCKED_STORIES", {})
    story_id, _session_id, manifest_path, _manifest = await _prepared_interrupted_delete(tmp_path)
    original_write = numeric_v2_maintenance._atomic_write_manifest
    original_rmtree = numeric_v2_maintenance.shutil.rmtree

    def refuse_the_settle(path, payload):
        if Path(path) == manifest_path:
            raise OSError(errno.EIO, "settle failed")
        return original_write(path, payload)

    def leave_the_directory_behind(path, *args, **kwargs):
        if Path(path) == manifest_path.parent:
            return
        return original_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(numeric_v2_maintenance, "_atomic_write_manifest", refuse_the_settle)
    monkeypatch.setattr(numeric_v2_maintenance.shutil, "rmtree", leave_the_directory_behind)
    recovered = set()
    blocked = numeric_v2_maintenance.recover_numeric_v2_delete_transactions(tmp_path, recovered)

    # The rollback itself succeeded, so the story is not in the failed-rollback set ...
    assert blocked == set()
    # ... but nothing settled on disk, so it must not be reported as recovered either.
    assert recovered == set()
    assert json.loads(manifest_path.read_text(encoding="utf-8"))["state"] == "prepared"
    assert numeric_v2_maintenance.numeric_v2_story_recovery_pending(tmp_path, story_id) is True


@pytest.mark.asyncio
async def test_failed_mode_restore_does_not_leak_the_flush_handle(tmp_path, monkeypatch):
    """A read-only bit restore that fails after a successful open must still close the handle."""

    target = tmp_path / "story.json"
    target.write_text("{}", encoding="utf-8")
    real_os = numeric_v2_maintenance.os
    opened = []
    closed = []
    attempts = {"count": 0}
    chmod_calls = {"count": 0}

    class _Proxy:
        name = real_os.name
        O_BINARY = getattr(real_os, "O_BINARY", 0)
        O_RDWR = real_os.O_RDWR
        O_RDONLY = real_os.O_RDONLY
        O_DIRECTORY = getattr(real_os, "O_DIRECTORY", 0)

        def open(self, path, flags, *args, **kwargs):
            attempts["count"] += 1
            if attempts["count"] == 1:
                # Stand in for the read-only copy that cannot be opened for writing.
                raise PermissionError(errno.EACCES, "read-only")
            descriptor = real_os.open(path, flags, *args, **kwargs)
            opened.append(descriptor)
            return descriptor

        def close(self, descriptor):
            closed.append(descriptor)
            real_os.close(descriptor)

        def chmod(self, path, mode):
            chmod_calls["count"] += 1
            if chmod_calls["count"] >= 2:
                raise OSError(errno.EIO, "mode restore failed")
            return real_os.chmod(path, mode)

        def lstat(self, path):
            return real_os.lstat(path)

        def fsync(self, descriptor):
            return real_os.fsync(descriptor)

    monkeypatch.setattr(numeric_v2_maintenance, "os", _Proxy())

    with pytest.raises(OSError):
        numeric_v2_maintenance._flush_path_to_disk(target, directory=False)

    assert opened, "the retry after the read-only error should have opened the file"
    assert closed == opened, "a failed mode restore must not leak the open handle"


@pytest.mark.asyncio
async def test_settled_recovery_is_kept_when_the_read_back_fails(tmp_path, monkeypatch):
    """A successful settling write lifts the block even if confirming the read then fails (5026624275)."""

    monkeypatch.setattr(numeric_v2_maintenance, "_RECOVERY_BLOCKED_STORIES", {})
    story_id, _session_id, manifest_path, _manifest = await _prepared_interrupted_delete(tmp_path)
    original_rmtree = numeric_v2_maintenance.shutil.rmtree

    def leave_the_directory_behind(path, *args, **kwargs):
        if Path(path) == manifest_path.parent:
            return
        return original_rmtree(path, *args, **kwargs)

    def unreadable(path):
        raise OSError(errno.EIO, "read back failed")

    monkeypatch.setattr(numeric_v2_maintenance.shutil, "rmtree", leave_the_directory_behind)
    monkeypatch.setattr(numeric_v2_maintenance, "_delete_transaction_settled", unreadable)
    recovered = set()
    blocked = numeric_v2_maintenance.recover_numeric_v2_delete_transactions(tmp_path, recovered)

    assert blocked == set()
    assert recovered == {story_id}
    assert json.loads(manifest_path.read_text(encoding="utf-8"))["state"] == "rolled_back"
    assert numeric_v2_maintenance.numeric_v2_story_recovery_pending(tmp_path, story_id) is False


@pytest.mark.asyncio
async def test_rolled_back_transaction_stops_blocking_its_story(tmp_path, monkeypatch):
    """A transaction settled by an earlier pass must lift the block it left behind (review 5026624275)."""

    monkeypatch.setattr(numeric_v2_maintenance, "_RECOVERY_BLOCKED_STORIES", {})
    story_id, _session_id, manifest_path, manifest = await _prepared_interrupted_delete(tmp_path)
    settled = {**manifest, "state": "rolled_back"}
    manifest_path.write_text(json.dumps(settled), encoding="utf-8")
    recovered = set()
    blocked = numeric_v2_maintenance.recover_numeric_v2_delete_transactions(tmp_path, recovered)

    assert blocked == set()
    assert recovered == {story_id}
