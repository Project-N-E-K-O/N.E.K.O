"""An older workbench-free build must leave both sets of originals recoverable."""

import os
import sqlite3
from contextlib import closing
from pathlib import Path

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

    # A new, explicit overwrite decision may now replace B with A.
    monkeypatch.setattr(migration, "MIGRATED_RUNTIME_ENTRY_NAMES", writer)
    assert _schedule(manager, source, target)["txid"] != scheduled["txid"]
    result = migration.run_pending_storage_migration(manager)
    assert result["completed"] and _ENTRY in result["payload"]["copied_entries"]
    assert Path(load_storage_policy(manager)["selected_root"]) == target
    assert (source / _BOOK).read_bytes() == (target / _BOOK).read_bytes() == a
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

    def change_after_move(previous, destination):
        move(previous, destination)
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

    def edit(path):
        assert path.read_bytes() == a
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE works SET title = 'journal C'")
        data = path.read_bytes()
        assert data not in (a, b)
        return data

    c = None
    expected = "migration_hobby_stage_review"
    if update == "before_withdrawal":
        original_check = migration._source_matches_checkpoint

        def edit_during_recheck(payload, source_root, name, **kwargs):
            nonlocal c
            if name == _ENTRY and kwargs.get("require_manifest") and c is None:
                c = edit(published)
            return original_check(payload, source_root, name, **kwargs)

        with monkeypatch.context() as sync:
            sync.setattr(migration, "_source_matches_checkpoint", edit_during_recheck)
            result = migration.run_pending_storage_migration(manager)
        expected = "migration_publish_conflict"
    elif update == "after_withdrawal":
        move = migration._move_entry_keeping_mode

        def edit_after_move(previous, destination):
            nonlocal c
            move(previous, destination)
            if Path(destination) == withdrawn.parent:
                c = edit(withdrawn)

        with monkeypatch.context() as sync:
            sync.setattr(migration, "_move_entry_keeping_mode", edit_after_move)
            result = migration.run_pending_storage_migration(manager)
    else:
        # Stop after restoring B, before discarding the withdrawn copy of A.
        def stop_at_cleanup(path):
            assert path == transaction
            assert published.read_bytes() == b and withdrawn.read_bytes() == a
            raise _PowerLoss

        with monkeypatch.context() as interrupt:
            interrupt.setattr(migration, "_remove_transaction", stop_at_cleanup)
            with pytest.raises(_PowerLoss):
                migration.run_pending_storage_migration(manager)

        if update == "unchanged":
            retry = migration.run_pending_storage_migration(manager)
            assert retry["error_code"] == "migration_requires_newer_version"
            assert (source / _BOOK).read_bytes() == a and published.read_bytes() == b
            assert not transaction.exists()
            return

        c = edit(withdrawn)
        result = migration.run_pending_storage_migration(manager)

    assert c is not None
    for attempt in range(2):
        if attempt:
            result = migration.run_pending_storage_migration(manager)
        assert (source / _BOOK).read_bytes() == a
        assert Path(load_storage_policy(manager)["selected_root"]) == source
        if update == "before_withdrawal":
            assert published.read_bytes() == c and backup.read_bytes() == b
        else:
            assert published.read_bytes() == b and withdrawn.read_bytes() == c
            assert not migration.can_accept_paused_migration_target(result["payload"])
        assert not result["completed"] and result["error_code"] == expected
        assert result["payload"]["txid"] == checkpoint["txid"]
        assert migration.is_storage_migration_pending(result["payload"])
