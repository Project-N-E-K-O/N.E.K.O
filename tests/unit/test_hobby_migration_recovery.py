"""An older workbench-free build must leave both sets of originals recoverable."""

import os
import sqlite3
import stat
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.unit.test_storage_migration import _link_directory, _make_config_manager
from utils import storage_migration as migration
from utils.storage_policy import load_storage_policy, save_storage_policy

_ENTRY = "companion/hobbies"
_BOOK = Path(_ENTRY) / "same-role.sqlite3"


class _PowerLoss(BaseException):
    """Stop at a publish boundary without running the normal exception rollback."""


def _original(root, title):
    path = root / _BOOK
    path.parent.mkdir(parents=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE works (title TEXT)")
        db.execute("INSERT INTO works VALUES (?)", (title,))
    return path.read_bytes()


def _edit_journal(path):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE works SET title = 'journal C'")
    return path.read_bytes()


def _schedule(manager, source, target):
    return migration.create_pending_storage_migration(
        manager, source_root=source, target_root=target,
        selection_source="custom", confirmed_existing_target_content=True,
    )


def _interrupt_publish(manager, source, target, monkeypatch, boundary):
    save_storage_policy(manager, selected_root=source, selection_source="custom")

    # Only the publishing list changes between these builds. Both sides use the
    # real migration engine and its on-disk checkpoint, including the backup.
    older = tuple(name for name in migration.MIGRATED_RUNTIME_ENTRY_NAMES if name != _ENTRY)
    writer = (*older, _ENTRY)
    publish = migration._publish_without_overwrite

    def stop_before_publish(staged, destination, **kwargs):
        if Path(destination) == target / _ENTRY:
            raise _PowerLoss
        return publish(staged, destination, **kwargs)

    def stop_before_switch(*args, **kwargs):
        assert Path(kwargs["selected_root"]) == target
        raise _PowerLoss

    with monkeypatch.context() as writing:
        writing.setattr(migration, "MIGRATED_RUNTIME_ENTRY_NAMES", writer)
        scheduled = _schedule(manager, source, target)
        if boundary == "backed_up":
            writing.setattr(migration, "_publish_without_overwrite", stop_before_publish)
        else:
            writing.setattr(migration, "save_storage_policy", stop_before_switch)
        with pytest.raises(_PowerLoss):
            migration.run_pending_storage_migration(manager)

    monkeypatch.setattr(migration, "MIGRATED_RUNTIME_ENTRY_NAMES", older)
    return scheduled, writer


@pytest.mark.unit
@pytest.mark.parametrize(
    ("boundary", "unavailable"),
    [
        ("backed_up", None),
        ("published", None),
        ("published", "source"),
        ("published", "target"),
        ("backed_up", "backup"),
        ("backed_up", "stage"),
        ("published", "trash"),
        ("published", "scores"),
        ("published", "target-native"),
        ("backed_up", "backup-native"),
        ("backed_up", "stage-native"),
    ],
)
def test_older_reader_restores_both_roots_before_a_new_migration(tmp_path, monkeypatch, boundary, unavailable):
    manager = _make_config_manager(tmp_path)
    source = manager.app_docs_dir
    target = tmp_path / "target" / "N.E.K.O"
    a = _original(source, "journal A")
    b = _original(target, "cover B")
    assert a != b
    sibling = target / "companion" / "unrelated.txt"
    sibling.write_text("stay", encoding="utf-8")
    # The older reader knows this nested entry too. Neither selection may
    # change before the parents of both entries have passed the same checks.
    score = Path("state/game_scores/result.txt")
    for root, label in ((source, "A"), (target, "B")):
        (root / score).parent.mkdir(parents=True, exist_ok=True)
        (root / score).write_text(label, encoding="utf-8")
    scheduled, writer = _interrupt_publish(manager, source, target, monkeypatch, boundary)

    checkpoint = migration.load_storage_migration(manager)
    transaction = Path(migration.migration_transaction_root(checkpoint))
    assert (transaction / "backup" / _BOOK).read_bytes() == b
    assert Path(load_storage_policy(manager)["selected_root"]) == source
    if boundary == "backed_up":
        assert checkpoint["publishing_entry"] == _ENTRY
        assert not (target / _BOOK).exists()
    else:
        assert checkpoint["status"] == "committing"
        assert _ENTRY in checkpoint["published_entries"]
        assert (target / _BOOK).read_bytes() == a

    if unavailable:
        location, _, native = unavailable.partition("-")
        parent = {
            "source": source / "companion",
            "target": target / "companion",
            "backup": transaction / "backup" / "companion",
            "stage": transaction / "stage" / "companion",
            "trash": transaction / "trash" / "companion",
            "scores": target / "state",
        }[location]
        parent.mkdir(parents=True, exist_ok=True)
        classify = migration.classify_entry_no_follow

        def unavailable_parent(path):
            return "file" if Path(path) == parent else classify(path)

        if native:
            # The alias and the independent original stay inside this fixture.
            # Keep the real filesystem classifier and compare every stored byte.
            original = tmp_path / "held-original"
            assert parent.resolve().is_relative_to(tmp_path.resolve())
            parent.rename(original)
            _link_directory(parent, original)
            assert parent.samefile(original)

            def contents(root):
                return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}

            before = contents(original), contents(transaction)
            refusal = migration.run_pending_storage_migration(manager)
            assert parent.samefile(original)
            assert (contents(original), contents(transaction)) == before
            if os.name == "nt":
                parent.rmdir()
            else:
                parent.unlink()
            original.rename(parent)
        else:
            with monkeypatch.context() as blocked:
                blocked.setattr(migration, "classify_entry_no_follow", unavailable_parent)
                refusal = migration.run_pending_storage_migration(manager)
        assert refusal["error_code"] == "migration_rollback_required"
        assert migration.is_storage_migration_pending(refusal["payload"])
        assert Path(load_storage_policy(manager)["selected_root"]) == source
        assert (source / _BOOK).read_bytes() == a
        assert (transaction / "backup" / _BOOK).read_bytes() == b
        if boundary == "backed_up":
            assert (transaction / "stage" / _BOOK).read_bytes() == a
            assert not (target / _BOOK).exists()
        else:
            assert (target / _BOOK).read_bytes() == a
        assert (target / score).read_text(encoding="utf-8") == "A"
        assert (transaction / "backup" / score).read_text(encoding="utf-8") == "B"

    # Once the parent is available, retry the original transaction.
    for first in (True, False):
        result = migration.run_pending_storage_migration(manager)
        assert (source / _BOOK).read_bytes() == a
        assert (target / _BOOK).read_bytes() == b
        assert sibling.read_text(encoding="utf-8") == "stay"
        assert (target / score).read_text(encoding="utf-8") == "B"
        assert result["attempted"] is first and not result["completed"]
        assert result["payload"]["status"] == "failed"
        assert result["payload"]["error_code"] == "migration_requires_newer_version"
        assert not migration.is_storage_migration_pending(result["payload"])
        assert Path(load_storage_policy(manager)["selected_root"]) == source

    kept = _kept_book(manager, target)
    assert kept.read_bytes() == a
    # A new, explicit overwrite decision may now replace B with A.
    monkeypatch.setattr(migration, "MIGRATED_RUNTIME_ENTRY_NAMES", writer)
    assert _schedule(manager, source, target)["txid"] != scheduled["txid"]
    result = migration.run_pending_storage_migration(manager)
    assert result["completed"] and _ENTRY in result["payload"]["copied_entries"]
    assert Path(load_storage_policy(manager)["selected_root"]) == target
    assert (source / _BOOK).read_bytes() == (target / _BOOK).read_bytes() == a
    assert kept.read_bytes() == a
    assert sibling.read_text(encoding="utf-8") == "stay"


@pytest.mark.unit
@pytest.mark.parametrize("boundary", ["after_preflight", "after_withdrawal"])
@pytest.mark.parametrize("during_scan", [False, True], ids=["before_hash", "during_hash"])
def test_recovery_retains_the_published_original_if_the_source_changes_mid_rollback(
    tmp_path, monkeypatch, boundary, during_scan,
):
    manager = _make_config_manager(tmp_path)
    source = manager.app_docs_dir
    target = tmp_path / "target" / "N.E.K.O"
    a = _original(source, "journal A")
    b = _original(target, "cover B")
    second = source / _ENTRY / "z.sqlite3"
    if during_scan:
        second.write_bytes(b"second work")
    _interrupt_publish(manager, source, target, monkeypatch, "published")
    checkpoint = migration.load_storage_migration(manager)
    transaction = Path(migration.migration_transaction_root(checkpoint))
    backup = transaction / "backup" / _BOOK
    withdrawn = transaction / "trash" / _BOOK
    assert (target / _BOOK).read_bytes() == a and backup.read_bytes() == b
    held = tmp_path / "sync-held.sqlite3"

    check = migration._transaction_entries_diverged_from_source
    move = migration._move_entry_keeping_mode
    hash_file = migration._hash_regular_file

    def change_during_hash(path):
        # The first file has already passed its own before/after check.
        if path == second and not held.exists():
            (source / _BOOK).rename(held)
        return hash_file(path)

    def change_source():
        if during_scan:
            sync.setattr(migration, "_hash_regular_file", change_during_hash)
        else:
            (source / _BOOK).rename(held)

    def change_after_check(**kwargs):
        missing = check(**kwargs)
        if not missing and not held.exists():
            change_source()
        return missing

    def change_after_move(previous, destination, **kwargs):
        move(previous, destination, **kwargs)
        if Path(destination) == withdrawn.parent:
            change_source()

    with monkeypatch.context() as sync:
        if boundary == "after_preflight":
            sync.setattr(migration, "_transaction_entries_diverged_from_source", change_after_check)
        else:
            sync.setattr(migration, "_move_entry_keeping_mode", change_after_move)
        refusal = migration.run_pending_storage_migration(manager)

    assert held.read_bytes() == a and not (source / _BOOK).exists()
    if boundary == "after_preflight":
        assert (target / _BOOK).read_bytes() == a and backup.read_bytes() == b
    else:
        assert withdrawn.read_bytes() == a
        original = backup if backup.exists() else target / _BOOK
        assert original.read_bytes() == b
    assert refusal["error_code"] == "migration_rollback_required"
    assert migration.is_storage_migration_pending(refusal["payload"])
    assert Path(load_storage_policy(manager)["selected_root"]) == source

    # Returning the exact file lets this same recovery finish without double-restoring B.
    held.rename(source / _BOOK)
    retry = migration.run_pending_storage_migration(manager)
    assert retry["error_code"] == "migration_requires_newer_version"
    assert (source / _BOOK).read_bytes() == a
    assert (target / _BOOK).read_bytes() == b
    assert not transaction.exists()
    assert _kept_book(manager, target).read_bytes() == a


@pytest.mark.unit
@pytest.mark.parametrize("update", ["before_withdrawal", "after_withdrawal", "while_stopped", "unchanged"])
def test_hobby_rollback_keeps_a_target_only_edit_across_restarts(tmp_path, monkeypatch, update):
    manager = _make_config_manager(tmp_path)
    source = manager.app_docs_dir
    target = tmp_path / "target" / "N.E.K.O"
    a = _original(source, "journal A")
    b = _original(target, "cover B")
    _interrupt_publish(manager, source, target, monkeypatch, "published")
    checkpoint = migration.load_storage_migration(manager)
    transaction = Path(migration.migration_transaction_root(checkpoint))
    published = target / _BOOK
    backup = transaction / "backup" / _BOOK
    withdrawn = transaction / "trash" / _BOOK
    assert published.read_bytes() == a and backup.read_bytes() == b

    c = None
    check = migration._source_matches_checkpoint
    move = migration._move_entry_keeping_mode

    def edit_during_recheck(payload, source_root, name, **kwargs):
        nonlocal c
        if name == _ENTRY and kwargs.get("require_manifest") and c is None:
            c = _edit_journal(published)
        return check(payload, source_root, name, **kwargs)

    def after_move(previous, destination, **kwargs):
        nonlocal c
        move(previous, destination, **kwargs)
        if Path(destination) == withdrawn.parent and update == "after_withdrawal":
            c = _edit_journal(withdrawn)
        if Path(previous) == backup.parent and update in ("while_stopped", "unchanged"):
            # B was restored but the withdrawn copy has not been set aside yet.
            assert published.read_bytes() == b and withdrawn.read_bytes() == a
            raise _PowerLoss

    with monkeypatch.context() as sync:
        if update == "before_withdrawal":
            sync.setattr(migration, "_source_matches_checkpoint", edit_during_recheck)
        else:
            sync.setattr(migration, "_move_entry_keeping_mode", after_move)
        if update in ("while_stopped", "unchanged"):
            with pytest.raises(_PowerLoss):
                migration.run_pending_storage_migration(manager)
            if update == "while_stopped":
                c = _edit_journal(withdrawn)
        else:
            migration.run_pending_storage_migration(manager)

    if update != "unchanged":
        assert c not in (None, a, b)
    for _ in range(2):
        result = migration.run_pending_storage_migration(manager)
        assert (source / _BOOK).read_bytes() == a
        assert Path(load_storage_policy(manager)["selected_root"]) == source
        if update == "before_withdrawal":
            assert published.read_bytes() == c and backup.read_bytes() == b
            assert result["error_code"] == "migration_publish_conflict"
            assert migration.is_storage_migration_pending(result["payload"])
        else:
            assert published.read_bytes() == b
            assert _kept_book(manager, target).read_bytes() == (a if c is None else c)
            assert result["payload"]["error_code"] == "migration_requires_newer_version"
            assert not migration.is_storage_migration_pending(result["payload"])
            assert not transaction.exists()
        assert not result["completed"] and result["payload"]["txid"] == checkpoint["txid"]


def _kept_book(manager, target):
    saved, = migration.load_storage_migration(manager)["retained_hobby_paths"]
    folder = Path(saved)
    assert folder.is_absolute() and folder.parent == target / "companion"
    assert folder.name.startswith("hobbies.neko-kept-")
    assert folder.stat().st_dev == target.stat().st_dev
    return folder / _BOOK.name


@pytest.mark.unit
@pytest.mark.parametrize("window", ["final_edit", "cleanup_interrupted", "after_keep", "move_failed"])
def test_rollback_keeps_the_whole_copy_outside_transaction_cleanup(tmp_path, monkeypatch, window):
    manager = _make_config_manager(tmp_path)
    source = manager.app_docs_dir
    target = tmp_path / "target" / "N.E.K.O"
    a = _original(source, "journal A")
    b = _original(target, "cover B")
    extra = "other-role.sqlite3"
    (source / _ENTRY / extra).write_bytes(b"other role")
    _interrupt_publish(manager, source, target, monkeypatch, "published")
    checkpoint = migration.load_storage_migration(manager)
    transaction = Path(migration.migration_transaction_root(checkpoint))
    withdrawn = transaction / "trash" / _ENTRY
    cleanup = migration._remove_transaction
    publish = migration._publish_without_overwrite
    changed = None

    def cleanup_boundary(path):
        nonlocal changed
        assert path == transaction
        # A late file update must survive even at the last point before cleanup.
        current = withdrawn / _BOOK.name if withdrawn.exists() else _kept_book(manager, target)
        if window == "final_edit":
            changed = _edit_journal(current)
            return cleanup(path)
        # B has already been restored. Remove its now-empty backup parent
        # from the actual transaction before interrupting recursive cleanup.
        fragment = path / "backup" / "companion"
        assert fragment.is_dir() and not any(fragment.iterdir())
        fragment.rename(tmp_path / "cleaned-backup-parent")
        assert not fragment.exists()
        raise _PowerLoss

    def keep(staged, destination, **kwargs):
        nonlocal changed
        if Path(staged) == withdrawn:
            changed = _edit_journal(withdrawn / _BOOK.name)
            if window == "move_failed":
                raise OSError("cannot retain copy")
        publish(staged, destination, **kwargs)
        if Path(staged) == withdrawn:
            raise _PowerLoss

    with monkeypatch.context() as intercept:
        if window in ("after_keep", "move_failed"):
            intercept.setattr(migration, "_publish_without_overwrite", keep)
        else:
            intercept.setattr(migration, "_remove_transaction", cleanup_boundary)
        if window in ("cleanup_interrupted", "after_keep"):
            with pytest.raises(_PowerLoss):
                migration.run_pending_storage_migration(manager)
        else:
            result = migration.run_pending_storage_migration(manager)
            if window == "move_failed":
                assert result["error_code"] == "migration_hobby_keep_failed"
                assert migration.is_storage_migration_pending(result["payload"])
                assert (withdrawn / _BOOK.name).read_bytes() == changed
                assert (withdrawn / extra).read_bytes() == b"other role"

    if window == "after_keep":
        # The ordinary slots are empty, but the backup is not yet safe to rotate.
        assert (transaction / "hobby-handoff.pending").exists()
    if window != "cleanup_interrupted":
        assert changed not in (None, a, b)
    expected = changed if changed is not None else a
    for _ in range(2):
        result = migration.run_pending_storage_migration(manager)
        assert (source / _BOOK).read_bytes() == a and (target / _BOOK).read_bytes() == b
        assert [p.read_bytes() for p in target.rglob(_BOOK.name)].count(expected) == 1
        assert result["payload"]["error_code"] == "migration_requires_newer_version"
        assert not migration.is_storage_migration_pending(result["payload"])
        kept = _kept_book(manager, target)
        assert result["payload"]["retained_hobby_paths"] == [str(kept.parent)]
        assert kept.read_bytes() == expected
        assert (kept.parent / extra).read_bytes() == b"other role"
        assert list((target / "companion").glob("hobbies.neko-kept-*")) == [kept.parent]
        assert not transaction.exists()


@pytest.mark.unit
@pytest.mark.parametrize("substitute", [False, True])
def test_hobby_handoff_resumes_a_reverted_rename_only_for_the_original(tmp_path, monkeypatch, substitute):
    manager = _make_config_manager(tmp_path)
    source, target = manager.app_docs_dir, tmp_path / "target" / "N.E.K.O"
    a = _original(source, "journal A")
    b = _original(target, "cover B")
    _interrupt_publish(manager, source, target, monkeypatch, "published")
    tx = Path(migration.migration_transaction_root(migration.load_storage_migration(manager)))
    slot = tx / "trash" / _ENTRY
    marker = tx / "hobby-handoff.pending"
    sync = migration._fsync_directory

    def before_sync(path):
        if path == target / "companion":
            assert migration.load_storage_migration(manager)["retaining_hobby"]["verified"]
            raise _PowerLoss
        sync(path)

    with monkeypatch.context() as stop:
        stop.setattr(migration, "_fsync_directory", before_sync)
        with pytest.raises(_PowerLoss):
            migration.run_pending_storage_migration(manager)

    # Recreate the layout left by a volume that rolled back a rename.
    kept, = (target / "companion").glob("hobbies.neko-kept-*")
    kept.rename(slot)
    if substitute:
        held = tmp_path / "original"
        slot.rename(held)
        slot.mkdir()
        (slot / _BOOK.name).write_bytes(a)
        paused = migration.run_pending_storage_migration(manager)
        assert paused["error_code"] == "migration_hobby_keep_failed" and marker.is_dir()
        assert (slot / _BOOK.name).read_bytes() == (held / _BOOK.name).read_bytes() == a
        slot.rename(tmp_path / "unrelated")
        held.rename(slot)
    for _ in range(2):
        result = migration.run_pending_storage_migration(manager)
        assert result["payload"]["error_code"] == "migration_requires_newer_version"
        assert _kept_book(manager, target).read_bytes() == a
        assert (source / _BOOK).read_bytes() == a and (target / _BOOK).read_bytes() == b
        assert not tx.exists()


@pytest.mark.unit
def test_hobby_handoff_second_slot_does_not_need_an_archived_first_copy(tmp_path, monkeypatch):
    manager = _make_config_manager(tmp_path)
    source, target = manager.app_docs_dir, tmp_path / "target" / "N.E.K.O"
    a = _original(source, "journal A")
    b = _original(target, "cover B")
    _interrupt_publish(manager, source, target, monkeypatch, "published")
    tx = Path(migration.migration_transaction_root(migration.load_storage_migration(manager)))
    stage = tx / "stage"
    c = _original(stage, "another copy")
    sync = migration._fsync_directory

    def before_second_move(path):
        if path == tx and migration.load_storage_migration(manager).get("retained_hobby_paths"):
            raise _PowerLoss
        sync(path)

    with monkeypatch.context() as stop:
        stop.setattr(migration, "_fsync_directory", before_second_move)
        with pytest.raises(_PowerLoss):
            migration.run_pending_storage_migration(manager)
    assert (stage / _BOOK).read_bytes() == c
    archive = tmp_path / "archived"
    _kept_book(manager, target).parent.rename(archive)
    result = migration.run_pending_storage_migration(manager)
    assert result["payload"]["error_code"] == "migration_requires_newer_version"
    second, = (target / "companion").glob("hobbies.neko-kept-*")
    assert (second / _BOOK.name).read_bytes() == c and (archive / _BOOK.name).read_bytes() == a
    assert (source / _BOOK).read_bytes() == a and (target / _BOOK).read_bytes() == b
    assert not tx.exists()


@pytest.mark.unit
@pytest.mark.parametrize("boundary", ["directory", "receipt"])
@pytest.mark.parametrize("new_number", ["changed", "zero"])
def test_hobby_handoff_resumes_a_verified_rename_on_sync_error(tmp_path, monkeypatch, boundary, new_number):
    from utils import file_utils

    manager = _make_config_manager(tmp_path)
    source, target = manager.app_docs_dir, tmp_path / "target" / "N.E.K.O"
    a = _original(source, "journal A")
    b = _original(target, "cover B")
    _interrupt_publish(manager, source, target, monkeypatch, "published")
    tx = Path(migration.migration_transaction_root(migration.load_storage_migration(manager)))
    marker = tx / "hobby-handoff.pending"
    parent = target / "companion"
    anchor = migration.get_storage_migration_path(manager).parent
    lstat = Path.lstat
    sync = file_utils._fsync_directory
    faults = []

    def renumber(path):
        info = lstat(path)
        if path.parent == parent and path.name.startswith("hobbies.neko-kept-"):
            return os.stat_result((info.st_mode, 0 if new_number == "zero" else info.st_ino + 1, *info[2:]))
        return info

    def fault(path):
        if (boundary == "directory" and path == parent) or (
            boundary == "receipt" and Path(path) == anchor and marker.exists()
            and migration.load_storage_migration(manager).get("retained_hobby_receipts")
        ):
            faults.append(path)
            raise OSError("transient sync error")
        return sync(path)

    monkeypatch.setattr(Path, "lstat", renumber)
    with monkeypatch.context() as stop:
        stop.setattr(migration, "_fsync_directory", fault)
        stop.setattr(file_utils, "_fsync_directory", fault)
        paused = migration.run_pending_storage_migration(manager)
        assert faults and paused["error_code"] == "migration_hobby_keep_failed"
        assert marker.is_dir()
    kept, = parent.glob("hobbies.neko-kept-*")
    # A same-name directory with identical bytes must not complete the handoff.
    parked = tmp_path / "held-copy"
    kept.rename(parked)
    kept.mkdir()
    (kept / _BOOK.name).write_bytes(a)
    conflict = migration.run_pending_storage_migration(manager)
    assert conflict["error_code"] == "migration_hobby_keep_failed" and marker.is_dir()
    assert (kept / _BOOK.name).read_bytes() == (parked / _BOOK.name).read_bytes() == a
    kept.rename(tmp_path / "replacement")
    parked.rename(kept)
    for _ in range(2):
        result = migration.run_pending_storage_migration(manager)
        assert result["payload"]["error_code"] == "migration_requires_newer_version"
        assert _kept_book(manager, target).parent == kept and not tx.exists()
        assert (source / _BOOK).read_bytes() == a and (target / _BOOK).read_bytes() == b
        assert (kept / _BOOK.name).read_bytes() == a


@pytest.mark.unit
@pytest.mark.parametrize("replaced", [True, False])
@pytest.mark.parametrize("classified", [False, True])
def test_hobby_handoff_mode_without_descriptor_only_restores_original(tmp_path, monkeypatch, replaced, classified):
    source, kept = tmp_path / "source", tmp_path / "kept"
    source.mkdir()
    modes = []
    lstat = Path.lstat

    def read_mode(path):
        info = lstat(path)
        return os.stat_result((stat.S_IFDIR | 0o550, *info[1:])) if path == source else info

    def verify():
        if replaced:
            kept.rename(tmp_path / "parked")
            kept.mkdir()
        if classified:
            raise migration.StorageMigrationError("migration_rollback_required", "transient read failure")
        raise OSError("transient read failure")

    fake = SimpleNamespace(**{**vars(os), "supports_fd": set(), "chmod": lambda p, m: modes.append((p, m))})
    monkeypatch.setattr(migration, "os", fake)
    monkeypatch.setattr(Path, "lstat", read_mode)
    with pytest.raises((OSError, migration.StorageMigrationError), match="transient read"):
        migration._move_entry_keeping_mode(source, kept, overwrite=False, verify_moved=verify)
    assert modes == ([(source, 0o750)] if replaced else [(source, 0o750), (kept, 0o550)])


@pytest.mark.unit
def test_hobby_handoff_restores_the_borrowed_mode_on_the_original_object(tmp_path, monkeypatch):
    source = tmp_path / "original"
    kept = tmp_path / "kept"
    parked = tmp_path / "parked"
    source.mkdir()
    parked.mkdir()
    lstat = Path.lstat
    handle = 91234
    writes = []

    def read_mode(path):
        info = lstat(path)
        if path == source:
            return os.stat_result((stat.S_IFDIR | 0o550, *info[1:]))
        return info

    def record_mode(path, mode):
        writes.append((path, mode))

    def exchange(original, destination, **kwargs):
        original.rename(parked / "actual-copy")
        destination.mkdir()

    def reject():
        raise OSError("cannot identify kept directory")

    # Directory descriptors and mode changes are simulated on every platform.
    fake = SimpleNamespace(**{
        **vars(os), "supports_fd": {record_mode}, "chmod": record_mode,
        "open": lambda path, flags: handle, "close": lambda fd: None,
    })
    monkeypatch.setattr(migration, "os", fake)
    monkeypatch.setattr(migration, "_publish_without_overwrite", exchange)
    monkeypatch.setattr(Path, "lstat", read_mode)
    with pytest.raises(OSError, match="cannot identify"):
        migration._move_entry_keeping_mode(source, kept, overwrite=False, verify_moved=reject)
    assert writes == [(handle, 0o750), (handle, 0o550)]


@pytest.mark.unit
@pytest.mark.parametrize("interrupted", [False, True])
def test_hobby_handoff_waits_for_receipt_sync_before_releasing_backup(tmp_path, monkeypatch, interrupted):
    from utils import file_utils

    manager = _make_config_manager(tmp_path)
    source, target = manager.app_docs_dir, tmp_path / "target" / "N.E.K.O"
    a = _original(source, "journal A")
    b = _original(target, "cover B")
    _interrupt_publish(manager, source, target, monkeypatch, "published")
    transaction = Path(migration.migration_transaction_root(migration.load_storage_migration(manager)))
    marker = transaction / "hobby-handoff.pending"
    anchor = migration.get_storage_migration_path(manager).parent
    sync = file_utils._fsync_directory
    attempts = []

    def fail_receipt(path):
        if Path(path) == anchor and marker.exists() and migration.load_storage_migration(manager).get(
            "retained_hobby_receipts"
        ):
            attempts.append(path)
            if interrupted and len(attempts) == 1:
                raise _PowerLoss
            raise OSError("failed to sync the receipt on the anchor volume")
        sync(path)

    with monkeypatch.context() as fault:
        fault.setattr(file_utils, "_fsync_directory", fail_receipt)
        if interrupted:
            with pytest.raises(_PowerLoss):
                migration.run_pending_storage_migration(manager)
        for _ in range(2):
            paused = migration.run_pending_storage_migration(manager)
            assert paused["error_code"] == "migration_hobby_keep_failed"
            assert marker.is_dir() and migration.is_storage_migration_pending(paused["payload"])
            assert (source / _BOOK).read_bytes() == a and (target / _BOOK).read_bytes() == b
            kept, = (target / "companion").glob("hobbies.neko-kept-*")
            assert (kept / _BOOK.name).read_bytes() == a
    assert len(attempts) >= 2
    retry = migration.run_pending_storage_migration(manager)
    assert retry["error_code"] == "migration_requires_newer_version"
    assert _kept_book(manager, target).parent == kept and not transaction.exists()


@pytest.mark.unit
def test_hobby_handoff_syncs_before_rename_and_retries_busy_marker(tmp_path, monkeypatch):
    manager = _make_config_manager(tmp_path)
    source, target = manager.app_docs_dir, tmp_path / "target" / "N.E.K.O"
    a = _original(source, "journal A")
    b = _original(target, "cover B")
    _interrupt_publish(manager, source, target, monkeypatch, "published")
    transaction = Path(migration.migration_transaction_root(migration.load_storage_migration(manager)))
    marker = transaction / "hobby-handoff.pending"
    withdrawn = transaction / "trash" / _BOOK
    events = []

    def fail_sync(path):
        assert path == transaction and marker.is_dir()
        assert withdrawn.read_bytes() == a
        events.append("sync")
        raise OSError("directory sync failed")

    with monkeypatch.context() as stop:
        stop.setattr(migration, "_fsync_directory", fail_sync)
        result = migration.run_pending_storage_migration(manager)
    assert result["error_code"] == "migration_hobby_keep_failed"
    assert events == ["sync"] and marker.is_dir() and withdrawn.read_bytes() == a
    remove = Path.rmdir

    def busy_marker(path):
        if path == marker and "confirmed" not in events:
            assert _kept_book(manager, target).read_bytes() == a
            events.append("confirmed")
            raise OSError("marker still busy")
        return remove(path)

    monkeypatch.setattr(Path, "rmdir", busy_marker)
    retry = migration.run_pending_storage_migration(manager)
    assert events == ["sync", "confirmed"] and not transaction.exists()
    assert retry["error_code"] == "migration_requires_newer_version"
    assert (source / _BOOK).read_bytes() == a and (target / _BOOK).read_bytes() == b
    assert _kept_book(manager, target).read_bytes() == a


@pytest.mark.unit
def test_hobby_handoff_does_not_confirm_a_replacement(tmp_path, monkeypatch):
    manager = _make_config_manager(tmp_path)
    source, target = manager.app_docs_dir, tmp_path / "target" / "N.E.K.O"
    a = _original(source, "journal A")
    b = _original(target, "cover B")
    _interrupt_publish(manager, source, target, monkeypatch, "published")
    transaction = Path(migration.migration_transaction_root(migration.load_storage_migration(manager)))
    saved = tmp_path / "moved-by-sync"
    publish = migration._publish_without_overwrite

    def swap(original, destination, **kwargs):
        publish(original, destination, **kwargs)
        if destination.name.startswith("hobbies.neko-kept-"):
            destination.rename(saved)
            destination.mkdir()
            (destination / _BOOK.name).write_bytes((saved / _BOOK.name).read_bytes())

    with monkeypatch.context() as sync:
        sync.setattr(migration, "_publish_without_overwrite", swap)
        first = migration.run_pending_storage_migration(manager)
    assert first["error_code"] == "migration_hobby_keep_failed"
    replacement, = (target / "companion").glob("hobbies.neko-kept-*")
    for _ in range(2):
        retry = migration.run_pending_storage_migration(manager)
        assert retry["error_code"] == "migration_hobby_keep_failed"
        assert not retry["payload"].get("retained_hobby_paths")
        assert retry["payload"]["retaining_hobby"]["slot"] == "trash"
        assert (transaction / "hobby-handoff.pending").exists()
        assert (source / _BOOK).read_bytes() == a and (target / _BOOK).read_bytes() == b
        assert (replacement / _BOOK.name).read_bytes() == (saved / _BOOK.name).read_bytes() == a
    replacement.rename(tmp_path / "replacement")
    saved.rename(replacement)
    assert migration.run_pending_storage_migration(manager)["error_code"] == "migration_requires_newer_version"
    assert _kept_book(manager, target).parent == replacement
    assert not transaction.exists()


@pytest.mark.unit
def test_hobby_migration_without_rollback_creates_no_kept_copy(tmp_path, monkeypatch):
    manager = _make_config_manager(tmp_path)
    source = manager.app_docs_dir
    target = tmp_path / "target" / "N.E.K.O"
    a = _original(source, "journal A")
    _original(target, "cover B")
    names = migration.MIGRATED_RUNTIME_ENTRY_NAMES
    if _ENTRY not in names:
        monkeypatch.setattr(migration, "MIGRATED_RUNTIME_ENTRY_NAMES", (*names, _ENTRY))
    _schedule(manager, source, target)
    assert migration.run_pending_storage_migration(manager)["completed"]
    assert (source / _BOOK).read_bytes() == (target / _BOOK).read_bytes() == a
    assert not migration.load_storage_migration(manager).get("retained_hobby_paths")
    assert not list((target / "companion").glob("hobbies.neko-kept-*"))


@pytest.mark.unit
def test_kept_work_does_not_overwrite_an_existing_folder(tmp_path, monkeypatch):
    manager = _make_config_manager(tmp_path)
    source = manager.app_docs_dir
    target = tmp_path / "target" / "N.E.K.O"
    a = _original(source, "journal A")
    _original(target, "cover B")
    _interrupt_publish(manager, source, target, monkeypatch, "backed_up")
    publish = migration._publish_without_overwrite
    other = None

    def occupy_first_destination(staged, destination, **kwargs):
        nonlocal other
        if other is None and Path(destination).name.startswith("hobbies.neko-kept-"):
            other = Path(destination)
            other.mkdir()
            (other / _BOOK.name).write_bytes(b"older work")
        return publish(staged, destination, **kwargs)

    monkeypatch.setattr(migration, "_publish_without_overwrite", occupy_first_destination)
    migration.run_pending_storage_migration(manager)
    kept = _kept_book(manager, target)
    assert other is not None and kept.parent != other
    assert (other / _BOOK.name).read_bytes() == b"older work"
    assert kept.read_bytes() == a


@pytest.mark.unit
@pytest.mark.parametrize("event", ["occupied", "failed", "interrupted", "withdrawal", "changed", "zero"])
def test_retain_read_only_hobbies_preserves_mode_and_originals(tmp_path, monkeypatch, event):
    """Exercise a filesystem that requires a writable directory for this move."""
    manager = _make_config_manager(tmp_path)
    source = manager.app_docs_dir
    target = tmp_path / "target" / "N.E.K.O"
    a = _original(source, "journal A")
    b = _original(target, "cover B")
    _interrupt_publish(manager, source, target, monkeypatch, "published")
    payload = migration.load_storage_migration(manager)
    transaction = Path(migration.migration_transaction_root(payload))
    withdrawn = transaction / "trash" / _ENTRY
    published = (target / _ENTRY).stat()
    modes = {(target / _ENTRY if event == "withdrawal" else withdrawn): 0o550}
    lstat = Path.lstat
    publish = migration._publish_without_overwrite
    attempts = []
    reads = []
    directory_info = migration._hobby_directory_info

    def inspect_moved(path):
        if event in {"changed", "zero"} and path in attempts:
            reads.append(path)
            if len(reads) == 2:
                raise OSError("transient failure after the first successful verification")
        return directory_info(path)

    monkeypatch.setattr(migration, "_hobby_directory_info", inspect_moved)

    def read_mode(path):
        info = lstat(path)
        if path not in modes:
            return info
        if event in {"changed", "zero"} and path in attempts:
            new_ino = 0 if event == "zero" else info.st_ino + 1
            return os.stat_result((stat.S_IFDIR | modes[path], new_ino, *info[2:]))
        return os.stat_result((stat.S_IFDIR | modes[path], *info[1:]))

    def record_mode(path, mode):
        if path in modes:
            modes[path] = mode

    def replace(original, destination):
        os.replace(original, destination)
        if event == "withdrawal" and destination == withdrawn:
            modes[destination] = modes.pop(original)
            assert modes[destination] == 0o750
            raise _PowerLoss

    def retain(original, destination, **kwargs):
        if original != withdrawn:
            return publish(original, destination, **kwargs)
        if not modes[original] & stat.S_IWUSR:
            raise PermissionError("read-only directory cannot change parents")
        attempts.append(destination)
        if len(attempts) == 1:
            if event == "failed":
                raise OSError("storage busy")
            if event == "occupied":
                destination.mkdir()
                (destination / _BOOK.name).write_bytes(b"earlier copy")
        publish(original, destination, **kwargs)
        modes[destination] = modes.pop(original)
        if event == "interrupted":
            raise _PowerLoss

    monkeypatch.setattr(Path, "lstat", read_mode)
    fake_os = SimpleNamespace(**{**vars(os), "chmod": record_mode, "replace": replace})
    monkeypatch.setattr(migration, "os", fake_os)
    monkeypatch.setattr(migration, "_publish_without_overwrite", retain)
    if event in ("interrupted", "withdrawal"):
        with pytest.raises(_PowerLoss):
            migration.run_pending_storage_migration(manager)
    elif event in {"changed", "zero"}:
        refusal = migration.run_pending_storage_migration(manager)
        assert refusal["error_code"] == "migration_hobby_keep_failed"
        assert (transaction / "hobby-handoff.pending").exists()
        assert len(reads) >= 2 and len(attempts) == 1
        assert modes[attempts[0]] == 0o550
    elif event == "failed":
        refusal = migration.run_pending_storage_migration(manager)
        assert refusal["error_code"] == "migration_hobby_keep_failed"
        assert migration.is_storage_migration_pending(refusal["payload"])
        assert modes[withdrawn] == 0o550 and (withdrawn / _BOOK.name).read_bytes() == a
    result = migration.run_pending_storage_migration(manager)
    assert result["payload"]["error_code"] == "migration_requires_newer_version"
    kept = _kept_book(manager, target)
    assert kept.parent == attempts[-1] and modes[kept.parent] == 0o550
    assert os.path.samestat(published, kept.parent.stat())
    assert Path(load_storage_policy(manager)["selected_root"]) == source
    assert (source / _BOOK).read_bytes() == kept.read_bytes() == a
    assert (target / _BOOK).read_bytes() == b
    if event == "occupied":
        assert (attempts[0] / _BOOK.name).read_bytes() == b"earlier copy"


@pytest.mark.unit
@pytest.mark.parametrize("same_bytes", [False, True])
def test_rollback_rechecks_the_restored_hobby_directory_on_restart(tmp_path, monkeypatch, same_bytes):
    manager = _make_config_manager(tmp_path)
    source = manager.app_docs_dir
    target = tmp_path / "target" / "N.E.K.O"
    a = _original(source, "journal A")
    b = _original(target, "cover B")
    original = (target / _ENTRY).stat()
    _interrupt_publish(manager, source, target, monkeypatch, "published")
    checkpoint = migration.load_storage_migration(manager)
    transaction = Path(migration.migration_transaction_root(checkpoint))

    def stop_at_cleanup(path):
        assert path == transaction and (target / _BOOK).read_bytes() == b
        raise _PowerLoss

    with monkeypatch.context() as stop:
        stop.setattr(migration, "_remove_transaction", stop_at_cleanup)
        with pytest.raises(_PowerLoss):
            migration.run_pending_storage_migration(manager)

    kept = _kept_book(manager, target)
    c = _edit_journal(kept)
    saved = tmp_path / "restored-B"
    (target / _ENTRY).rename(saved)
    assert os.path.samestat(original, saved.stat())
    if same_bytes:
        (target / _ENTRY).mkdir()
        (target / _BOOK).write_bytes(b)
        d = b
    else:
        d = _original(target, "different D")
    replacement = (target / _ENTRY).stat()
    assert not os.path.samestat(original, replacement)

    for _ in range(2):
        result = migration.run_pending_storage_migration(manager)
        assert result["error_code"] == "migration_publish_conflict"
        assert migration.is_storage_migration_pending(result["payload"])
        assert result["payload"]["txid"] == checkpoint["txid"]
        assert Path(load_storage_policy(manager)["selected_root"]) == source
        assert transaction.is_dir() and os.path.samestat(replacement, (target / _ENTRY).stat())
        assert (source / _BOOK).read_bytes() == a and (target / _BOOK).read_bytes() == d
        assert (saved / _BOOK.name).read_bytes() == b and kept.read_bytes() == c

    # A user puts the confirmed original back. Recovery may now finish.
    other = tmp_path / "separate-D"
    (target / _ENTRY).rename(other)
    saved.rename(target / _ENTRY)
    retry = migration.run_pending_storage_migration(manager)
    assert retry["error_code"] == "migration_requires_newer_version"
    assert not transaction.exists() and (target / _BOOK).read_bytes() == b
    assert (other / _BOOK.name).read_bytes() == d and kept.read_bytes() == c
    assert (source / _BOOK).read_bytes() == a and _kept_book(manager, target) == kept


@pytest.mark.unit
@pytest.mark.parametrize(
    ("number", "event"),
    [
        ("zero", "normal"),
        ("changed", "normal"),
        ("zero", "interrupted"),
        ("changed", "interrupted"),
        ("zero", "failed"),
    ],
)
def test_rollback_keeps_one_copy_with_unstable_directory_numbers(tmp_path, monkeypatch, number, event):
    manager = _make_config_manager(tmp_path)
    source = manager.app_docs_dir
    target = tmp_path / "target" / "N.E.K.O"
    a = _original(source, "journal A")
    b = _original(target, "cover B")
    _interrupt_publish(manager, source, target, monkeypatch, "published")
    transaction = Path(migration.migration_transaction_root(migration.load_storage_migration(manager)))
    withdrawn = transaction / "trash" / _ENTRY
    lstat = Path.lstat
    publish = migration._publish_without_overwrite
    moved = []
    unavailable = event == "failed"

    def read_number(path):
        info = lstat(path)
        retained = path.parent == target / "companion" and path.name.startswith("hobbies.neko-kept-")
        if not retained and path != withdrawn:
            return info
        ino = 0 if number == "zero" else info.st_ino + int(retained)
        return os.stat_result((info.st_mode, ino, *info[2:]))

    def retain(original, destination, **kwargs):
        if original == withdrawn and unavailable:
            raise OSError("temporary storage error before rename")
        publish(original, destination, **kwargs)
        if original == withdrawn:
            moved.append(destination)
            if event == "interrupted":
                raise _PowerLoss

    monkeypatch.setattr(Path, "lstat", read_number)
    monkeypatch.setattr(migration, "_publish_without_overwrite", retain)
    if event == "interrupted":
        with pytest.raises(_PowerLoss):
            migration.run_pending_storage_migration(manager)
        for _ in range(2):
            refusal = migration.run_pending_storage_migration(manager)
            assert refusal["error_code"] == "migration_hobby_keep_failed"
            assert migration.is_storage_migration_pending(refusal["payload"])
            assert transaction.is_dir() and not refusal["payload"].get("retained_hobby_paths")
    else:
        if event == "failed":
            refusal = migration.run_pending_storage_migration(manager)
            assert refusal["error_code"] == "migration_hobby_keep_failed"
            assert migration.is_storage_migration_pending(refusal["payload"])
            assert (withdrawn / _BOOK.name).read_bytes() == a and not moved
            assert not list((target / "companion").glob("hobbies.neko-kept-*"))
            unavailable = False
        result = migration.run_pending_storage_migration(manager)
        assert result["error_code"] == "migration_requires_newer_version"
        assert not transaction.exists() and _kept_book(manager, target).parent == moved[0]
    kept, = moved
    assert list((target / "companion").glob("hobbies.neko-kept-*")) == [kept]
    assert Path(load_storage_policy(manager)["selected_root"]) == source
    assert (source / _BOOK).read_bytes() == (kept / _BOOK.name).read_bytes() == a
    assert (target / _BOOK).read_bytes() == b


@pytest.mark.unit
@pytest.mark.parametrize("event", ["cleanup", "same_bytes_replacement", "zero", "inside_move"])
def test_restore_restarts_with_the_hobby_number_after_rename(tmp_path, monkeypatch, event):
    manager = _make_config_manager(tmp_path)
    source = manager.app_docs_dir
    target = tmp_path / "target" / "N.E.K.O"
    a = _original(source, "journal A")
    b = _original(target, "cover B")
    original = (target / _ENTRY).stat()
    _interrupt_publish(manager, source, target, monkeypatch, "published")
    transaction = Path(migration.migration_transaction_root(migration.load_storage_migration(manager)))
    restored = target / _ENTRY
    move = migration._move_entry_keeping_mode
    lstat = Path.lstat
    moved = False

    def read_number(path):
        info = lstat(path)
        if moved and path == restored:
            ino = 0 if event == "zero" else info.st_ino + 1
            return os.stat_result((info.st_mode, ino, *info[2:]))
        return info

    def restore(entry, destination, **kwargs):
        nonlocal moved
        move(entry, destination, **kwargs)
        if entry == transaction / "backup" / _ENTRY and destination == restored:
            moved = True
            if event == "inside_move":
                raise _PowerLoss

    def stop_at_cleanup(path):
        assert path == transaction and moved and event != "inside_move"
        raise _PowerLoss

    monkeypatch.setattr(Path, "lstat", read_number)
    with monkeypatch.context() as stop:
        stop.setattr(migration, "_move_entry_keeping_mode", restore)
        stop.setattr(migration, "_remove_transaction", stop_at_cleanup)
        with pytest.raises(_PowerLoss):
            migration.run_pending_storage_migration(manager)

    assert moved and os.path.samestat(original, restored.stat())
    if event == "same_bytes_replacement":
        restored.rename(tmp_path / "saved-B")
        restored.mkdir()
        (target / _BOOK).write_bytes(b)
        assert not os.path.samestat(original, restored.stat())

    result = migration.run_pending_storage_migration(manager)
    if event == "cleanup":
        assert result["error_code"] == "migration_requires_newer_version"
        assert not transaction.exists() and _kept_book(manager, target).read_bytes() == a
    else:
        assert result["error_code"] == "migration_publish_conflict"
        assert transaction.is_dir() and migration.is_storage_migration_pending(result["payload"])
        if event == "same_bytes_replacement":
            assert (tmp_path / "saved-B" / _BOOK.name).read_bytes() == b
    assert Path(load_storage_policy(manager)["selected_root"]) == source
    assert (source / _BOOK).read_bytes() == a and (target / _BOOK).read_bytes() == b


@pytest.mark.unit
def test_hobby_restore_preserves_an_empty_directory_created_just_before_the_move(tmp_path, monkeypatch):
    manager = _make_config_manager(tmp_path)
    source = manager.app_docs_dir
    target = tmp_path / "target" / "N.E.K.O"
    a = _original(source, "journal A")
    b = _original(target, "cover B")
    _interrupt_publish(manager, source, target, monkeypatch, "published")
    transaction = Path(migration.migration_transaction_root(migration.load_storage_migration(manager)))
    backup = transaction / "backup"
    move = migration._move_entry_keeping_mode
    newcomer = None

    def occupy_name(entry, destination, **kwargs):
        nonlocal newcomer
        if entry == backup / _ENTRY and destination == target / _ENTRY:
            destination.mkdir()
            newcomer = destination.stat()
        return move(entry, destination, **kwargs)

    with monkeypatch.context() as race:
        race.setattr(migration, "_move_entry_keeping_mode", occupy_name)
        result = migration.run_pending_storage_migration(manager)

    assert newcomer is not None and os.path.samestat(newcomer, (target / _ENTRY).stat())
    assert not any((target / _ENTRY).iterdir())
    assert (source / _BOOK).read_bytes() == (transaction / "trash" / _BOOK).read_bytes() == a
    assert (backup / _BOOK).read_bytes() == b
    assert Path(load_storage_policy(manager)["selected_root"]) == source
    assert migration.is_storage_migration_pending(result["payload"])
    assert result["error_code"] == "migration_publish_conflict"

    separate = tmp_path / "new-empty-directory"
    (target / _ENTRY).rename(separate)
    retry = migration.run_pending_storage_migration(manager)
    assert retry["error_code"] == "migration_requires_newer_version"
    assert os.path.samestat(newcomer, separate.stat()) and not any(separate.iterdir())
    assert not transaction.exists() and (target / _BOOK).read_bytes() == b
    assert _kept_book(manager, target).read_bytes() == a


@pytest.mark.unit
@pytest.mark.parametrize("boundary", ["backed_up", "published"])
@pytest.mark.parametrize("event", ["interrupted", "failed", "unrecorded", "zero", "replaced", "written"])
def test_hobby_restore_retries_only_its_confirmed_empty_reservation(tmp_path, monkeypatch, boundary, event):
    manager = _make_config_manager(tmp_path)
    source = manager.app_docs_dir
    target = tmp_path / "target" / "N.E.K.O"
    a = _original(source, "journal A")
    b = _original(target, "cover B")
    _interrupt_publish(manager, source, target, monkeypatch, boundary)
    checkpoint = migration.load_storage_migration(manager)
    assert (_ENTRY in checkpoint["published_entries"]) == (boundary == "published")
    transaction = Path(migration.migration_transaction_root(checkpoint))
    backup = transaction / "backup"
    work_copy = transaction / ("stage" if boundary == "backed_up" else "trash") / _BOOK
    destination = target / _ENTRY
    lstat = Path.lstat
    reservation = None

    def read_number(path):
        info = lstat(path)
        if event == "zero" and path == destination and reservation is not None:
            return os.stat_result((info.st_mode, 0, *info[2:]))
        return info

    def reserve(path, *args, **kwargs):
        nonlocal reservation
        os.mkdir(path, *args, **kwargs)
        if path == destination:
            reservation = path.stat()
            if event == "unrecorded":
                raise _PowerLoss

    def stop_before_move(entry, path):
        assert entry == backup / _ENTRY and path == destination
        if event == "failed":
            raise OSError("temporary failure before rename")
        raise _PowerLoss

    # Exercise the real mkdir fallback, even on hosts with a native no-replace rename.
    monkeypatch.setattr(Path, "lstat", read_number)
    with monkeypatch.context() as stop:
        fake_os = SimpleNamespace(**{**vars(os), "name": "posix", "mkdir": reserve, "rename": stop_before_move})
        stop.setattr(migration, "os", fake_os)
        stop.setattr(migration, "_rename_no_replace", lambda src, dst: False)
        if event == "failed":
            failure = migration.run_pending_storage_migration(manager)
            assert migration.is_storage_migration_pending(failure["payload"])
        else:
            with pytest.raises(_PowerLoss):
                migration.run_pending_storage_migration(manager)

    assert reservation is not None and os.path.samestat(reservation, destination.stat())
    assert (backup / _BOOK).read_bytes() == b and work_copy.read_bytes() == a
    assert not any(destination.iterdir())
    if event == "replaced":
        destination.rename(tmp_path / "first-reservation")
        destination.mkdir()
        assert not os.path.samestat(reservation, destination.stat())
    elif event == "written":
        (destination / "new-work").write_bytes(b"new")
    occupant = destination.stat()
    retry = migration.run_pending_storage_migration(manager)
    assert (source / _BOOK).read_bytes() == a
    assert Path(load_storage_policy(manager)["selected_root"]) == source
    if event in ("interrupted", "failed"):
        assert retry["error_code"] == "migration_requires_newer_version"
        assert not transaction.exists() and (target / _BOOK).read_bytes() == b
        kept = _kept_book(manager, target)
        assert kept.read_bytes() == a
        assert not migration.run_pending_storage_migration(manager)["attempted"]
        assert _kept_book(manager, target) == kept and kept.read_bytes() == a
        assert (target / _BOOK).read_bytes() == b
        assert Path(load_storage_policy(manager)["selected_root"]) == source
    else:
        assert retry["error_code"] == "migration_publish_conflict"
        assert migration.is_storage_migration_pending(retry["payload"])
        assert os.path.samestat(occupant, destination.stat())
        assert (backup / _BOOK).read_bytes() == b and work_copy.read_bytes() == a
        if event == "written":
            assert (destination / "new-work").read_bytes() == b"new"
        else:
            assert not any(destination.iterdir())


@pytest.mark.unit
@pytest.mark.parametrize("arrival", ["staged", "published", "none"])
def test_older_reader_does_not_switch_roots_if_hobbies_arrive_during_migration(tmp_path, monkeypatch, arrival):
    manager = _make_config_manager(tmp_path)
    source = manager.app_docs_dir
    target = tmp_path / "target" / "N.E.K.O"
    config = Path("config/characters.json")
    (source / config).parent.mkdir(parents=True, exist_ok=True)
    (source / config).write_bytes(b'{"current":"A"}')
    if arrival == "published":
        (target / config).parent.mkdir(parents=True)
        (target / config).write_bytes(b'{"current":"B"}')
    save_storage_policy(manager, selected_root=source, selection_source="custom")
    older = tuple(name for name in migration.MIGRATED_RUNTIME_ENTRY_NAMES if name != _ENTRY)
    monkeypatch.setattr(migration, "MIGRATED_RUNTIME_ENTRY_NAMES", older)
    copy = migration._copy_and_verify_entry
    publish = migration._publish_without_overwrite
    work = None
    published = False

    def stage(entry, staged, **kwargs):
        nonlocal work
        result = copy(entry, staged, **kwargs)
        if entry == source / "config" and arrival == "staged":
            work = _original(source, "synced journal")
        return result

    def install(staged, destination, **kwargs):
        nonlocal work, published
        publish(staged, destination, **kwargs)
        if destination == target / "config":
            published = True
            if arrival == "published":
                work = _original(source, "synced journal")

    monkeypatch.setattr(migration, "_copy_and_verify_entry", stage)
    monkeypatch.setattr(migration, "_publish_without_overwrite", install)
    _schedule(manager, source, target)
    result = migration.run_pending_storage_migration(manager)
    assert (source / config).read_bytes() == b'{"current":"A"}'
    selected = Path(load_storage_policy(manager)["selected_root"])
    if arrival == "none":
        assert result["completed"] and selected == target and published
        assert (target / config).is_file()
        return
    assert work is not None and (source / _BOOK).read_bytes() == work
    assert not (target / _BOOK).exists()
    assert selected == source and result["error_code"] == "migration_requires_newer_version"
    if arrival == "staged":
        assert not published and not (target / "config").exists()
    else:
        assert published and (target / config).read_bytes() == b'{"current":"B"}'


@pytest.mark.unit
@pytest.mark.parametrize("change", ["unchanged", "edit", "replacement", "appeared"])
def test_hobby_overwrite_requires_the_confirmed_original(tmp_path, change):
    manager = _make_config_manager(tmp_path)
    source = manager.app_docs_dir
    target = tmp_path / "target" / "N.E.K.O"
    save_storage_policy(manager, selected_root=source, selection_source="current")
    a = _original(source, "A")
    if change != "appeared":
        b = _original(target, "B")
    _schedule(manager, source, target)

    if change == "replacement":
        (target / _ENTRY).rename(tmp_path / "B")
        (target / _ENTRY).mkdir()
        (target / _BOOK).write_bytes(b)
        expected = b  # Identical bytes in another directory are not the approved work.
    elif change == "edit":
        expected = _edit_journal(target / _BOOK)
    elif change == "appeared":
        expected = _original(target, "C")
    else:
        expected = a

    result = migration.run_pending_storage_migration(manager)
    assert (source / _BOOK).read_bytes() == a
    assert (target / _BOOK).read_bytes() == expected
    assert not migration.run_pending_storage_migration(manager)["attempted"]
    if change == "unchanged":
        assert result["completed"] and Path(load_storage_policy(manager)["selected_root"]) == target
    else:
        assert result["error_code"] == "target_confirmation_required"
        assert Path(load_storage_policy(manager)["selected_root"]) == source
        _schedule(manager, source, target)
        assert migration.run_pending_storage_migration(manager)["completed"]
        assert (target / _BOOK).read_bytes() == a


@pytest.mark.unit
@pytest.mark.parametrize("event", ["missing", "error", "intact"])
def test_unpublished_work_survives_source_loss_until_recovery(tmp_path, monkeypatch, event):
    manager = _make_config_manager(tmp_path)
    source = manager.app_docs_dir
    target = tmp_path / "target" / "N.E.K.O"
    save_storage_policy(manager, selected_root=source, selection_source="current")
    a = _original(source, "A")
    b = _original(target, "B")
    scheduled = _schedule(manager, source, target)
    stage = Path(migration.migration_transaction_root(scheduled)) / "stage" / _BOOK
    persist = migration._persist_migration_payload
    moved = tmp_path / "offline.sqlite3"

    def sync_after_staging(*args, **kwargs):
        state = persist(*args, **kwargs)
        if _ENTRY in kwargs.get("staged_source_manifests", {}):
            assert stage.read_bytes() == a
            if event != "intact":
                (source / _BOOK).rename(moved)
            if event != "missing":
                raise OSError("stopped after the copy")
        return state

    with monkeypatch.context() as sync:
        sync.setattr(migration, "_persist_migration_payload", sync_after_staging)
        result = migration.run_pending_storage_migration(manager)
    assert not result["completed"] and (target / _BOOK).read_bytes() == b
    if event == "intact":
        assert (source / _BOOK).read_bytes() == a and not stage.exists()
        return
    for _ in range(2):
        assert stage.read_bytes() == a and result["error_code"] == "migration_source_missing"
        assert migration.is_storage_migration_pending(result["payload"])
        assert Path(load_storage_policy(manager)["selected_root"]) == source
        result = migration.run_pending_storage_migration(manager)
    moved.rename(source / _BOOK)
    assert migration.run_pending_storage_migration(manager)["completed"]
    assert (source / _BOOK).read_bytes() == (target / _BOOK).read_bytes() == a


@pytest.mark.unit
def test_confirmed_absence_is_not_permission_to_replace_a_later_work(tmp_path, monkeypatch):
    manager = _make_config_manager(tmp_path)
    source = manager.app_docs_dir
    target = tmp_path / "target" / "N.E.K.O"
    save_storage_policy(manager, selected_root=source, selection_source="current")
    a = _original(source, "journal A")
    (target / "config").mkdir(parents=True)
    (target / "config/characters.json").write_bytes(b'{"current":"B"}')
    _schedule(manager, source, target)
    ready = migration._require_stopped_model_workshops
    arrived = []

    def sync_after_first_check(*args, **kwargs):
        ready(*args, **kwargs)
        if not arrived:
            arrived.append(_original(target, "independent C"))

    monkeypatch.setattr(migration, "_require_stopped_model_workshops", sync_after_first_check)
    result = migration.run_pending_storage_migration(manager)
    assert arrived and (target / _BOOK).read_bytes() == arrived[0]
    assert (source / _BOOK).read_bytes() == a
    assert result["error_code"] == "target_confirmation_required"
    assert Path(load_storage_policy(manager)["selected_root"]) == source
    assert not migration.run_pending_storage_migration(manager)["attempted"]
