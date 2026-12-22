"""Finished migration cleanup must not discard the only remaining work."""

import json
from pathlib import Path

import pytest

from tests.unit.test_hobby_migration_recovery import _BOOK, _ENTRY, _edit_journal, _original
from tests.unit.test_storage_location_router import (
    _make_real_config_manager,
    _v1_migration_that_left_pngtuber_behind,
)
from utils import storage_migration as migration
from utils.cloudsave_runtime import assert_cloudsave_writable
from utils.storage_policy import load_storage_policy


def _preserved(target):
    staged = target.glob(f".smtx/*/stage/{_BOOK.as_posix()}")
    kept = target.glob(f"{_ENTRY}.neko-kept-*/{_BOOK.name}")
    return [path.read_bytes() for path in (*staged, *kept)]


@pytest.mark.unit
@pytest.mark.parametrize("lost_source", [True, False])
def test_v1_catch_up_interrupted_after_verifying_work(tmp_path, monkeypatch, lost_source):
    source, target = _v1_migration_that_left_pngtuber_behind(tmp_path)
    original = _original(source, "unpublished")
    copy = migration._copy_and_verify_entry
    staged = []

    def interrupt(entry, destination, **kwargs):
        result = copy(entry, destination, **kwargs)
        if entry == source / _ENTRY:
            staged.append((destination / _BOOK.name).read_bytes())
            if lost_source:
                (source / _BOOK).unlink()
            else:
                raise OSError("copy interrupted before publication")
        return result

    with monkeypatch.context() as interrupted:
        interrupted.setattr(migration, "_copy_and_verify_entry", interrupt)
        migration.run_pending_storage_migration(_make_real_config_manager(tmp_path))
    assert staged == [original]
    assert not (target / _BOOK).exists()

    if lost_source:
        assert _preserved(target) == [original]
        for _ in range(2):
            restarted = _make_real_config_manager(tmp_path)
            migration.run_pending_storage_migration(restarted)
            assert _preserved(target) == [original]
            assert Path(load_storage_policy(restarted)["selected_root"]) == target
            assert_cloudsave_writable(restarted)
    else:
        assert (source / _BOOK).read_bytes() == original
        assert not _preserved(target)
        migration.run_pending_storage_migration(_make_real_config_manager(tmp_path))
        assert (target / _BOOK).read_bytes() == original


@pytest.mark.unit
@pytest.mark.parametrize("status", ["completed", "failed"])
@pytest.mark.parametrize("source_state", ["missing", "edited", "intact"])
def test_finished_checkpoint_rechecks_staged_work_on_restart(tmp_path, status, source_state):
    manager = _make_real_config_manager(tmp_path)
    source = manager.app_docs_dir
    target = tmp_path / "selected" / "N.E.K.O"
    original = _original(source, "first edition")
    checkpoint = migration.create_pending_storage_migration(
        manager, source_root=source, target_root=target, selection_source="custom",
    )
    transaction = Path(migration.migration_transaction_root(checkpoint))
    manifest, _ = migration._copy_and_verify_entry(source / _ENTRY, transaction / "stage" / _ENTRY)
    checkpoint.update(status=status, staged_source_manifests={_ENTRY: manifest})
    migration.save_storage_migration(manager, checkpoint)
    changed = None
    if source_state == "missing":
        (source / _BOOK).unlink()
    elif source_state == "edited":
        changed = _edit_journal(source / _BOOK)

    for _ in range(2):
        migration.run_pending_storage_migration(_make_real_config_manager(tmp_path))
        if source_state == "intact":
            assert (source / _BOOK).read_bytes() == original
            assert not transaction.exists()
            assert not _preserved(target)
        else:
            assert _preserved(target) == [original]
            if changed is not None:
                assert (source / _BOOK).read_bytes() == changed


@pytest.mark.unit
def test_legacy_leftover_without_a_source_keeps_staged_work(tmp_path):
    """A discarded checkpoint may have left just a target and transaction ID."""
    manager = _make_real_config_manager(tmp_path)
    target = tmp_path / "selected" / "N.E.K.O"
    txid = "0123456789abcdef0123456789abcdef"
    stage = migration._transaction_path(target, txid) / "stage"
    original = _original(stage, "last copy")
    records = migration._transaction_leftovers_path(manager, anchor_root=None)
    records.parent.mkdir(parents=True, exist_ok=True)
    records.write_text(
        json.dumps([{"status": "failed", "target_root": str(target), "txid": txid}]), encoding="utf-8",
    )

    for _ in range(2):
        migration.run_pending_storage_migration(_make_real_config_manager(tmp_path))
        assert _preserved(target) == [original]
