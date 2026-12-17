import json
import os
import stat
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from utils.storage_migration import (
    STORAGE_MIGRATION_STATUS_COMPLETED,
    STORAGE_MIGRATION_STATUS_FAILED,
    create_pending_storage_migration,
    get_storage_migration_path,
    is_retained_root_cleanup_available,
    is_storage_migration_pending,
    load_storage_migration,
    run_pending_storage_migration,
    save_storage_migration,
    StorageMigrationError,
)
from utils.storage_policy import load_storage_policy


class _DummyConfigManager:
    def __init__(self, tmp_path: Path):
        self.app_name = "N.E.K.O"
        self.app_docs_dir = tmp_path / "runtime" / self.app_name
        self.app_docs_dir.mkdir(parents=True, exist_ok=True)
        self._standard_root = tmp_path / "anchor-base"

    def _get_standard_data_directory_candidates(self):
        return [self._standard_root]


def _make_config_manager(tmp_path: Path):
    from utils.config_manager import ConfigManager

    standard_root = tmp_path / "anchor-base"
    patchers = [
        patch.object(ConfigManager, "_get_documents_directory", return_value=tmp_path / "runtime-parent"),
        patch.object(ConfigManager, "_get_standard_data_directory_candidates", return_value=[standard_root]),
    ]
    with patchers[0], patchers[1]:
        config_manager = ConfigManager("N.E.K.O")
    config_manager._get_standard_data_directory_candidates = lambda: [standard_root]
    return config_manager


def _make_anchor_root_config_manager(tmp_path: Path):
    from utils.config_manager import ConfigManager

    standard_root = tmp_path / "anchor-base"
    patchers = [
        patch.object(ConfigManager, "_get_documents_directory", return_value=standard_root),
        patch.object(ConfigManager, "_get_standard_data_directory_candidates", return_value=[standard_root]),
    ]
    with patchers[0], patchers[1]:
        config_manager = ConfigManager("N.E.K.O")
    config_manager._get_standard_data_directory_candidates = lambda: [standard_root]
    return config_manager


def _write_memory_tree(root: Path, *, marker: str = "source") -> None:
    memory_root = root / "memory"
    (memory_root / "Alice" / "facts").mkdir(parents=True, exist_ok=True)
    (memory_root / "Alice" / "recent.json").write_text(marker, encoding="utf-8")
    (memory_root / "Alice" / "facts" / "facts.json").write_text(
        marker, encoding="utf-8"
    )
    (memory_root / ".staging" / "job-1").mkdir(parents=True)
    (memory_root / ".staging" / "job-1" / "state.json").write_text(
        marker, encoding="utf-8"
    )
    (memory_root / "empty-dir").mkdir()


@pytest.mark.unit
def test_create_pending_storage_migration_writes_anchor_checkpoint(tmp_path):
    config_manager = _DummyConfigManager(tmp_path)
    target_root = tmp_path / "new-storage" / "N.E.K.O"

    payload = create_pending_storage_migration(
        config_manager,
        source_root=config_manager.app_docs_dir,
        target_root=target_root,
        selection_source="recommended",
    )

    checkpoint_path = get_storage_migration_path(config_manager)
    assert checkpoint_path == tmp_path / "anchor-base" / "N.E.K.O" / "state" / "storage_migration.json"
    assert checkpoint_path.is_file()

    reloaded_payload = load_storage_migration(config_manager)
    assert reloaded_payload == payload
    assert payload["source_root"] == str(config_manager.app_docs_dir)
    assert payload["target_root"] == str(target_root.resolve())
    assert payload["selection_source"] == "recommended"
    assert payload["status"] == "pending"
    assert is_storage_migration_pending(payload) is True


@pytest.mark.unit
def test_is_storage_migration_pending_ignores_terminal_status():
    payload = {
        "status": STORAGE_MIGRATION_STATUS_FAILED,
        "source_root": "/tmp/source",
        "target_root": "/tmp/target",
    }

    assert is_storage_migration_pending(payload) is False


@pytest.mark.unit
def test_retained_root_cleanup_rejects_paths_that_contain_protected_roots(tmp_path):
    retained_root = tmp_path / "retained"
    current_root = retained_root / "current" / "N.E.K.O"
    anchor_root = tmp_path / "anchor" / "N.E.K.O"
    target_root = retained_root / "target" / "N.E.K.O"
    retained_root.mkdir(parents=True)
    current_root.mkdir(parents=True)
    anchor_root.mkdir(parents=True)
    target_root.mkdir(parents=True)

    assert not is_retained_root_cleanup_available(
        retained_root,
        current_root=current_root,
        anchor_root=anchor_root,
        target_root=target_root,
    )
    assert not is_retained_root_cleanup_available(
        tmp_path,
        current_root=current_root,
        anchor_root=anchor_root,
        target_root=target_root,
    )


@pytest.mark.unit
def test_staging_prefix_keeps_windows_paths_short():
    """Staging must not push a file that fits at its final path past MAX_PATH.

    Before staging, a migrated file only needed to fit at ``<target>/<entry>/...``.
    The transaction layer stages it at ``<target>/<tx dir>/<txid>/stage/<entry>/...``
    first; with the original 71-character prefix, an avatar-tool record under a
    normal pytest temp root already crossed 260 characters on Windows.
    """
    import uuid

    from utils.storage import migration as migration_module

    target_root = Path("T")
    staged = migration_module._transaction_path(target_root, uuid.uuid4().hex) / "stage"
    overhead = len(str(staged)) - len(str(target_root))
    assert overhead <= 32, staged


def test_staging_failure_removes_partial_transaction(monkeypatch, tmp_path):
    from utils.storage import migration as migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True, exist_ok=True)
    (source_root / "config" / "characters.json").write_text("{}", encoding="utf-8")
    pending = create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    transaction_root = migration_module._transaction_path(target_root, pending["txid"])

    def fail_mid_copy(_source_entry, staged_entry):
        staged_entry.mkdir(parents=True)
        (staged_entry / "partial.tmp").write_text("partial", encoding="utf-8")
        raise OSError("fixture staging failure")

    monkeypatch.setattr(migration_module, "_copy_runtime_entry", fail_mid_copy)
    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is False
    assert result["error_code"] == "storage_migration_unexpected"
    assert not transaction_root.exists()


@pytest.mark.unit
def test_run_pending_storage_migration_commits_policy_and_copies_runtime_entries(tmp_path):
    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"

    theater_files = ["numeric_v2/packages/story.json", "numeric_v2/sessions/session.json",
                     "numeric_v2/end_receipts/receipt.json", "numeric_v2/public_archives/archive.json",
                     "workshop/projects/author.json", "numeric_v2/forget_transactions/pending.json"]
    for relative in theater_files:
        path = source_root / "theater" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(relative, encoding="utf-8")

    (source_root / "config").mkdir(parents=True, exist_ok=True)
    (source_root / "memory" / "A").mkdir(parents=True, exist_ok=True)
    (source_root / "card_faces").mkdir(parents=True, exist_ok=True)
    (source_root / "avatar_tools" / "local-12345678-1234-4123-8123-123456789abc").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text('{"current":"A"}', encoding="utf-8")
    plugin_models = '{"schema_version":1,"slots":{"slot_a":{"api_key":"test-only"}},"bindings":{}}'
    (source_root / "config" / "plugin_models.json").write_text(plugin_models, encoding="utf-8")
    (source_root / "memory" / "A" / "recent.json").write_text('[{"role":"user","content":"hi"}]', encoding="utf-8")
    (source_root / "card_faces" / "YUI.png").write_bytes(b"fake-png")
    (source_root / "card_faces" / "YUI.json").write_text('{"origin":"self"}', encoding="utf-8")
    (source_root / "avatar_tools" / "local-12345678-1234-4123-8123-123456789abc" / "record.json").write_text(
        '{"recordVersion":2}',
        encoding="utf-8",
    )

    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )

    result = run_pending_storage_migration(config_manager)

    assert result["attempted"] is True
    assert result["completed"] is True
    assert result["payload"]["status"] == STORAGE_MIGRATION_STATUS_COMPLETED
    assert result["payload"]["retained_source_root"] == str(source_root.resolve())
    assert result["payload"]["retained_source_mode"] == "manual_retention"
    for relative in theater_files:
        assert (target_root / "theater" / relative).read_text(encoding="utf-8") == relative
        assert (source_root / "theater" / relative).read_text(encoding="utf-8") == relative
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == '{"current":"A"}'
    assert (target_root / "config" / "plugin_models.json").read_text(encoding="utf-8") == plugin_models
    assert (source_root / "config" / "plugin_models.json").read_text(encoding="utf-8") == plugin_models
    assert (target_root / "memory" / "A" / "recent.json").read_text(encoding="utf-8") == '[{"role":"user","content":"hi"}]'
    assert (target_root / "card_faces" / "YUI.png").read_bytes() == b"fake-png"
    assert (target_root / "card_faces" / "YUI.json").read_text(encoding="utf-8") == '{"origin":"self"}'
    assert (
        target_root
        / "avatar_tools"
        / "local-12345678-1234-4123-8123-123456789abc"
        / "record.json"
    ).read_text(encoding="utf-8") == '{"recordVersion":2}'

    policy_payload = load_storage_policy(config_manager, anchor_root=tmp_path / "anchor-base" / "N.E.K.O")
    assert policy_payload["selected_root"] == str(target_root.resolve())

    root_state = config_manager.load_root_state()
    assert root_state["current_root"] == str(target_root.resolve())
    assert root_state["last_known_good_root"] == str(target_root.resolve())
    assert root_state["last_migration_result"].startswith("completed:")
    assert root_state["legacy_cleanup_pending"] is True


@pytest.mark.unit
def test_storage_migration_copies_complete_tree_with_digest_proof(tmp_path):
    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    _write_memory_tree(source_root)

    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is True
    proof = result["payload"]["copied_entries"]["memory"]
    assert proof["source_manifest"] == proof["target_manifest"]
    assert proof["source_manifest"]["manifest_digest"]
    assert proof["source_manifest"]["file_count"] == 3
    assert (target_root / "memory" / "Alice" / "recent.json").read_text(
        encoding="utf-8"
    ) == "source"
    assert (target_root / "memory" / "Alice" / "facts" / "facts.json").is_file()
    assert (
        target_root / "memory" / ".staging" / "job-1" / "state.json"
    ).read_text(encoding="utf-8") == "source"
    assert (target_root / "memory" / "empty-dir").is_dir()
    assert not (target_root / ".smtx").exists()


@pytest.mark.unit
def test_existing_target_content_does_not_skip_missing_source_entry(tmp_path):
    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    _write_memory_tree(source_root)
    (target_root / "config").mkdir(parents=True)
    (target_root / "config" / "existing.json").write_text("{}", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="legacy",
    )

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is True
    assert (target_root / "config" / "existing.json").is_file()
    assert (target_root / "memory" / "Alice" / "recent.json").is_file()
    assert "memory" in result["payload"]["copied_entries"]


@pytest.mark.unit
def test_storage_migration_manifest_detects_equal_size_content_changes(tmp_path):
    from utils.storage_migration import _snapshot_path

    left = tmp_path / "left"
    right = tmp_path / "right"
    left.mkdir()
    right.mkdir()
    (left / "same.bin").write_bytes(b"AAAA")
    (right / "same.bin").write_bytes(b"BBBB")

    left_manifest = _snapshot_path(left)
    right_manifest = _snapshot_path(right)

    assert left_manifest["file_count"] == right_manifest["file_count"] == 1
    assert left_manifest["total_bytes"] == right_manifest["total_bytes"] == 4
    assert left_manifest["manifest_digest"] != right_manifest["manifest_digest"]


@pytest.mark.unit
def test_storage_migration_rejects_nested_links_without_following(tmp_path):
    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    external = tmp_path / "external"
    external.mkdir()
    (external / "sentinel.txt").write_text("keep", encoding="utf-8")
    (source_root / "memory").mkdir(parents=True)
    try:
        os.symlink(external, source_root / "memory" / "linked", target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"symlink creation is unavailable: {exc}")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is False
    assert result["error_code"] == "path_link_unsupported"
    assert (external / "sentinel.txt").read_text(encoding="utf-8") == "keep"
    assert not (target_root / "memory").exists()


@pytest.mark.unit
def test_migration_requires_confirmation_when_target_only_contains_theater(tmp_path):
    from utils.cloudsave_runtime import runtime_root_has_user_content
    config = _make_config_manager(tmp_path)
    config.app_docs_dir.mkdir(parents=True)
    target = tmp_path / "target" / "N.E.K.O"
    saved = target / "theater" / "numeric_v2" / "sessions" / "existing.json"
    saved.parent.mkdir(parents=True)
    saved.write_text('{"existing": true}', encoding="utf-8")
    assert runtime_root_has_user_content(target, config_manager=config)
    create_pending_storage_migration(config, source_root=config.app_docs_dir, target_root=target, selection_source="custom")
    result = run_pending_storage_migration(config)
    assert result["error_code"] == "target_confirmation_required"
    assert saved.read_text(encoding="utf-8") == '{"existing": true}'


@pytest.mark.unit
def test_run_pending_storage_migration_requires_confirmation_for_existing_target_content(tmp_path):
    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"

    (source_root / "config").mkdir(parents=True, exist_ok=True)
    (source_root / "config" / "characters.json").write_text('{"current":"A"}', encoding="utf-8")
    (target_root / "config").mkdir(parents=True, exist_ok=True)
    (target_root / "config" / "characters.json").write_text('{"existing":"B"}', encoding="utf-8")
    (target_root / "notes.txt").write_text("keep me", encoding="utf-8")

    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="custom",
    )

    missing_confirmation_result = run_pending_storage_migration(config_manager)

    assert missing_confirmation_result["completed"] is False
    assert missing_confirmation_result["error_code"] == "target_confirmation_required"
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == '{"existing":"B"}'

    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="custom",
        confirmed_existing_target_content=True,
    )

    confirmed_result = run_pending_storage_migration(config_manager)

    assert confirmed_result["completed"] is True
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == '{"current":"A"}'
    assert (target_root / "notes.txt").read_text(encoding="utf-8") == "keep me"


@pytest.mark.unit
@pytest.mark.parametrize("confirmed", [False, True])
@pytest.mark.parametrize("arrival", ["staged", "published"])
@pytest.mark.parametrize("writer", [False, True], ids=["reader", "writer"])
def test_recheck_target_work_before_switch(tmp_path, monkeypatch, arrival, confirmed, writer):
    from utils import storage_migration as migration
    from utils.storage_policy import save_storage_policy

    manager = _make_config_manager(tmp_path)
    source = manager.app_docs_dir
    target = tmp_path / "target" / "N.E.K.O"
    config = Path("config/characters.json")
    current = b'{"current":"A"}'
    (source / config).parent.mkdir(parents=True)
    (source / config).write_bytes(current)
    save_storage_policy(manager, selected_root=source, selection_source="custom")
    create_pending_storage_migration(
        manager, source_root=source, target_root=target, selection_source="custom",
        confirmed_existing_target_content=confirmed,
    )

    # The target is empty at preflight. A sync adds work only after the
    # ordinary config has been staged or has just gone live.
    if not writer:
        reader = tuple(name for name in migration.MIGRATED_RUNTIME_ENTRY_NAMES if name != "companion/hobbies")
        monkeypatch.setattr(migration, "MIGRATED_RUNTIME_ENTRY_NAMES", reader)
    book = target / "companion/hobbies/book.sqlite3"
    hook = "_copy_and_verify_entry" if arrival == "staged" else "_publish_without_overwrite"
    original = getattr(migration, hook)

    def sync_after_config(entry, destination, **kwargs):
        result = original(entry, destination, **kwargs)
        if destination.name == "config":
            book.parent.mkdir(parents=True)
            book.write_bytes(b"arrived")
        return result

    monkeypatch.setattr(migration, hook, sync_after_config)
    result = run_pending_storage_migration(manager)
    assert (source / config).read_bytes() == current
    assert book.read_bytes() == b"arrived"
    # A writer can replace work, so confirmation of an empty workbench
    # cannot cover an independent arrival. The reader never publishes work.
    accepted = confirmed and not writer
    assert Path(load_storage_policy(manager)["selected_root"]) == (target if accepted else source)
    if accepted:
        assert result["completed"] and (target / config).read_bytes() == current
    else:
        assert result["error_code"] == "target_confirmation_required"
        assert not (target / "config").exists()


@pytest.mark.unit
@pytest.mark.parametrize("change", ["filled", "replaced"])
def test_reused_work_must_still_be_the_one_seen_before_staging(tmp_path, monkeypatch, change):
    from utils import storage_migration as migration
    from utils.storage_policy import save_storage_policy

    manager = _make_config_manager(tmp_path)
    source = manager.app_docs_dir
    target = tmp_path / "target" / "N.E.K.O"
    config = Path("config/characters.json")
    (source / config).parent.mkdir(parents=True)
    (source / config).write_bytes(b'{"current":"A"}')
    # Existing content makes this a reusable legacy target even with an
    # empty workbench. A different directory may have byte-identical work.
    (target / "memory").mkdir(parents=True)
    (target / "memory/recent.json").write_bytes(b"{}")
    book = target / "companion/hobbies/book.sqlite3"
    book.parent.mkdir(parents=True)
    if change == "replaced":
        book.write_bytes(b"B")
    save_storage_policy(manager, selected_root=source, selection_source="current")
    create_pending_storage_migration(
        manager, source_root=source, target_root=target, selection_source="legacy",
        confirmed_existing_target_content=change == "replaced",
    )
    copy = migration._copy_and_verify_entry

    def change_during_staging(entry, destination, **kwargs):
        result = copy(entry, destination, **kwargs)
        if destination.name == "config":
            if change == "replaced":
                book.parent.rename(tmp_path / "saved")
                book.parent.mkdir()
            book.write_bytes(b"B")
        return result

    monkeypatch.setattr(migration, "_copy_and_verify_entry", change_during_staging)
    result = run_pending_storage_migration(manager)
    assert result["error_code"] == "target_changed_during_migration"
    assert Path(load_storage_policy(manager)["selected_root"]) == source
    assert not (target / config).exists()
    assert book.read_bytes() == b"B"
    if change == "replaced":
        assert (tmp_path / "saved" / book.name).read_bytes() == b"B"


@pytest.mark.unit
def test_run_pending_storage_migration_rejects_nested_source_and_target_paths(tmp_path):
    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = source_root / "nested-target" / "N.E.K.O"

    (source_root / "config").mkdir(parents=True, exist_ok=True)
    (source_root / "config" / "characters.json").write_text('{"current":"A"}', encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )

    result = run_pending_storage_migration(config_manager)

    assert result["attempted"] is True
    assert result["completed"] is False
    assert result["error_code"] == "paths_nested"
    assert result["payload"]["status"] == STORAGE_MIGRATION_STATUS_FAILED


@pytest.mark.unit
def test_run_pending_storage_migration_marks_cleanup_pending_only_for_non_anchor_retained_root(tmp_path):
    config_manager = _make_config_manager(tmp_path)
    source_root = tmp_path / "legacy-runtime" / "N.E.K.O"
    target_root = tmp_path / "target-selected" / "N.E.K.O"

    (source_root / "config").mkdir(parents=True, exist_ok=True)
    (source_root / "config" / "characters.json").write_text('{"current":"A"}', encoding="utf-8")

    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is True
    root_state = config_manager.load_root_state()
    assert root_state["legacy_cleanup_pending"] is True


@pytest.mark.unit
def test_run_pending_storage_migration_marks_cleanup_pending_when_anchor_root_retains_runtime_entries(tmp_path):
    config_manager = _make_anchor_root_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"

    (source_root / "config").mkdir(parents=True, exist_ok=True)
    (source_root / "config" / "characters.json").write_text('{"current":"A"}', encoding="utf-8")

    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is True
    root_state = config_manager.load_root_state()
    assert root_state["legacy_cleanup_pending"] is True


@pytest.mark.unit
def test_run_pending_storage_migration_marks_failure_and_recovers_to_source_root(tmp_path, monkeypatch):
    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"

    (source_root / "config").mkdir(parents=True, exist_ok=True)
    (source_root / "config" / "characters.json").write_text('{"current":"A"}', encoding="utf-8")

    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )

    def _boom(*args, **kwargs):
        raise StorageMigrationError("copy_failed", "simulated copy failure")

    monkeypatch.setattr("utils.storage_migration._copy_runtime_entry", _boom)

    result = run_pending_storage_migration(config_manager)

    assert result["attempted"] is True
    assert result["completed"] is False
    assert result["error_code"] == "copy_failed"
    assert result["payload"]["status"] == STORAGE_MIGRATION_STATUS_FAILED

    policy_payload = load_storage_policy(config_manager, anchor_root=tmp_path / "anchor-base" / "N.E.K.O")
    assert policy_payload["selected_root"] == str(source_root.resolve())
    assert policy_payload["selection_source"] == "recovered"

    root_state = config_manager.load_root_state()
    assert root_state["mode"] == "deferred_init"
    assert root_state["current_root"] == str(source_root.resolve())
    assert root_state["last_migration_result"] == "failed:copy_failed"


@pytest.mark.unit
def test_interrupted_publish_restores_existing_target_before_retry(tmp_path, monkeypatch):
    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("new", encoding="utf-8")
    (target_root / "config").mkdir(parents=True)
    (target_root / "config" / "characters.json").write_text("healthy", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="custom",
        confirmed_existing_target_content=True,
    )
    original_publish = storage_migration_module._publish_without_overwrite

    def _crash_after_publish(staged, target, **kwargs):
        original_publish(staged, target, **kwargs)
        if Path(staged).name == "config":
            raise KeyboardInterrupt("simulated process loss")

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _crash_after_publish)
    with pytest.raises(KeyboardInterrupt, match="simulated process loss"):
        run_pending_storage_migration(config_manager)
    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", original_publish)

    def _stop_after_recovery(*_args, **_kwargs):
        raise StorageMigrationError("stop_after_recovery", "inspect restored target")

    monkeypatch.setattr(storage_migration_module, "_copy_runtime_entry", _stop_after_recovery)
    retry = run_pending_storage_migration(config_manager)

    assert retry["completed"] is False
    assert retry["error_code"] == "stop_after_recovery"
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "healthy"


@pytest.mark.unit
def test_committed_policy_recovers_missing_completion_checkpoint(tmp_path, monkeypatch):
    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("new", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    original_persist = storage_migration_module._persist_migration_payload
    failed_once = False

    def _fail_completed_checkpoint(*args, **kwargs):
        nonlocal failed_once
        if kwargs.get("status") == STORAGE_MIGRATION_STATUS_COMPLETED and not failed_once:
            failed_once = True
            raise OSError("simulated checkpoint loss")
        return original_persist(*args, **kwargs)

    monkeypatch.setattr(
        storage_migration_module,
        "_persist_migration_payload",
        _fail_completed_checkpoint,
    )
    first = run_pending_storage_migration(config_manager)

    assert first["completed"] is False
    assert first["error_code"] == "migration_commit_pending"
    assert load_storage_policy(config_manager)["selected_root"] == str(target_root.resolve())
    assert load_storage_migration(config_manager)["status"] == "committing"

    # The committed target already matches the checkpoint evidence, so the
    # retry only finishes the checkpoint: it must not roll back and copy again.
    def _no_second_copy(*_args, **_kwargs):
        raise AssertionError("committed migration was copied again")

    monkeypatch.setattr(storage_migration_module, "_copy_runtime_entry", _no_second_copy)
    second = run_pending_storage_migration(config_manager)
    assert second["completed"] is True
    assert second["payload"]["status"] == STORAGE_MIGRATION_STATUS_COMPLETED
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "new"


@pytest.mark.unit
def test_run_pending_storage_migration_failure_uses_payload_source_before_normalization(tmp_path, monkeypatch):
    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = tmp_path / "external-source" / "N.E.K.O"
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    payload = load_storage_migration(config_manager, anchor_root=tmp_path / "anchor-base" / "N.E.K.O")
    persisted_source_root = payload["source_root"]
    original_normalize_runtime_root = storage_migration_module.normalize_runtime_root

    def fail_for_payload_source(value):
        if str(value) == persisted_source_root:
            raise ValueError("simulated source path normalization failure")
        return original_normalize_runtime_root(value)

    monkeypatch.setattr(storage_migration_module, "normalize_runtime_root", fail_for_payload_source)

    result = run_pending_storage_migration(config_manager)

    assert result["attempted"] is True
    assert result["completed"] is False
    assert result["error_code"] == "storage_migration_unexpected"
    assert result["payload"]["status"] == STORAGE_MIGRATION_STATUS_FAILED
    assert result["payload"]["backup_root"] == persisted_source_root

    root_state = config_manager.load_root_state()
    assert root_state["mode"] == "deferred_init"
    assert root_state["current_root"] == persisted_source_root
    assert root_state["last_known_good_root"] == persisted_source_root
    assert root_state["last_migration_source"] == persisted_source_root
    assert root_state["last_migration_backup"] == persisted_source_root


def _overwrite_migration(tmp_path: Path):
    """Source config ``new`` over an existing target config ``healthy``."""
    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("new", encoding="utf-8")
    (target_root / "config").mkdir(parents=True)
    (target_root / "config" / "characters.json").write_text("healthy", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="custom",
        confirmed_existing_target_content=True,
    )
    return config_manager, source_root, target_root


def _fail_committing_checkpoint(monkeypatch, storage_migration_module):
    original_persist = storage_migration_module._persist_migration_payload

    def _persist(*args, **kwargs):
        if kwargs.get("status") == "committing":
            raise OSError("simulated checkpoint write failure")
        return original_persist(*args, **kwargs)

    monkeypatch.setattr(storage_migration_module, "_persist_migration_payload", _persist)


def _stop_after_recovery(monkeypatch, storage_migration_module):
    def _stop(*_args, **_kwargs):
        raise StorageMigrationError("stop_after_recovery", "inspect restored target")

    monkeypatch.setattr(storage_migration_module, "_copy_runtime_entry", _stop)


@pytest.mark.unit
def test_failed_committing_checkpoint_rolls_the_publish_back(tmp_path, monkeypatch):
    from utils import storage_migration as storage_migration_module

    config_manager, _source_root, target_root = _overwrite_migration(tmp_path)
    _fail_committing_checkpoint(monkeypatch, storage_migration_module)

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is False
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "healthy"
    # No original target entry is left behind in a transaction backup.
    assert not (target_root / ".smtx").exists()


@pytest.mark.unit
def test_failed_rollback_stays_retryable_and_keeps_the_backup(tmp_path, monkeypatch):
    from utils import storage_migration as storage_migration_module

    config_manager, _source_root, target_root = _overwrite_migration(tmp_path)
    _fail_committing_checkpoint(monkeypatch, storage_migration_module)
    original_replace = storage_migration_module.os.replace

    def _replace(source, target):
        if Path(source).parent.name == "backup":
            raise OSError("simulated locked file during rollback")
        return original_replace(source, target)

    monkeypatch.setattr(storage_migration_module.os, "replace", _replace)
    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is False
    assert result["error_code"] == "migration_rollback_required"
    assert result["payload"]["status"] == "rollback_required"
    assert is_storage_migration_pending(load_storage_migration(config_manager))
    backups = list((target_root / ".smtx").glob("*/backup/config/characters.json"))
    assert [path.read_text(encoding="utf-8") for path in backups] == ["healthy"]

    monkeypatch.undo()
    _stop_after_recovery(monkeypatch, storage_migration_module)
    retry = run_pending_storage_migration(config_manager)

    assert retry["error_code"] == "stop_after_recovery"
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "healthy"


@pytest.mark.unit
def test_rollback_interrupted_after_restoring_resumes(tmp_path, monkeypatch):
    from utils import storage_migration as storage_migration_module

    config_manager, _source_root, target_root = _overwrite_migration(tmp_path)
    original_replace = storage_migration_module.os.replace
    original_persist = storage_migration_module._persist_migration_payload

    def _crash_once_published(*args, **kwargs):
        # Every entry is recorded as published by the time COMMITTING is written.
        if kwargs.get("status") == "committing":
            raise KeyboardInterrupt("simulated process loss after publish")
        return original_persist(*args, **kwargs)

    monkeypatch.setattr(
        storage_migration_module, "_persist_migration_payload", _crash_once_published
    )
    with pytest.raises(KeyboardInterrupt):
        run_pending_storage_migration(config_manager)
    assert load_storage_migration(config_manager)["published_entries"] == ["config"]
    monkeypatch.setattr(storage_migration_module, "_persist_migration_payload", original_persist)

    def _crash_after_restore(source, target):
        original_replace(source, target)
        if Path(source).parent.name == "backup":
            raise KeyboardInterrupt("simulated process loss during rollback")

    monkeypatch.setattr(storage_migration_module.os, "replace", _crash_after_restore)
    with pytest.raises(KeyboardInterrupt):
        run_pending_storage_migration(config_manager)
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "healthy"

    monkeypatch.setattr(storage_migration_module.os, "replace", original_replace)
    _stop_after_recovery(monkeypatch, storage_migration_module)
    retry = run_pending_storage_migration(config_manager)

    # The restored entry is recognised instead of reported as a lost backup.
    assert retry["error_code"] == "stop_after_recovery"
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "healthy"


@pytest.mark.unit
def test_committed_target_written_since_is_never_rolled_back(tmp_path, monkeypatch):
    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("new", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    original_persist = storage_migration_module._persist_migration_payload
    failed_once = False

    def _fail_completed_checkpoint(*args, **kwargs):
        nonlocal failed_once
        if kwargs.get("status") == STORAGE_MIGRATION_STATUS_COMPLETED and not failed_once:
            failed_once = True
            raise OSError("simulated checkpoint loss")
        return original_persist(*args, **kwargs)

    monkeypatch.setattr(
        storage_migration_module,
        "_persist_migration_payload",
        _fail_completed_checkpoint,
    )
    first = run_pending_storage_migration(config_manager)
    assert first["error_code"] == "migration_commit_pending"

    # The launcher starts services on the committed target regardless.
    (target_root / "config" / "characters.json").write_text("edited", encoding="utf-8")
    (target_root / "config" / "written_by_service.json").write_text("{}", encoding="utf-8")

    second = run_pending_storage_migration(config_manager)

    assert second["completed"] is True
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "edited"
    assert (target_root / "config" / "written_by_service.json").is_file()


@pytest.mark.unit
def test_torn_config_copy_fails_staging_verification(tmp_path, monkeypatch):
    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("complete", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    original_copy = storage_migration_module._copy_runtime_entry

    def _torn_copy(source_path, target_path, **kwargs):
        original_copy(source_path, target_path, **kwargs)
        if Path(target_path).name == "config":
            # The source changed between its manifest and the copy.
            (Path(target_path) / "characters.json").write_text("torn", encoding="utf-8")

    monkeypatch.setattr(storage_migration_module, "_copy_runtime_entry", _torn_copy)
    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is False
    assert result["error_code"] == "verification_failed"
    assert not (target_root / "config").exists()


@pytest.mark.unit
def test_storage_migration_keeps_directory_metadata(tmp_path):
    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    private_dir = source_root / "memory" / "private"
    private_dir.mkdir(parents=True)
    (private_dir / "notes.json").write_text("{}", encoding="utf-8")
    old_time = 1_000_000_000
    os.utime(private_dir, (old_time, old_time))
    os.utime(source_root / "memory", (old_time, old_time))
    if os.name == "posix":
        private_dir.chmod(0o700)
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )

    assert run_pending_storage_migration(config_manager)["completed"] is True

    copied_private = target_root / "memory" / "private"
    assert int(copied_private.stat().st_mtime) == old_time
    assert int((target_root / "memory").stat().st_mtime) == old_time
    if os.name == "posix":
        assert copied_private.stat().st_mode & 0o777 == 0o700


@pytest.mark.unit
def test_storage_migration_refuses_a_linked_transaction_directory(tmp_path):
    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("new", encoding="utf-8")
    external = tmp_path / "external"
    external.mkdir()
    target_root.mkdir(parents=True)
    try:
        os.symlink(external, target_root / ".smtx", target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"symlink creation is unavailable: {exc}")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is False
    assert result["error_code"] == "path_link_unsupported"
    assert list(external.iterdir()) == []
    assert not (target_root / "config").exists()


@pytest.mark.unit
def test_target_entry_appearing_after_staging_is_left_alone(tmp_path, monkeypatch):
    """Staging found no target config; one appears before publish. It was
    never confirmed for replacing, so the migration stops without moving it
    into the backup or publishing over it."""
    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("new", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    original_persist = storage_migration_module._persist_migration_payload

    def _persist(*args, **kwargs):
        if kwargs.get("status") == "verifying":
            (target_root / "config").mkdir(parents=True, exist_ok=True)
            (target_root / "config" / "late.json").write_text("late", encoding="utf-8")
        return original_persist(*args, **kwargs)

    monkeypatch.setattr(storage_migration_module, "_persist_migration_payload", _persist)

    result = run_pending_storage_migration(config_manager)

    assert result["error_code"] == "target_changed_during_migration"
    assert (target_root / "config" / "late.json").read_text(encoding="utf-8") == "late"
    assert not (target_root / "config" / "characters.json").exists()


@pytest.mark.unit
def test_v1_commit_pending_checkpoint_stays_classified_as_legacy(tmp_path, monkeypatch):
    from utils import storage_migration as storage_migration_module
    from utils.storage_migration import is_legacy_unproven_checkpoint

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("new", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    original_persist = storage_migration_module._persist_migration_payload

    def _fail_completed_checkpoint(*args, **kwargs):
        if kwargs.get("status") == STORAGE_MIGRATION_STATUS_COMPLETED:
            raise OSError("simulated checkpoint loss")
        return original_persist(*args, **kwargs)

    monkeypatch.setattr(
        storage_migration_module, "_persist_migration_payload", _fail_completed_checkpoint
    )
    assert run_pending_storage_migration(config_manager)["error_code"] == "migration_commit_pending"
    monkeypatch.setattr(storage_migration_module, "_persist_migration_payload", original_persist)

    # Rewrite it as the COMMITTING checkpoint a v1 build left behind.
    v1_payload = dict(load_storage_migration(config_manager))
    v1_payload["version"] = 1
    for key in (
        "copied_entries",
        "published_entries",
        "original_target_entries",
        "publishing_entry",
        "publishing_target_existed",
        "restoring_entries",
    ):
        v1_payload.pop(key, None)
    save_storage_migration(config_manager, v1_payload)

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is True
    assert result["payload"]["version"] == 1
    assert is_legacy_unproven_checkpoint(result["payload"])


@pytest.mark.unit
def test_leftover_completed_transaction_is_removed_on_next_launch(tmp_path, monkeypatch):
    from utils import storage_migration as storage_migration_module

    config_manager, _source_root, target_root = _overwrite_migration(tmp_path)
    original_remove = storage_migration_module._remove_transaction

    def _locked(_transaction_root):
        raise OSError("simulated locked backup file")

    monkeypatch.setattr(storage_migration_module, "_remove_transaction", _locked)
    assert run_pending_storage_migration(config_manager)["completed"] is True
    assert list((target_root / ".smtx").glob("*/backup/config/characters.json"))

    monkeypatch.setattr(storage_migration_module, "_remove_transaction", original_remove)
    later = run_pending_storage_migration(config_manager)

    assert later["attempted"] is False
    assert not (target_root / ".smtx").exists()


@pytest.mark.unit
def test_unreadable_policy_during_committing_is_not_rolled_back(tmp_path, monkeypatch):
    from utils import storage_migration as storage_migration_module
    from utils.storage_policy import get_storage_policy_path

    config_manager, _source_root, target_root = _overwrite_migration(tmp_path)

    def _lost_during_policy_commit(*_args, **_kwargs):
        raise KeyboardInterrupt("simulated process loss while committing the policy")

    monkeypatch.setattr(storage_migration_module, "save_storage_policy", _lost_during_policy_commit)
    with pytest.raises(KeyboardInterrupt):
        run_pending_storage_migration(config_manager)
    monkeypatch.undo()
    assert load_storage_migration(config_manager)["status"] == "committing"

    policy_path = get_storage_policy_path(config_manager)
    policy_path.parent.mkdir(parents=True, exist_ok=True)
    policy_path.write_text("{not json", encoding="utf-8")

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is False
    assert result["error_code"] == "migration_commit_ambiguous"
    assert result["payload"]["status"] == "committing"
    # Nothing was rolled back while the policy could not be read.
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "new"
    backups = list((target_root / ".smtx").glob("*/backup/config/characters.json"))
    assert [path.read_text(encoding="utf-8") for path in backups] == ["healthy"]


@pytest.mark.unit
def test_malformed_transaction_id_never_reaches_the_filesystem(tmp_path):
    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("new", encoding="utf-8")
    target_root.mkdir(parents=True)
    victim = target_root.parent / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("keep", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    payload = dict(load_storage_migration(config_manager))
    payload["txid"] = "../../victim"
    save_storage_migration(config_manager, payload)

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is False
    assert result["error_code"] == "transaction_id_invalid"
    assert (victim / "keep.txt").read_text(encoding="utf-8") == "keep"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("attributes", "reparse_tag", "is_link"),
    (
        # OneDrive Files On-Demand placeholder: reparse attribute, lstat
        # traverses it so no tag is reported.
        (0x400 | 0x20, 0, False),
        # App execution alias (IO_REPARSE_TAG_APPEXECLINK) as lstat reports it.
        (0x420, 0x8000001B, False),
        # Dedup file (IO_REPARSE_TAG_DEDUP).
        (0x420, 0x80000013, False),
        # Junction (IO_REPARSE_TAG_MOUNT_POINT) and symlink: name surrogates.
        (0x410, 0xA0000003, True),
        (0x410, 0xA000000C, True),
        (0x20, 0, False),
    ),
)
def test_only_name_surrogate_reparse_points_count_as_links(attributes, reparse_tag, is_link):
    from types import SimpleNamespace

    from utils import storage_migration as storage_migration_module

    path_stat = SimpleNamespace(st_file_attributes=attributes, st_reparse_tag=reparse_tag)

    assert storage_migration_module._stat_is_reparse(path_stat) is is_link


@pytest.mark.unit
@pytest.mark.skipif(os.name != "nt", reason="junctions are Windows-only")
def test_storage_migration_rejects_a_real_junction(tmp_path):
    import subprocess

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    external = tmp_path / "external"
    external.mkdir()
    (external / "sentinel.txt").write_text("keep", encoding="utf-8")
    (source_root / "memory").mkdir(parents=True)
    created = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(source_root / "memory" / "linked"), str(external)],
        capture_output=True,
        text=True,
    )
    if created.returncode != 0:
        pytest.skip(f"junction creation is unavailable: {created.stderr}")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is False
    assert result["error_code"] == "path_link_unsupported"
    assert (external / "sentinel.txt").read_text(encoding="utf-8") == "keep"
    assert not (target_root / "memory").exists()


@pytest.mark.unit
@pytest.mark.skipif(os.name != "posix", reason="directory write bits only gate rename/removal on POSIX")
def test_storage_migration_publishes_a_read_only_directory(tmp_path):
    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    read_only_dir = source_root / "memory" / "frozen"
    read_only_dir.mkdir(parents=True)
    (read_only_dir / "notes.json").write_text("{}", encoding="utf-8")
    read_only_dir.chmod(0o555)
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    try:
        result = run_pending_storage_migration(config_manager)
    finally:
        read_only_dir.chmod(0o755)

    assert result["completed"] is True, result
    copied = target_root / "memory" / "frozen"
    try:
        assert (copied / "notes.json").is_file()
        # Write access was only borrowed for the move; the source mode is back.
        assert copied.stat().st_mode & 0o777 == 0o555
        assert not (target_root / ".smtx").exists()
    finally:
        copied.chmod(0o755)


@pytest.mark.unit
def test_completed_overwrite_removes_a_read_only_backup(tmp_path):
    """The overwritten target goes to the transaction backup; a read-only file
    in it (Windows) must not leave that whole copy behind under .smtx."""
    import stat

    config_manager, _source_root, target_root = _overwrite_migration(tmp_path)
    locked = target_root / "config" / "locked.json"
    locked.write_text("old", encoding="utf-8")
    locked.chmod(stat.S_IREAD)

    try:
        result = run_pending_storage_migration(config_manager)
    finally:
        for leftover in (target_root / ".smtx").glob("*/backup/config/locked.json"):
            leftover.chmod(stat.S_IREAD | stat.S_IWRITE)

    assert result["completed"] is True, result
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "new"
    assert not (target_root / ".smtx").exists()


@pytest.mark.unit
def test_target_entry_appearing_at_publish_is_never_overwritten(tmp_path, monkeypatch):
    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("new", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    original_persist = storage_migration_module._persist_migration_payload

    def _persist(*args, **kwargs):
        result = original_persist(*args, **kwargs)
        if kwargs.get("publishing_entry") == "config" and kwargs.get("publishing_target_existed") is False:
            # Another process creates the entry between the check and publish.
            (target_root / "config").mkdir(parents=True, exist_ok=True)
            (target_root / "config" / "late.json").write_text("late", encoding="utf-8")
        return result

    monkeypatch.setattr(storage_migration_module, "_persist_migration_payload", _persist)
    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is False
    assert result["error_code"] == "target_changed_during_migration"
    assert (target_root / "config" / "late.json").read_text(encoding="utf-8") == "late"
    assert not (target_root / "config" / "characters.json").exists()
    assert not (target_root / ".smtx").exists()


@pytest.mark.unit
def test_reused_target_emptied_during_staging_is_not_committed(tmp_path, monkeypatch):
    import shutil

    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("source", encoding="utf-8")
    _write_memory_tree(source_root)
    (target_root / "config").mkdir(parents=True)
    (target_root / "config" / "characters.json").write_text("target", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="legacy",
    )
    original_copy = storage_migration_module._copy_runtime_entry

    def _copy_then_lose_target(source_path, target_path, **kwargs):
        original_copy(source_path, target_path, **kwargs)
        if Path(target_path).name == "memory":
            # The target's own config -- skipped by staging -- disappears.
            shutil.rmtree(target_root / "config")

    monkeypatch.setattr(storage_migration_module, "_copy_runtime_entry", _copy_then_lose_target)
    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is False
    # The reused entry itself is checked now, so the more specific code wins
    # over the whole-root "no runtime data left" check; nothing is published.
    assert result["error_code"] == "target_changed_during_migration"
    assert not (target_root / "memory").exists()


@pytest.mark.unit
def test_committed_migration_finishes_without_the_retained_source(tmp_path, monkeypatch):
    import shutil

    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("new", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    original_persist = storage_migration_module._persist_migration_payload

    def _fail_completed_checkpoint(*args, **kwargs):
        if kwargs.get("status") == STORAGE_MIGRATION_STATUS_COMPLETED:
            raise OSError("simulated checkpoint loss")
        return original_persist(*args, **kwargs)

    monkeypatch.setattr(storage_migration_module, "_persist_migration_payload", _fail_completed_checkpoint)
    assert run_pending_storage_migration(config_manager)["error_code"] == "migration_commit_pending"
    monkeypatch.setattr(storage_migration_module, "_persist_migration_payload", original_persist)
    # The retained source is deleted (or its drive unplugged) before relaunch.
    shutil.rmtree(source_root)

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is True, result
    assert load_storage_policy(config_manager)["selected_root"] == str(target_root.resolve())
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "new"


@pytest.mark.unit
def test_interrupted_publish_is_kept_while_the_source_is_missing(tmp_path, monkeypatch):
    """Without the source, the published and staged copies may be the only
    ones left: keep everything and roll back once the source is back."""
    import shutil

    from utils import storage_migration as storage_migration_module

    config_manager, source_root, target_root = _overwrite_migration(tmp_path)
    original_publish = storage_migration_module._publish_without_overwrite

    def _crash_after_publish(staged, target, **kwargs):
        original_publish(staged, target, **kwargs)
        raise KeyboardInterrupt("simulated process loss after publish")

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _crash_after_publish)
    with pytest.raises(KeyboardInterrupt):
        run_pending_storage_migration(config_manager)
    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", original_publish)
    parked_source = tmp_path / "parked-source"
    shutil.move(str(source_root), str(parked_source))

    result = run_pending_storage_migration(config_manager)

    assert result["error_code"] == "migration_source_missing"
    assert result["payload"]["status"] == "rollback_required"
    assert is_storage_migration_pending(load_storage_migration(config_manager))
    # Nothing was rolled back or removed.
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "new"
    backups = list((target_root / ".smtx").glob("*/backup/config/characters.json"))
    assert [path.read_text(encoding="utf-8") for path in backups] == ["healthy"]

    # Once the source is back, the next start rolls the publish back.
    shutil.move(str(parked_source), str(source_root))
    _stop_after_recovery(monkeypatch, storage_migration_module)
    retry = run_pending_storage_migration(config_manager)

    assert retry["error_code"] == "stop_after_recovery"
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "healthy"


@pytest.mark.unit
def test_read_only_retry_reraises_failures_that_are_not_removals(tmp_path):
    """rmtree also reports failed os.open/os.scandir calls; retrying those
    with a bare path raised TypeError instead of the real error."""
    from utils import storage_migration as storage_migration_module

    original = PermissionError(13, "cannot list directory")
    with pytest.raises(PermissionError, match="cannot list directory"):
        storage_migration_module._retry_after_clearing_read_only(
            os.open, str(tmp_path / "unlistable"), (PermissionError, original, None)
        )


@pytest.mark.unit
def test_interrupted_staging_is_kept_while_the_source_is_missing(tmp_path, monkeypatch):
    import shutil

    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("new", encoding="utf-8")
    _write_memory_tree(source_root)
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    original_copy = storage_migration_module._copy_runtime_entry

    def _crash_after_first_copy(source_path, target_path, **kwargs):
        original_copy(source_path, target_path, **kwargs)
        raise KeyboardInterrupt("simulated process loss while staging")

    monkeypatch.setattr(storage_migration_module, "_copy_runtime_entry", _crash_after_first_copy)
    with pytest.raises(KeyboardInterrupt):
        run_pending_storage_migration(config_manager)
    monkeypatch.setattr(storage_migration_module, "_copy_runtime_entry", original_copy)
    assert load_storage_migration(config_manager)["status"] == "copying"
    shutil.move(str(source_root), str(tmp_path / "parked-source"))

    result = run_pending_storage_migration(config_manager)

    assert result["error_code"] == "migration_source_missing"
    staged = list((target_root / ".smtx").glob("*/stage/*"))
    assert staged, "the staged copy must survive while the source is missing"


@pytest.mark.unit
def test_empty_target_directory_appearing_at_publish_is_kept(tmp_path, monkeypatch):
    """rename(2) would silently replace an empty directory on POSIX."""
    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("new", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    original_persist = storage_migration_module._persist_migration_payload

    def _persist(*args, **kwargs):
        result = original_persist(*args, **kwargs)
        if kwargs.get("publishing_entry") == "config" and kwargs.get("publishing_target_existed") is False:
            (target_root / "config").mkdir(parents=True, exist_ok=True)
            if os.name == "posix":
                (target_root / "config").chmod(0o700)
        return result

    monkeypatch.setattr(storage_migration_module, "_persist_migration_payload", _persist)
    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is False
    assert result["error_code"] == "target_changed_during_migration"
    assert (target_root / "config").is_dir()
    assert list((target_root / "config").iterdir()) == []
    if os.name == "posix":
        assert (target_root / "config").stat().st_mode & 0o777 == 0o700


@pytest.mark.unit
def test_interrupted_publish_is_kept_when_a_source_entry_is_gone(tmp_path, monkeypatch):
    """The source root itself (often the anchor root) survives; the user only
    deleted the entries that already showed up in the new directory."""
    import shutil

    from utils import storage_migration as storage_migration_module

    config_manager, source_root, target_root = _overwrite_migration(tmp_path)
    original_publish = storage_migration_module._publish_without_overwrite

    def _crash_after_publish(staged, target, **kwargs):
        original_publish(staged, target, **kwargs)
        raise KeyboardInterrupt("simulated process loss after publish")

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _crash_after_publish)
    with pytest.raises(KeyboardInterrupt):
        run_pending_storage_migration(config_manager)
    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", original_publish)
    parked_entry = tmp_path / "parked-config"
    shutil.move(str(source_root / "config"), str(parked_entry))
    assert source_root.is_dir()

    result = run_pending_storage_migration(config_manager)

    assert result["error_code"] == "migration_source_missing"
    assert "config" in result["error_message"]
    assert result["payload"]["status"] == "rollback_required"
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "new"
    backups = list((target_root / ".smtx").glob("*/backup/config/characters.json"))
    assert [path.read_text(encoding="utf-8") for path in backups] == ["healthy"]

    shutil.move(str(parked_entry), str(source_root / "config"))
    _stop_after_recovery(monkeypatch, storage_migration_module)
    retry = run_pending_storage_migration(config_manager)

    assert retry["error_code"] == "stop_after_recovery"
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "healthy"


@pytest.mark.unit
def test_staged_copy_is_kept_when_its_source_entry_is_gone(tmp_path, monkeypatch):
    """An entry that was only staged (never published) can still be the last copy."""
    import shutil

    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("new", encoding="utf-8")
    _write_memory_tree(source_root)
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    original_copy = storage_migration_module._copy_runtime_entry

    def _crash_after_first_copy(source_path, target_path, **kwargs):
        original_copy(source_path, target_path, **kwargs)
        raise KeyboardInterrupt("simulated process loss while staging")

    monkeypatch.setattr(storage_migration_module, "_copy_runtime_entry", _crash_after_first_copy)
    with pytest.raises(KeyboardInterrupt):
        run_pending_storage_migration(config_manager)
    monkeypatch.setattr(storage_migration_module, "_copy_runtime_entry", original_copy)
    staged = list((target_root / ".smtx").glob("*/stage/config/characters.json"))
    assert len(staged) == 1
    shutil.rmtree(source_root / "config")
    assert source_root.is_dir()

    result = run_pending_storage_migration(config_manager)

    assert result["error_code"] == "migration_source_missing"
    assert staged[0].read_text(encoding="utf-8") == "new"


@pytest.mark.unit
def test_accept_uses_the_resolved_custom_target_without_appending_app_name(tmp_path):
    from utils import storage_migration as migration

    manager, _, target = _overwrite_migration(tmp_path)
    # The chosen .../N.E.K.O symlink was resolved before the checkpoint was saved.
    actual = target.rename(tmp_path / "actual-data").resolve()
    checkpoint = load_storage_migration(manager)
    checkpoint.update(
        status="rollback_required", error_code="migration_publish_conflict",
        target_root=str(actual), selection_source="custom",
    )
    migration.save_storage_migration(manager, checkpoint)
    result = migration.accept_paused_migration_target(
        manager, anchor_root=manager.anchor_root, txid=checkpoint["txid"],
    )
    assert result["target_root"] == load_storage_policy(manager)["selected_root"] == str(actual)
    assert result["payload"]["retained_transaction_root"] == str(actual / ".smtx" / checkpoint["txid"][:12])
    assert not (actual / "N.E.K.O").exists()


@pytest.mark.unit
def test_accepted_target_recovers_after_interrupted_completion_and_keeps_backup(tmp_path, monkeypatch):
    from utils import storage_migration as migration

    manager, source, target = _overwrite_migration(tmp_path)
    checkpoint = load_storage_migration(manager)
    checkpoint.update(status="rollback_required", error_code="migration_publish_conflict")
    migration.save_storage_migration(manager, checkpoint)
    backup = target / ".smtx" / checkpoint["txid"][:12] / "backup" / "config" / "characters.json"
    backup.parent.mkdir(parents=True)
    backup.write_text("previous target", encoding="utf-8")
    persist = migration._persist_migration_payload

    def interrupt_completion(*args, **kwargs):
        if kwargs.get("status") == "completed":
            raise KeyboardInterrupt("interrupted after accepting the target policy")
        return persist(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(migration, "_persist_migration_payload", interrupt_completion)
        with pytest.raises(KeyboardInterrupt, match="accepting the target policy"):
            migration.accept_paused_migration_target(
                manager, anchor_root=manager.anchor_root, txid=checkpoint["txid"],
            )

    assert load_storage_migration(manager)["accepted_existing_target"] is True
    assert load_storage_policy(manager)["selected_root"] == str(target.resolve())
    assert manager.load_root_state()["mode"] == "maintenance_readonly"
    assert run_pending_storage_migration(manager)["completed"] is True
    assert manager.load_root_state()["mode"] == "normal"
    assert (target / "config" / "characters.json").read_text(encoding="utf-8") == "healthy"
    assert (source / "config" / "characters.json").read_text(encoding="utf-8") == "new"

    create_pending_storage_migration(
        manager,
        anchor_root=manager.anchor_root,
        source_root=target,
        target_root=tmp_path / "later-target" / "N.E.K.O",
        selection_source="custom",
    )
    migration.remove_remembered_transaction_leftovers(manager, anchor_root=manager.anchor_root)
    assert backup.read_text(encoding="utf-8") == "previous target"


@pytest.mark.unit
def test_target_recreated_after_backup_keeps_both_copies(tmp_path, monkeypatch):
    """The original went to the backup, then something recreated the target:
    rolling back would delete the newcomer, so keep both and wait."""
    from utils import storage_migration as storage_migration_module

    config_manager, _source_root, target_root = _overwrite_migration(tmp_path)
    original_publish = storage_migration_module._publish_without_overwrite

    def _recreate_then_publish(staged, target, **kwargs):
        Path(target).mkdir(parents=True, exist_ok=True)
        (Path(target) / "newcomer.json").write_text("newcomer", encoding="utf-8")
        original_publish(staged, target, **kwargs)

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _recreate_then_publish)
    result = run_pending_storage_migration(config_manager)
    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", original_publish)

    assert result["error_code"] == "migration_publish_conflict"
    assert result["payload"]["status"] == "rollback_required"
    assert (target_root / "config" / "newcomer.json").read_text(encoding="utf-8") == "newcomer"
    backups = list((target_root / ".smtx").glob("*/backup/config/characters.json"))
    assert [path.read_text(encoding="utf-8") for path in backups] == ["healthy"]

    # A later start must not resolve the conflict by deleting either copy.
    retry = run_pending_storage_migration(config_manager)

    assert retry["error_code"] == "migration_publish_conflict"
    assert (target_root / "config" / "newcomer.json").read_text(encoding="utf-8") == "newcomer"
    assert [path.read_text(encoding="utf-8") for path in backups] == ["healthy"]


@pytest.mark.unit
@pytest.mark.skipif(os.name != "posix", reason="the hard-link fallback is the POSIX file path")
def test_file_publish_without_hard_links_refuses_an_existing_target(tmp_path, monkeypatch):
    import errno

    from utils import storage_migration as storage_migration_module

    staged = tmp_path / "staged.json"
    staged.write_text("staged", encoding="utf-8")
    target = tmp_path / "target.json"
    target.write_text("newcomer", encoding="utf-8")

    def _no_hard_links(_source, _destination):
        raise OSError(errno.EPERM, "hard links unsupported")

    monkeypatch.setattr(storage_migration_module.os, "link", _no_hard_links)
    with pytest.raises(FileExistsError):
        storage_migration_module._publish_without_overwrite(staged, target)

    assert target.read_text(encoding="utf-8") == "newcomer"
    assert staged.read_text(encoding="utf-8") == "staged"

    target.unlink()
    storage_migration_module._publish_without_overwrite(staged, target)
    assert target.read_text(encoding="utf-8") == "staged"
    assert not staged.exists()


@pytest.mark.unit
@pytest.mark.parametrize("confirmation", ["absent", "unconfirmed", "old-flag", "confirmed"])
@pytest.mark.parametrize("mode", ["reader", "writer", "writer-same-role", "writer-retry"])
def test_interrupted_v1_copy_does_not_confirm_target_hobbies(tmp_path, monkeypatch, confirmation, mode):
    """Only an explicit confirmation on this request covers the target's own work."""
    from utils import storage_migration as migration

    if mode == "reader":
        reader = tuple(name for name in migration.MIGRATED_RUNTIME_ENTRY_NAMES if name != "companion/hobbies")
        monkeypatch.setattr(migration, "MIGRATED_RUNTIME_ENTRY_NAMES", reader)
    manager, target = _start_migration_into_empty_target(tmp_path, memory_as_file=True)
    source = manager.app_docs_dir
    same_role = mode in ("writer-same-role", "writer-retry")
    original = source / "companion/hobbies/book.sqlite3"
    # v1 left its own partial copy. The work arrived during downtime.
    book = target / "companion/hobbies/book.sqlite3"
    book.parent.mkdir(parents=True)
    book.write_bytes(b"target work")
    if same_role:
        original.parent.mkdir(parents=True)
        original.write_bytes(b"source work")
    (target / "memory").write_bytes(b"partial")

    pending = load_storage_migration(manager)
    if confirmation == "confirmed":
        pending = create_pending_storage_migration(
            manager, source_root=source, target_root=target, selection_source="custom",
            confirmed_existing_target_content=True,
        )
    elif confirmation == "absent":
        pending.pop("confirmed_existing_target_content", None)
    else:
        pending["confirmed_existing_target_content"] = confirmation == "old-flag"
    pending.update(version=1, status="copying")
    if mode == "writer-retry":
        pending.update(version=2, resuming_v1_copy=True)
    save_storage_migration(manager, pending)

    result = run_pending_storage_migration(manager)
    assert (source / "memory").read_bytes() == b"memory file"
    if same_role:
        assert original.read_bytes() == b"source work"
    # Only the reader cannot replace any work, even with an older broad flag.
    accepted = confirmation == "confirmed" or (confirmation == "old-flag" and mode == "reader")
    assert book.read_bytes() == (b"source work" if accepted and same_role else b"target work")
    if accepted:
        assert result["completed"]
        assert (target / "memory").read_bytes() == b"memory file"
    else:
        assert not result["completed"] and result["error_code"] == "target_confirmation_required"
        assert (target / "memory").read_bytes() == b"partial"


@pytest.mark.unit
@pytest.mark.parametrize("retry", [False, True])
def test_resuming_v1_accepts_only_work_just_published_by_this_writer(tmp_path, retry):
    manager, target = _start_migration_into_empty_target(tmp_path, memory_as_file=True)
    source = manager.app_docs_dir
    book = Path("companion/hobbies/book.sqlite3")
    (source / book).parent.mkdir(parents=True)
    (source / book).write_bytes(b"source work")
    pending = load_storage_migration(manager)
    pending.update(version=2 if retry else 1, status="copying", resuming_v1_copy=retry)
    target.mkdir(parents=True, exist_ok=True)
    save_storage_migration(manager, pending)
    (target / "memory").write_bytes(b"partial")

    result = run_pending_storage_migration(manager)
    assert result["completed"]
    assert (source / book).read_bytes() == (target / book).read_bytes() == b"source work"
    assert (target / "memory").read_bytes() == b"memory file"
    assert not run_pending_storage_migration(manager)["attempted"]


@pytest.mark.unit
def test_interrupted_v1_copy_is_overwritten_not_reused(tmp_path):
    """A v1 run stopped in COPYING left a partial copy in the target; with a
    legacy selection that partial copy must not become the new data."""
    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("complete", encoding="utf-8")
    (source_root / "config" / "core_config.json").write_text("{}", encoding="utf-8")
    # What v1 managed to copy before it stopped.
    (target_root / "config").mkdir(parents=True)
    (target_root / "config" / "characters.json").write_text("comp", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="legacy",
    )
    v1_payload = dict(load_storage_migration(config_manager))
    v1_payload["version"] = 1
    v1_payload["status"] = "copying"
    for key in ("copied_entries", "published_entries", "publishing_entry", "publishing_target_existed", "restoring_entries"):
        v1_payload.pop(key, None)
    save_storage_migration(config_manager, v1_payload)

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is True, result
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "complete"
    assert (target_root / "config" / "core_config.json").is_file()
    assert "config" in result["payload"]["copied_entries"]


@pytest.mark.unit
@pytest.mark.skipif(os.name != "posix", reason="directory write bits only gate rename on POSIX")
def test_overwriting_a_read_only_target_directory_succeeds(tmp_path):
    """A previous migration published a read-only directory; moving it into
    the backup must not fail every later migration onto that target."""
    config_manager, _source_root, target_root = _overwrite_migration(tmp_path)
    (target_root / "config").chmod(0o555)

    try:
        result = run_pending_storage_migration(config_manager)
    finally:
        for leftover in (target_root / ".smtx").glob("*/backup/config"):
            leftover.chmod(0o755)
        if (target_root / "config").exists():
            (target_root / "config").chmod(0o755)

    assert result["completed"] is True, result
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "new"


@pytest.mark.unit
def test_publish_conflict_marker_does_not_outlive_its_transaction(tmp_path, monkeypatch):
    import shutil

    from utils import storage_migration as storage_migration_module

    config_manager, _source_root, target_root = _overwrite_migration(tmp_path)
    original_publish = storage_migration_module._publish_without_overwrite

    def _recreate_then_publish(staged, target, **kwargs):
        Path(target).mkdir(parents=True, exist_ok=True)
        (Path(target) / "newcomer.json").write_text("newcomer", encoding="utf-8")
        original_publish(staged, target, **kwargs)

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _recreate_then_publish)
    assert run_pending_storage_migration(config_manager)["error_code"] == "migration_publish_conflict"
    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", original_publish)
    # The user sorts the conflict out by removing the transaction directory.
    shutil.rmtree(target_root / ".smtx")

    # The fresh attempt is interrupted after publishing ...
    def _crash_after_publish(staged, target, **kwargs):
        original_publish(staged, target, **kwargs)
        raise KeyboardInterrupt("simulated process loss after publish")

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _crash_after_publish)
    with pytest.raises(KeyboardInterrupt):
        run_pending_storage_migration(config_manager)
    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", original_publish)

    # ... and is rolled back as usual, not mistaken for the old conflict.
    _stop_after_recovery(monkeypatch, storage_migration_module)
    retry = run_pending_storage_migration(config_manager)

    assert retry["error_code"] == "stop_after_recovery"
    assert (target_root / "config" / "newcomer.json").read_text(encoding="utf-8") == "newcomer"


@pytest.mark.unit
def test_v1_copy_marker_survives_a_second_interruption(tmp_path, monkeypatch):
    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("complete", encoding="utf-8")
    (target_root / "config").mkdir(parents=True)
    (target_root / "config" / "characters.json").write_text("comp", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="legacy",
    )
    v1_payload = dict(load_storage_migration(config_manager))
    v1_payload["version"] = 1
    v1_payload["status"] = "copying"
    save_storage_migration(config_manager, v1_payload)
    original_copy = storage_migration_module._copy_runtime_entry

    def _interrupt(source_path, target_path, **kwargs):
        original_copy(source_path, target_path, **kwargs)
        raise KeyboardInterrupt("simulated process loss while staging")

    monkeypatch.setattr(storage_migration_module, "_copy_runtime_entry", _interrupt)
    with pytest.raises(KeyboardInterrupt):
        run_pending_storage_migration(config_manager)
    monkeypatch.setattr(storage_migration_module, "_copy_runtime_entry", original_copy)
    interrupted = load_storage_migration(config_manager)
    assert interrupted["version"] == 2 and interrupted["status"] == "copying"

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is True, result
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "complete"


@pytest.mark.unit
def test_interrupted_publish_is_kept_when_a_file_inside_the_source_entry_is_gone(tmp_path, monkeypatch):
    """source/config still exists, but the file that was copied out of it is
    gone: the published copy is the last complete one."""
    from utils import storage_migration as storage_migration_module

    config_manager, source_root, target_root = _overwrite_migration(tmp_path)
    original_publish = storage_migration_module._publish_without_overwrite

    def _crash_after_publish(staged, target, **kwargs):
        original_publish(staged, target, **kwargs)
        raise KeyboardInterrupt("simulated process loss after publish")

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _crash_after_publish)
    with pytest.raises(KeyboardInterrupt):
        run_pending_storage_migration(config_manager)
    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", original_publish)
    (source_root / "config" / "characters.json").unlink()
    assert (source_root / "config").is_dir()

    result = run_pending_storage_migration(config_manager)

    assert result["error_code"] == "migration_source_missing"
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "new"
    backups = list((target_root / ".smtx").glob("*/backup/config/characters.json"))
    assert [path.read_text(encoding="utf-8") for path in backups] == ["healthy"]


@pytest.mark.unit
def test_staged_copy_is_kept_when_its_source_entry_was_edited(tmp_path, monkeypatch):
    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("complete", encoding="utf-8")
    _write_memory_tree(source_root)
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    original_copy = storage_migration_module._copy_runtime_entry
    copies = 0

    def _crash_on_second_copy(source_path, target_path, **kwargs):
        nonlocal copies
        copies += 1
        if copies == 2:
            raise KeyboardInterrupt("simulated process loss while staging")
        return original_copy(source_path, target_path, **kwargs)

    monkeypatch.setattr(storage_migration_module, "_copy_runtime_entry", _crash_on_second_copy)
    with pytest.raises(KeyboardInterrupt):
        run_pending_storage_migration(config_manager)
    monkeypatch.setattr(storage_migration_module, "_copy_runtime_entry", original_copy)
    staged = list((target_root / ".smtx").glob("*/stage/config/characters.json"))
    assert [path.read_text(encoding="utf-8") for path in staged] == ["complete"]
    (source_root / "config" / "characters.json").write_text("trunc", encoding="utf-8")

    result = run_pending_storage_migration(config_manager)

    assert result["error_code"] == "migration_source_missing"
    assert staged[0].read_text(encoding="utf-8") == "complete"


@pytest.mark.unit
def test_reused_identical_config_gets_its_workshop_paths_rebased(tmp_path):
    import json

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    workshop = {"user_mod_folder": str(source_root / "mods")}
    for root in (source_root, target_root):
        (root / "config").mkdir(parents=True)
        (root / "config" / "workshop_config.json").write_text(json.dumps(workshop), encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="legacy",
    )

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is True, result
    rebased = json.loads((target_root / "config" / "workshop_config.json").read_text(encoding="utf-8"))
    assert rebased["user_mod_folder"] == str((target_root / "mods").resolve())


@pytest.mark.unit
def test_fresh_attempt_drops_publish_records_of_a_removed_transaction(tmp_path, monkeypatch):
    """A conflict was resolved by deleting .smtx; the checkpoint still lists
    entries that transaction had published. A new attempt interrupted while
    staging must not try to restore backups that never existed."""
    from utils import storage_migration as storage_migration_module

    config_manager, _source_root, target_root = _overwrite_migration(tmp_path)
    stale = dict(load_storage_migration(config_manager))
    stale.update(
        {
            "published_entries": ["config"],
            "original_target_entries": ["config"],
            "publishing_entry": "memory",
            "publishing_target_existed": True,
            "restoring_entries": ["config"],
        }
    )
    save_storage_migration(config_manager, stale)
    original_copy = storage_migration_module._copy_runtime_entry

    def _interrupt(source_path, target_path, **kwargs):
        original_copy(source_path, target_path, **kwargs)
        raise KeyboardInterrupt("simulated process loss while staging")

    monkeypatch.setattr(storage_migration_module, "_copy_runtime_entry", _interrupt)
    with pytest.raises(KeyboardInterrupt):
        run_pending_storage_migration(config_manager)
    monkeypatch.setattr(storage_migration_module, "_copy_runtime_entry", original_copy)

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is True, result
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "new"


@pytest.mark.unit
def test_unreadable_source_during_recovery_stays_retryable(tmp_path, monkeypatch):
    from utils import storage_migration as storage_migration_module

    config_manager, source_root, target_root = _overwrite_migration(tmp_path)
    original_publish = storage_migration_module._publish_without_overwrite

    def _crash_after_publish(staged, target, **kwargs):
        original_publish(staged, target, **kwargs)
        raise KeyboardInterrupt("simulated process loss after publish")

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _crash_after_publish)
    with pytest.raises(KeyboardInterrupt):
        run_pending_storage_migration(config_manager)
    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", original_publish)
    original_snapshot = storage_migration_module._snapshot_path

    def _locked_source(path):
        if Path(path) == source_root / "config":
            raise PermissionError(32, "the file is being used by another process")
        return original_snapshot(path)

    monkeypatch.setattr(storage_migration_module, "_snapshot_path", _locked_source)
    result = run_pending_storage_migration(config_manager)

    assert result["error_code"] == "migration_source_missing"
    assert result["payload"]["status"] == "rollback_required"
    assert load_storage_policy(config_manager) is None
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "new"


@pytest.mark.unit
def test_status_migration_payload_carries_what_the_maintenance_view_reads(tmp_path, monkeypatch):
    """The maintenance view builds its paused-migration hints from the status
    payload's ``migration``; every field it reads must actually be there."""
    from utils import storage_migration as storage_migration_module
    from utils.storage.location_bootstrap import _build_migration_payload

    config_manager, source_root, target_root = _overwrite_migration(tmp_path)
    original_publish = storage_migration_module._publish_without_overwrite

    def _recreate_then_publish(staged, target, **kwargs):
        Path(target).mkdir(parents=True, exist_ok=True)
        (Path(target) / "newcomer.json").write_text("newcomer", encoding="utf-8")
        original_publish(staged, target, **kwargs)

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _recreate_then_publish)
    assert run_pending_storage_migration(config_manager)["error_code"] == "migration_publish_conflict"
    checkpoint = load_storage_migration(config_manager)

    migration = _build_migration_payload(checkpoint, "")

    assert migration["status"] == "rollback_required"
    assert migration["error_code"] == "migration_publish_conflict"
    assert migration["source_root"] and migration["target_root"]
    assert migration["txid"] == checkpoint["txid"]
    # The prefix the view shows is the transaction directory that exists.
    assert (target_root / ".smtx" / migration["txid"][:12] / "backup").is_dir()


@pytest.mark.unit
def test_failed_staging_leftover_is_removed_on_next_launch(tmp_path, monkeypatch):
    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("new", encoding="utf-8")
    _write_memory_tree(source_root)
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    original_copy = storage_migration_module._copy_runtime_entry
    original_remove = storage_migration_module._remove_transaction
    copies = 0

    def _fail_second_copy(source_path, target_path, **kwargs):
        nonlocal copies
        copies += 1
        if copies == 2:
            raise StorageMigrationError("copy_failed", "simulated copy failure")
        return original_copy(source_path, target_path, **kwargs)

    def _locked(_transaction_root):
        raise OSError("simulated locked staged file")

    monkeypatch.setattr(storage_migration_module, "_copy_runtime_entry", _fail_second_copy)
    monkeypatch.setattr(storage_migration_module, "_remove_transaction", _locked)
    result = run_pending_storage_migration(config_manager)
    assert result["payload"]["status"] == STORAGE_MIGRATION_STATUS_FAILED
    assert list((target_root / ".smtx").glob("*/stage/config"))

    monkeypatch.setattr(storage_migration_module, "_copy_runtime_entry", original_copy)
    monkeypatch.setattr(storage_migration_module, "_remove_transaction", original_remove)
    later = run_pending_storage_migration(config_manager)

    assert later["attempted"] is False
    assert not (target_root / ".smtx").exists()


@pytest.mark.unit
def test_failed_checkpoint_never_drops_a_non_empty_backup(tmp_path):
    from utils.storage_migration import _remove_completed_transaction_leftover

    target_root = tmp_path / "target-selected" / "N.E.K.O"
    txid = "0123456789abcdef0123456789abcdef"
    backup_entry = target_root / ".smtx" / txid[:12] / "backup" / "config"
    backup_entry.mkdir(parents=True)
    (backup_entry / "characters.json").write_text("original", encoding="utf-8")

    _remove_completed_transaction_leftover(
        {"status": "failed", "target_root": str(target_root), "txid": txid}
    )

    assert (backup_entry / "characters.json").read_text(encoding="utf-8") == "original"


@pytest.mark.unit
def test_storage_migration_keeps_installed_plugins_with_their_state(tmp_path):
    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    exec_entry = ".neko-plugin-installations/plugins"
    files = {
        f"{exec_entry}/example/plugin.toml": b'[plugin]\nid = "example"\n',
        f"{exec_entry}/example/__init__.py": b"class Example: pass\n",
        "plugins.lock.json": b'{"entries":[{"plugin_id":"example","channel":"market"}]}',
        "config/plugin_runtime_overrides.json": b'{"example":{"auto_start":true}}',
        "config/plugin_autostart_pending.json": b'{"pending":["another_plugin"]}',
        "plugins/example/config/plugin.toml": b'[plugin]\nsetting = "custom"\n',
        "plugins/example/data/store.db": b"saved plugin data",
    }
    for name, data in files.items():
        path = source_root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="custom",
    )

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is True
    for name, data in files.items():
        assert (target_root / name).read_bytes() == data
        assert (source_root / name).read_bytes() == data
    assert {exec_entry, "plugins.lock.json", "config", "plugins"} <= result["payload"]["copied_entries"].keys()


@pytest.mark.unit
@pytest.mark.parametrize("selection_source", ["custom", "legacy"])
def test_storage_migration_preserves_install_records_for_kept_target_plugins(tmp_path, selection_source):
    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    exec_entry = ".neko-plugin-installations/plugins"
    target_plugin = target_root / exec_entry / "target_only" / "plugin.toml"
    target_plugin.parent.mkdir(parents=True)
    target_plugin.write_text('[plugin]\nid = "target_only"\n', encoding="utf-8")
    target_lock = target_root / "plugins.lock.json"
    target_lock.write_text('{"entries":[{"plugin_id":"target_only"}]}', encoding="utf-8")
    source_root.mkdir(parents=True, exist_ok=True)
    (source_root / "plugins.lock.json").write_text('{"entries":[]}', encoding="utf-8")
    if selection_source == "legacy":
        source_plugin = source_root / exec_entry / "source_only" / "plugin.toml"
        source_plugin.parent.mkdir(parents=True)
        source_plugin.write_text('[plugin]\nid = "source_only"\n', encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source=selection_source,
        confirmed_existing_target_content=selection_source == "custom",
    )

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is True
    assert target_plugin.is_file()
    assert not (target_root / exec_entry / "source_only").exists()
    assert target_lock.read_text(encoding="utf-8") == '{"entries":[{"plugin_id":"target_only"}]}'
    assert "plugins.lock.json" not in result["payload"]["copied_entries"]


@pytest.mark.unit
def test_storage_migration_does_not_pair_copied_plugins_with_an_unrelated_lock(tmp_path, monkeypatch):
    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    plugin_file = ".neko-plugin-installations/plugins/example/plugin.toml"
    source_plugin = source_root / plugin_file
    source_plugin.parent.mkdir(parents=True)
    source_plugin.write_text('[plugin]\nid = "example"\n', encoding="utf-8")
    target_root.mkdir(parents=True)
    target_lock = target_root / "plugins.lock.json"
    target_lock.write_text('{"entries":[]}', encoding="utf-8")

    def unexpected_copy(*_args, **_kwargs):
        pytest.fail("an existing installation conflict must stop migration before staging")

    monkeypatch.setattr(storage_migration_module, "_copy_and_verify_entry", unexpected_copy)
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="custom",
        confirmed_existing_target_content=True,
    )

    result = run_pending_storage_migration(config_manager)

    assert result["error_code"] == "plugin_installation_conflict"
    assert source_plugin.is_file()
    assert not (target_root / plugin_file).exists()
    assert target_lock.read_text(encoding="utf-8") == '{"entries":[]}'


@pytest.mark.unit
@pytest.mark.parametrize("pending_approval", [False, True])
def test_reused_target_without_plugins_copies_installations_if_autostart_is_preserved(tmp_path, pending_approval):
    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    plugin_file = ".neko-plugin-installations/plugins/example/plugin.toml"
    source_plugin = source_root / plugin_file
    source_plugin.parent.mkdir(parents=True)
    source_plugin.write_text('[plugin]\nid = "example"\n', encoding="utf-8")
    lock_file = source_root / "plugins.lock.json"
    lock_file.write_text('{"entries":[{"plugin_id":"example"}]}', encoding="utf-8")
    characters = target_root / "config" / "characters.json"
    characters.parent.mkdir(parents=True)
    characters.write_text('{"猫娘":{"Custom":{}}}', encoding="utf-8")
    if pending_approval:
        approvals = source_root / "config" / "plugin_autostart_pending.json"
        approvals.parent.mkdir()
        approvals.write_text('{"pending":["example"]}', encoding="utf-8")
    create_pending_storage_migration(
        config_manager, source_root=source_root, target_root=target_root, selection_source="legacy",
    )

    result = run_pending_storage_migration(config_manager)

    assert characters.read_text(encoding="utf-8") == '{"猫娘":{"Custom":{}}}'
    if pending_approval:
        assert result["error_code"] == "plugin_installation_conflict"
        assert not (target_root / plugin_file).exists()
        assert approvals.is_file()
    else:
        assert result["completed"] is True
        assert (target_root / plugin_file).read_bytes() == source_plugin.read_bytes()
        assert (target_root / lock_file.name).read_bytes() == lock_file.read_bytes()


@pytest.mark.unit
def test_storage_migration_preserves_scoped_plugin_install_records(tmp_path, monkeypatch):
    from plugin.server.application.install_source.manager import resolve_lock_path

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    execution_root = tmp_path / "external-plugins"
    execution_root.mkdir()
    monkeypatch.setenv("PLUGIN_CONFIG_ROOT", str(execution_root))
    monkeypatch.delenv("NEKO_PLUGIN_INSTALL_LOCK_PATH", raising=False)
    source_lock = resolve_lock_path(state_root=source_root / "plugins")
    target_lock = resolve_lock_path(state_root=target_root / "plugins")
    source_lock.parent.mkdir(parents=True, exist_ok=True)
    source_lock.write_text('{"entries":[{"plugin_id":"example","channel":"market"}]}', encoding="utf-8")
    unrelated = source_root / "plugins.example.lock.json"
    unrelated.write_text("unrelated", encoding="utf-8")
    create_pending_storage_migration(
        config_manager, source_root=source_root, target_root=target_root, selection_source="custom",
    )

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is True
    assert target_lock.name == source_lock.name
    assert target_lock.read_bytes() == source_lock.read_bytes()
    assert source_lock.name in result["payload"]["copied_entries"]
    assert not (target_root / unrelated.name).exists()


def _make_host_state_doc(
    plugins: dict[str, dict],
    *,
    installs: dict[str, dict] | None = None,
    state_rev: int = 1,
) -> str:
    return json.dumps(
        {
            "schema_version": 1,
            "state_rev": state_rev,
            "exec_root_scope": "default",
            "permission_switch": {"checks_disabled": False, "updated_at": None},
            "installs": installs or {},
            "plugins": plugins,
            "vendor_refs": {},
            "pending_gc": [],
            "legacy_layout_migrated_ids": [],
        },
        ensure_ascii=False,
    )


@pytest.mark.unit
def test_storage_migration_keeps_installed_plugins_with_host_state(tmp_path):
    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    exec_entry = ".neko-plugin-installations/plugins"
    host_state_bytes = _make_host_state_doc(
        {
            "example": {
                "runtime": {"enabled": None, "auto_start": True, "autostart_gate": "approved"},
                "permissions": {
                    "source": None,
                    "permissions": {},
                    "legacy_denied": False,
                    "legacy_denial_superseded": False,
                    "grants_reset": None,
                    "source_changed_at": None,
                },
            }
        },
        installs={
            "user:example": {
                "plugin_id": "example",
                "root_id": "user",
                "rel_code_path": "example",
                "channel": "market",
                "reason": "user_requested",
                "source_detail": None,
                "vendor_key": None,
                "installed_at": None,
                "updated_at": None,
            }
        },
    ).encode("utf-8")
    files = {
        f"{exec_entry}/example/plugin.toml": b'[plugin]\nid = "example"\n',
        f"{exec_entry}/example/__init__.py": b"class Example: pass\n",
        "plugin_host_state.json": host_state_bytes,
        "plugins/example/config/plugin.toml": b'[plugin]\nsetting = "custom"\n',
    }
    for name, data in files.items():
        path = source_root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="custom",
    )

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is True
    for name, data in files.items():
        assert (target_root / name).read_bytes() == data
        assert (source_root / name).read_bytes() == data
    assert {exec_entry, "plugin_host_state.json", "plugins"} <= result["payload"]["copied_entries"].keys()


@pytest.mark.unit
@pytest.mark.parametrize("selection_source", ["custom", "legacy"])
def test_storage_migration_preserves_host_state_for_kept_target_plugins(tmp_path, selection_source):
    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    exec_entry = ".neko-plugin-installations/plugins"
    target_plugin = target_root / exec_entry / "target_only" / "plugin.toml"
    target_plugin.parent.mkdir(parents=True)
    target_plugin.write_text('[plugin]\nid = "target_only"\n', encoding="utf-8")
    target_host_state = target_root / "plugin_host_state.json"
    target_host_state_text = _make_host_state_doc(
        {
            "target_only": {
                "runtime": {"enabled": True, "auto_start": True, "autostart_gate": "approved"},
                "permissions": {
                    "source": None,
                    "permissions": {},
                    "legacy_denied": False,
                    "legacy_denial_superseded": False,
                    "grants_reset": None,
                    "source_changed_at": None,
                },
            }
        }
    )
    target_host_state.write_text(target_host_state_text, encoding="utf-8")
    source_root.mkdir(parents=True, exist_ok=True)
    (source_root / "plugin_host_state.json").write_text(_make_host_state_doc({}), encoding="utf-8")
    if selection_source == "legacy":
        source_plugin = source_root / exec_entry / "source_only" / "plugin.toml"
        source_plugin.parent.mkdir(parents=True)
        source_plugin.write_text('[plugin]\nid = "source_only"\n', encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source=selection_source,
        confirmed_existing_target_content=selection_source == "custom",
    )

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is True
    assert target_plugin.is_file()
    assert not (target_root / exec_entry / "source_only").exists()
    assert target_host_state.read_text(encoding="utf-8") == target_host_state_text
    assert "plugin_host_state.json" not in result["payload"]["copied_entries"]


@pytest.mark.unit
@pytest.mark.parametrize("source_has_legacy_lock", [False, True])
def test_storage_migration_does_not_pair_copied_plugins_with_unrelated_host_state(
    tmp_path, monkeypatch, source_has_legacy_lock
):
    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    plugin_file = ".neko-plugin-installations/plugins/example/plugin.toml"
    source_plugin = source_root / plugin_file
    source_plugin.parent.mkdir(parents=True)
    source_plugin.write_text('[plugin]\nid = "example"\n', encoding="utf-8")
    if source_has_legacy_lock:
        (source_root / "plugins.lock.json").write_text(
            '{"entries":[{"plugin_id":"example"}]}', encoding="utf-8"
        )
    target_root.mkdir(parents=True)
    target_host_state = target_root / "plugin_host_state.json"
    target_host_state_text = _make_host_state_doc({})
    target_host_state.write_text(target_host_state_text, encoding="utf-8")

    def unexpected_copy(*_args, **_kwargs):
        pytest.fail("an existing installation conflict must stop migration before staging")

    monkeypatch.setattr(storage_migration_module, "_copy_and_verify_entry", unexpected_copy)
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="custom",
        confirmed_existing_target_content=True,
    )

    result = run_pending_storage_migration(config_manager)

    assert result["error_code"] == "plugin_installation_conflict"
    assert source_plugin.is_file()
    assert not (target_root / plugin_file).exists()
    assert target_host_state.read_text(encoding="utf-8") == target_host_state_text


@pytest.mark.unit
def test_storage_migration_preserves_scoped_plugin_host_state_records(tmp_path, monkeypatch):
    from plugin.server.infrastructure.host_state_store import resolve_host_state_path

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    execution_root = tmp_path / "external-plugins"
    execution_root.mkdir()
    monkeypatch.setenv("PLUGIN_CONFIG_ROOT", str(execution_root))
    monkeypatch.delenv("NEKO_PLUGIN_HOST_STATE_PATH", raising=False)
    monkeypatch.delenv("NEKO_PLUGIN_INSTALL_LOCK_PATH", raising=False)
    source_state = resolve_host_state_path(state_root=source_root / "plugins")
    target_state = resolve_host_state_path(state_root=target_root / "plugins")
    source_state.parent.mkdir(parents=True, exist_ok=True)
    source_state.write_text(_make_host_state_doc({}), encoding="utf-8")
    unrelated = source_root / "plugin_host_state.example.json"
    unrelated.write_text("unrelated", encoding="utf-8")
    create_pending_storage_migration(
        config_manager, source_root=source_root, target_root=target_root, selection_source="custom",
    )

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is True
    assert target_state.name == source_state.name
    assert target_state.read_bytes() == source_state.read_bytes()
    assert source_state.name in result["payload"]["copied_entries"]
    assert not (target_root / unrelated.name).exists()


@pytest.mark.unit
def test_plugin_autostart_settings_match_reads_host_state_and_falls_back_to_legacy(tmp_path):
    from utils.storage.migration import _plugin_autostart_settings_match

    def _entry(enabled, auto_start, autostart_gate, *, grant_state="granted"):
        return {
            "runtime": {
                "enabled": enabled,
                "auto_start": auto_start,
                "autostart_gate": autostart_gate,
            },
            "permissions": {
                "source": None,
                "permissions": {"perm.a": {"state": grant_state}},
                "legacy_denied": False,
                "legacy_denial_superseded": False,
                "grants_reset": None,
                "source_changed_at": None,
            },
        }

    # Matching normalized runtime settings in plugin_host_state.json despite different rev/permissions.
    s1, t1 = tmp_path / "s1", tmp_path / "t1"
    s1.mkdir()
    t1.mkdir()
    (s1 / "plugin_host_state.json").write_text(
        _make_host_state_doc({"alpha": _entry(True, True, "approved", grant_state="granted")}, state_rev=2),
        encoding="utf-8",
    )
    (t1 / "plugin_host_state.json").write_text(
        _make_host_state_doc({"alpha": _entry(True, True, "approved", grant_state="denied")}, state_rev=9),
        encoding="utf-8",
    )
    assert _plugin_autostart_settings_match(s1, t1) is True

    # Mismatched autostart_gate (pending vs approved) in plugin_host_state.json.
    (t1 / "plugin_host_state.json").write_text(
        _make_host_state_doc({"alpha": _entry(True, True, "pending")}, state_rev=9),
        encoding="utf-8",
    )
    assert _plugin_autostart_settings_match(s1, t1) is False

    # Host state vs equivalent legacy files (overrides + pending).
    s2, t2 = tmp_path / "s2", tmp_path / "t2"
    s2.mkdir()
    (t2 / "config").mkdir(parents=True)
    (s2 / "plugin_host_state.json").write_text(
        _make_host_state_doc(
            {
                "alpha": _entry(None, True, "approved"),
                "beta": _entry(None, None, "pending"),
            }
        ),
        encoding="utf-8",
    )
    (t2 / "config" / "plugin_runtime_overrides.json").write_text(
        '{"alpha":{"auto_start":true}}', encoding="utf-8"
    )
    (t2 / "config" / "plugin_autostart_pending.json").write_text(
        '{"pending":["beta"]}', encoding="utf-8"
    )
    assert _plugin_autostart_settings_match(s2, t2) is True

    # Removing pending approval on target causes mismatch.
    (t2 / "config" / "plugin_autostart_pending.json").unlink()
    assert _plugin_autostart_settings_match(s2, t2) is False

    # Corrupt plugin_host_state.json fails closed.
    (s2 / "plugin_host_state.json").write_text("{corrupt", encoding="utf-8")
    assert _plugin_autostart_settings_match(s2, t2) is False

    # Pure legacy fallback when plugin_host_state.json is absent on both roots.
    s3, t3 = tmp_path / "s3", tmp_path / "t3"
    (s3 / "config").mkdir(parents=True)
    (t3 / "config").mkdir(parents=True)
    (s3 / "config" / "plugin_autostart_pending.json").write_text('{"pending":["beta"]}', encoding="utf-8")
    (t3 / "config" / "plugin_autostart_pending.json").write_text('{"pending": ["beta"]}', encoding="utf-8")
    assert _plugin_autostart_settings_match(s3, t3) is True
    (t3 / "config" / "plugin_autostart_pending.json").write_text('{"pending":[]}', encoding="utf-8")
    assert _plugin_autostart_settings_match(s3, t3) is False

    # Scoped host_state_entries must NOT fall back to target's default plugin_host_state.json;
    # when the scoped file is absent on target, target falls back to target/config/.
    s4, t4 = tmp_path / "s4", tmp_path / "t4"
    s4.mkdir()
    (t4 / "config").mkdir(parents=True)
    scoped_entry = "plugin_host_state.0123456789abcdef.json"
    (s4 / scoped_entry).write_text(
        _make_host_state_doc({"alpha": _entry(True, True, "approved")}),
        encoding="utf-8",
    )
    # Default plugin_host_state.json on target matches s4, while target/config/ has a mismatch.
    (t4 / "plugin_host_state.json").write_text(
        _make_host_state_doc({"alpha": _entry(True, True, "approved")}),
        encoding="utf-8",
    )
    (t4 / "config" / "plugin_runtime_overrides.json").write_text(
        '{"alpha":{"enabled":false,"auto_start":false}}',
        encoding="utf-8",
    )
    assert (
        _plugin_autostart_settings_match(s4, t4, host_state_entries=(scoped_entry,))
        is False
    )
    # Updating target/config/ to match s4 makes scoped comparison match even with mismatched default file.
    (t4 / "plugin_host_state.json").write_text(
        _make_host_state_doc({"alpha": _entry(False, False, "pending")}),
        encoding="utf-8",
    )
    (t4 / "config" / "plugin_runtime_overrides.json").write_text(
        '{"alpha":{"enabled":true,"auto_start":true}}',
        encoding="utf-8",
    )
    assert (
        _plugin_autostart_settings_match(s4, t4, host_state_entries=(scoped_entry,))
        is True
    )


@pytest.mark.unit
def test_plugin_autostart_settings_match_normalizes_tier3_host_state_sparsity(tmp_path):
    from utils.storage.migration import _plugin_autostart_settings_match

    def _perms(*, with_grant: bool = False):
        grants = {"perm.a": {"state": "granted"}} if with_grant else {}
        return {
            "source": None,
            "permissions": grants,
            "legacy_denied": False,
            "legacy_denial_superseded": False,
            "grants_reset": None,
            "source_changed_at": None,
        }

    def _install(root_id: str, plugin_id: str):
        return {
            "plugin_id": plugin_id,
            "root_id": root_id,
            "rel_code_path": plugin_id,
            "channel": "builtin" if root_id == "builtin" else "market",
            "reason": "user_requested",
            "source_detail": None,
            "vendor_key": None,
            "installed_at": None,
            "updated_at": None,
        }

    host_root, legacy_root = tmp_path / "host", tmp_path / "legacy"
    host_root.mkdir()
    (legacy_root / "config").mkdir(parents=True)
    (host_root / "plugin_host_state.json").write_text(
        _make_host_state_doc(
            {
                "approved_user": {
                    "runtime": {"enabled": None, "auto_start": None, "autostart_gate": "approved"},
                    "permissions": _perms(),
                },
                "builtin_perms": {
                    "runtime": {"enabled": None, "auto_start": None, "autostart_gate": "none"},
                    "permissions": _perms(with_grant=True),
                },
                "perm_only": {
                    "runtime": {"enabled": None, "auto_start": None, "autostart_gate": "none"},
                    "permissions": _perms(with_grant=True),
                },
                "user_override": {
                    "runtime": {"enabled": None, "auto_start": True, "autostart_gate": "approved"},
                    "permissions": _perms(),
                },
                "builtin_override": {
                    "runtime": {"enabled": False, "auto_start": None, "autostart_gate": "none"},
                    "permissions": _perms(with_grant=True),
                },
                "pending_user": {
                    "runtime": {"enabled": None, "auto_start": None, "autostart_gate": "pending"},
                    "permissions": _perms(),
                },
                "pending_explicit": {
                    "runtime": {"enabled": None, "auto_start": None, "autostart_gate": "pending"},
                    "permissions": _perms(with_grant=True),
                },
            },
            installs={
                "user:approved_user": _install("user", "approved_user"),
                "builtin:builtin_perms": _install("builtin", "builtin_perms"),
                "user:user_override": _install("user", "user_override"),
                "builtin:builtin_override": _install("builtin", "builtin_override"),
                "user:pending_user": _install("user", "pending_user"),
            },
        ),
        encoding="utf-8",
    )
    (legacy_root / "config" / "plugin_runtime_overrides.json").write_text(
        json.dumps({"user_override": {"auto_start": True}, "builtin_override": False}),
        encoding="utf-8",
    )
    (legacy_root / "config" / "plugin_autostart_pending.json").write_text(
        json.dumps({"pending": ["pending_user", "pending_explicit"]}),
        encoding="utf-8",
    )

    assert _plugin_autostart_settings_match(host_root, legacy_root) is True


@pytest.mark.unit
def test_read_plugin_autostart_settings_fails_closed_on_unsupported_schema_version(tmp_path):
    from utils.storage.migration import _read_plugin_autostart_settings

    for idx, bad_version in enumerate((2, True, "1", None)):
        root = tmp_path / f"host_{idx}"
        root.mkdir()
        doc = json.loads(_make_host_state_doc({}))
        if bad_version is None:
            doc.pop("schema_version")
        else:
            doc["schema_version"] = bad_version
        (root / "plugin_host_state.json").write_text(json.dumps(doc), encoding="utf-8")
        assert _read_plugin_autostart_settings(root) is None

    for idx, bad_version in enumerate((2, True)):
        r_ovr = tmp_path / f"legacy_ovr_{idx}"
        (r_ovr / "config").mkdir(parents=True)
        (r_ovr / "config" / "plugin_runtime_overrides.json").write_text(
            json.dumps({"schema_version": bad_version, "alpha": {"auto_start": True}}),
            encoding="utf-8",
        )
        assert _read_plugin_autostart_settings(r_ovr) is None

        r_pend = tmp_path / f"legacy_pend_{idx}"
        (r_pend / "config").mkdir(parents=True)
        (r_pend / "config" / "plugin_autostart_pending.json").write_text(
            json.dumps({"schema_version": bad_version, "pending": ["alpha"]}),
            encoding="utf-8",
        )
        assert _read_plugin_autostart_settings(r_pend) is None


@pytest.mark.unit
def test_root_has_user_content_detects_tier3_generation_files_and_ignores_empty_dirs(tmp_path):
    from utils.storage.migration import root_has_user_content

    config = _make_config_manager(tmp_path)
    root = tmp_path / "tier3-root"
    gen_dir = root / ".neko-plugin-installations" / "plugins" / ".g" / "a1b2c3d4" / "demo"
    gen_dir.mkdir(parents=True)
    (gen_dir / ".DS_Store").write_text("ignored", encoding="utf-8")
    (gen_dir / "__pycache__").mkdir()
    (gen_dir / "__pycache__" / "mod.pyc").write_bytes(b"pyc")

    assert root_has_user_content(root, config_manager=config) is False

    (gen_dir / "plugin.toml").write_text('[plugin]\nid = "demo"\n', encoding="utf-8")
    assert root_has_user_content(root, config_manager=config) is True


@pytest.mark.unit
@pytest.mark.parametrize("target_has_conflicting_legacy_pending", [False, True])
def test_reused_target_without_plugins_copies_host_state_preserving_autostart(
    tmp_path, target_has_conflicting_legacy_pending
):
    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    plugin_file = ".neko-plugin-installations/plugins/example/plugin.toml"
    source_plugin = source_root / plugin_file
    source_plugin.parent.mkdir(parents=True)
    source_plugin.write_text('[plugin]\nid = "example"\n', encoding="utf-8")
    source_host_state = source_root / "plugin_host_state.json"
    source_host_state.write_text(
        _make_host_state_doc(
            {
                "example": {
                    "runtime": {"enabled": None, "auto_start": None, "autostart_gate": "pending"},
                    "permissions": {
                        "source": None,
                        "permissions": {},
                        "legacy_denied": False,
                        "legacy_denial_superseded": False,
                        "grants_reset": None,
                        "source_changed_at": None,
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    characters = target_root / "config" / "characters.json"
    characters.parent.mkdir(parents=True)
    characters.write_text('{"猫娘":{"Custom":{}}}', encoding="utf-8")
    if target_has_conflicting_legacy_pending:
        (target_root / "config" / "plugin_autostart_pending.json").write_text(
            '{"pending":["other_plugin"]}', encoding="utf-8"
        )
    create_pending_storage_migration(
        config_manager, source_root=source_root, target_root=target_root, selection_source="legacy",
    )

    result = run_pending_storage_migration(config_manager)

    assert characters.read_text(encoding="utf-8") == '{"猫娘":{"Custom":{}}}'
    if target_has_conflicting_legacy_pending:
        assert result["error_code"] == "plugin_installation_conflict"
        assert not (target_root / plugin_file).exists()
    else:
        assert result["completed"] is True
        assert (target_root / plugin_file).read_bytes() == source_plugin.read_bytes()
        assert (target_root / "plugin_host_state.json").read_bytes() == source_host_state.read_bytes()


@pytest.mark.unit
@pytest.mark.parametrize(
    ("legacy_rel_path", "legacy_content"),
    [
        ("config/plugin_permissions.json", '{"schema_version":1,"plugins":{"example":{}}}'),
        ("config/plugin_consents.json", '{"schema_version":2,"consents":{}}'),
        ("config/plugin_consents.imported.json", '{"imported":true}'),
        ("config/plugin_permission_switch.json", '{"schema_version":1,"checks_disabled":false}'),
    ],
)
def test_reused_target_rejects_host_state_migration_when_target_has_legacy_security_files(
    tmp_path, legacy_rel_path, legacy_content
):
    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    plugin_file = ".neko-plugin-installations/plugins/example/plugin.toml"
    source_plugin = source_root / plugin_file
    source_plugin.parent.mkdir(parents=True)
    source_plugin.write_text('[plugin]\nid = "example"\n', encoding="utf-8")
    source_host_state = source_root / "plugin_host_state.json"
    source_host_state.write_text(_make_host_state_doc({}), encoding="utf-8")

    characters = target_root / "config" / "characters.json"
    characters.parent.mkdir(parents=True)
    characters.write_text('{"猫娘":{"Custom":{}}}', encoding="utf-8")
    legacy_file = target_root / legacy_rel_path
    legacy_file.write_text(legacy_content, encoding="utf-8")

    create_pending_storage_migration(
        config_manager, source_root=source_root, target_root=target_root, selection_source="legacy",
    )

    result = run_pending_storage_migration(config_manager)

    assert result["error_code"] == "plugin_installation_conflict"
    assert not (target_root / plugin_file).exists()
    assert not (target_root / "plugin_host_state.json").exists()
    assert legacy_file.read_text(encoding="utf-8") == legacy_content
    assert characters.read_text(encoding="utf-8") == '{"猫娘":{"Custom":{}}}'


@pytest.mark.unit
@pytest.mark.parametrize(
    ("legacy_rel_path", "legacy_content"),
    [
        ("config/plugin_permissions.json", '{"schema_version":1,"plugins":{"example":{}}}'),
        ("config/plugin_autostart_pending.json", '{"pending":["other_plugin"]}'),
    ],
)
def test_reused_target_rejects_host_state_only_migration_with_conflicting_legacy_plugin_files(
    tmp_path, legacy_rel_path, legacy_content
):
    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    source_root.mkdir(parents=True, exist_ok=True)
    (source_root / "plugin_host_state.json").write_text(_make_host_state_doc({}), encoding="utf-8")

    characters = target_root / "config" / "characters.json"
    characters.parent.mkdir(parents=True)
    characters.write_text('{"猫娘":{"Custom":{}}}', encoding="utf-8")
    legacy_file = target_root / legacy_rel_path
    legacy_file.write_text(legacy_content, encoding="utf-8")

    create_pending_storage_migration(
        config_manager, source_root=source_root, target_root=target_root, selection_source="legacy",
    )

    result = run_pending_storage_migration(config_manager)

    assert result["error_code"] == "plugin_installation_conflict"
    assert not (target_root / "plugin_host_state.json").exists()
    assert legacy_file.read_text(encoding="utf-8") == legacy_content


@pytest.mark.unit
def test_reused_target_rejects_scoped_host_state_migration_with_legacy_permission_switch(tmp_path):
    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    source_root.mkdir(parents=True, exist_ok=True)
    scoped_name = "plugin_host_state.0123456789abcdef.json"
    (source_root / scoped_name).write_text(_make_host_state_doc({}), encoding="utf-8")

    characters = target_root / "config" / "characters.json"
    characters.parent.mkdir(parents=True)
    characters.write_text('{"猫娘":{"Custom":{}}}', encoding="utf-8")
    switch_content = '{"schema_version":1,"checks_disabled":false}'
    legacy_switch = target_root / "config" / "plugin_permission_switch.json"
    legacy_switch.write_text(switch_content, encoding="utf-8")

    create_pending_storage_migration(
        config_manager, source_root=source_root, target_root=target_root, selection_source="legacy",
    )

    result = run_pending_storage_migration(config_manager)

    assert result["error_code"] == "plugin_installation_conflict"
    assert not (target_root / scoped_name).exists()
    assert legacy_switch.read_text(encoding="utf-8") == switch_content
    assert characters.read_text(encoding="utf-8") == '{"猫娘":{"Custom":{}}}'


@pytest.mark.unit
def test_reused_target_rejects_scoped_host_state_conflict_even_with_matching_legacy_pending(
    tmp_path,
):
    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    source_root.mkdir(parents=True, exist_ok=True)
    scoped_name = "plugin_host_state.0123456789abcdef.json"
    (source_root / scoped_name).write_text(
        _make_host_state_doc(
            {
                "example": {
                    "runtime": {"enabled": None, "auto_start": True, "autostart_gate": "approved"},
                    "permissions": {
                        "source": None,
                        "permissions": {},
                        "legacy_denied": False,
                        "legacy_denial_superseded": False,
                        "grants_reset": None,
                        "source_changed_at": None,
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    pending_content = '{"pending":["example"]}'
    source_pending = source_root / "config" / "plugin_autostart_pending.json"
    source_pending.parent.mkdir(parents=True, exist_ok=True)
    source_pending.write_text(pending_content, encoding="utf-8")

    characters = target_root / "config" / "characters.json"
    characters.parent.mkdir(parents=True, exist_ok=True)
    characters.write_text('{"猫娘":{"Custom":{}}}', encoding="utf-8")
    target_pending = target_root / "config" / "plugin_autostart_pending.json"
    target_pending.write_text(pending_content, encoding="utf-8")

    create_pending_storage_migration(
        config_manager, source_root=source_root, target_root=target_root, selection_source="legacy",
    )

    result = run_pending_storage_migration(config_manager)

    assert result["error_code"] == "plugin_installation_conflict"
    assert not (target_root / scoped_name).exists()
    assert target_pending.read_text(encoding="utf-8") == pending_content
    assert characters.read_text(encoding="utf-8") == '{"猫娘":{"Custom":{}}}'


@pytest.mark.unit
def test_reused_target_allows_scoped_host_state_when_target_has_no_legacy_plugin_config(
    tmp_path,
):
    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    source_root.mkdir(parents=True, exist_ok=True)
    scoped_name = "plugin_host_state.0123456789abcdef.json"
    scoped_content = _make_host_state_doc(
        {
            "example": {
                "runtime": {"enabled": None, "auto_start": True, "autostart_gate": "approved"},
                "permissions": {
                    "source": None,
                    "permissions": {},
                    "legacy_denied": False,
                    "legacy_denial_superseded": False,
                    "grants_reset": None,
                    "source_changed_at": None,
                },
            }
        }
    )
    (source_root / scoped_name).write_text(scoped_content, encoding="utf-8")

    characters = target_root / "config" / "characters.json"
    characters.parent.mkdir(parents=True, exist_ok=True)
    characters.write_text('{"猫娘":{"Custom":{}}}', encoding="utf-8")

    create_pending_storage_migration(
        config_manager, source_root=source_root, target_root=target_root, selection_source="legacy",
    )

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is True
    assert (target_root / scoped_name).read_text(encoding="utf-8") == scoped_content
    assert characters.read_text(encoding="utf-8") == '{"猫娘":{"Custom":{}}}'


@pytest.mark.unit
def test_migrated_v1_archive_is_marked_regenerable():
    from utils.storage.migration import REGENERABLE_RUNTIME_ENTRY_NAMES

    assert ".migrated-v1-archive" in REGENERABLE_RUNTIME_ENTRY_NAMES
    assert "plugin-runtime" in REGENERABLE_RUNTIME_ENTRY_NAMES


@pytest.mark.unit
def test_storage_migration_moves_pngtuber_watch_together_and_runtimes(tmp_path):
    """#3336: these held user data / downloads but were left in the old root."""
    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "pngtuber" / "Alice").mkdir(parents=True)
    (source_root / "pngtuber" / "Alice" / "idle.png").write_bytes(b"png")
    (source_root / "watch_together" / "objects").mkdir(parents=True)
    (source_root / "watch_together" / "library.sqlite3").write_bytes(b"sqlite")
    (source_root / "runtimes" / "galgame_plugin" / "RapidOCR").mkdir(parents=True)
    (source_root / "runtimes" / "galgame_plugin" / "RapidOCR" / "model.onnx").write_bytes(b"onnx")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is True, result
    assert (target_root / "pngtuber" / "Alice" / "idle.png").read_bytes() == b"png"
    assert (target_root / "watch_together" / "library.sqlite3").read_bytes() == b"sqlite"
    assert (target_root / "runtimes" / "galgame_plugin" / "RapidOCR" / "model.onnx").is_file()
    assert {"pngtuber", "watch_together", "runtimes"} <= set(result["payload"]["copied_entries"])


@pytest.mark.unit
@pytest.mark.parametrize("entry_name", ["pngtuber", "watch_together", "runtimes", "embedding_models", ".neko-plugin-installations/plugins"])
def test_migration_requires_confirmation_when_target_only_holds_entries_added_later(tmp_path, entry_name):
    """The cloud-save probe does not know these entries; the target is still not empty."""
    config = _make_config_manager(tmp_path)
    config.app_docs_dir.mkdir(parents=True)
    target = tmp_path / "target" / "N.E.K.O"
    saved = target / entry_name / "existing.bin"
    saved.parent.mkdir(parents=True)
    saved.write_bytes(b"existing")
    create_pending_storage_migration(config, source_root=config.app_docs_dir, target_root=target, selection_source="custom")

    result = run_pending_storage_migration(config)

    assert result["error_code"] == "target_confirmation_required"
    assert saved.read_bytes() == b"existing"


def _start_migration_into_empty_target(tmp_path, *, memory_as_file=False, memory_file_content=b"memory file"):
    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    source_root.mkdir(parents=True)
    if memory_as_file:
        (source_root / "memory").write_bytes(memory_file_content)
    else:
        (source_root / "memory").mkdir()
        (source_root / "memory" / "facts.json").write_bytes(b"{}")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    return config_manager, target_root


def _crash_while_publishing(monkeypatch, config_manager, reserve):
    from utils import storage_migration as storage_migration_module

    original_publish = storage_migration_module._publish_without_overwrite

    def _crash_after_reserving(staged, target, **kwargs):
        if Path(staged).name == "memory":
            reserve(Path(staged), Path(target), kwargs.get("reserved"))
            raise KeyboardInterrupt("simulated process loss")
        original_publish(staged, target, **kwargs)

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _crash_after_reserving)
    with pytest.raises(KeyboardInterrupt, match="simulated process loss"):
        run_pending_storage_migration(config_manager)
    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", original_publish)


def _reserve_and_record(staged, target, reserved):
    """Reserve the name the way a publish without a no-replace rename does."""
    os.mkdir(target)
    reserved(target.lstat())


@pytest.mark.unit
@pytest.mark.skipif(os.name == "nt", reason="Windows publishes without a reservation")
def test_publish_takes_back_its_reservation_when_recording_it_fails(tmp_path, monkeypatch):
    from utils import storage_migration as storage_migration_module

    monkeypatch.setattr(storage_migration_module, "_rename_no_replace", lambda source, target: False)
    staged = tmp_path / "stage" / "memory"
    staged.mkdir(parents=True)
    (staged / "facts.json").write_bytes(b"{}")
    target = tmp_path / "target" / "memory"
    target.parent.mkdir()

    def _disk_full(_reservation_stat):
        raise OSError(28, "No space left on device")

    with pytest.raises(OSError):
        storage_migration_module._publish_without_overwrite(staged, target, reserved=_disk_full)

    assert not os.path.lexists(target)
    assert (staged / "facts.json").is_file()


@pytest.mark.unit
def test_recovery_keeps_what_was_written_into_an_interrupted_reservation(tmp_path, monkeypatch):
    """A crash between reserving the name and the move leaves a visible empty
    directory; whatever is written into it afterwards is not ours to delete."""
    config_manager, target_root = _start_migration_into_empty_target(tmp_path)
    _crash_while_publishing(monkeypatch, config_manager, _reserve_and_record)
    (target_root / "memory" / "written-later.json").write_bytes(b"keep")

    retry = run_pending_storage_migration(config_manager)

    assert retry["completed"] is False
    assert (target_root / "memory" / "written-later.json").read_bytes() == b"keep"


@pytest.mark.unit
@pytest.mark.skipif(os.name == "nt", reason="Windows publishes without a reservation or link")
def test_recovery_removes_its_own_empty_reservation(tmp_path, monkeypatch):
    from utils import storage_migration as storage_migration_module

    config_manager, target_root = _start_migration_into_empty_target(tmp_path)
    _crash_while_publishing(monkeypatch, config_manager, _reserve_and_record)

    def _stop_after_recovery(*_args, **_kwargs):
        raise StorageMigrationError("stop_after_recovery", "inspect rolled back target")

    monkeypatch.setattr(storage_migration_module, "_copy_runtime_entry", _stop_after_recovery)
    stopped = run_pending_storage_migration(config_manager)

    assert stopped["error_code"] == "stop_after_recovery"
    assert not os.path.lexists(target_root / "memory")


@pytest.mark.unit
@pytest.mark.skipif(os.name == "nt", reason="Windows publishes without a reservation or link")
def test_recovery_removes_its_own_hard_link_to_an_empty_staged_file(tmp_path, monkeypatch):
    """Linked in, then stopped before the staged name was removed: an empty
    file at the target with the staged file's inode is ours, not a stray
    empty file without a recorded reservation."""
    config_manager, target_root = _start_migration_into_empty_target(
        tmp_path, memory_as_file=True, memory_file_content=b""
    )
    _crash_while_publishing(monkeypatch, config_manager, lambda staged, target, _reserved: os.link(staged, target))

    retry = run_pending_storage_migration(config_manager)

    assert retry["completed"] is True, retry
    assert (target_root / "memory").read_bytes() == b""


@pytest.mark.unit
@pytest.mark.skipif(os.name == "nt", reason="Windows publishes without a reservation or link")
def test_recovery_removes_its_own_hard_link_to_the_staged_file(tmp_path, monkeypatch):
    """A file is published by linking it in, then unlinking the staged name."""
    config_manager, target_root = _start_migration_into_empty_target(tmp_path, memory_as_file=True)
    _crash_while_publishing(monkeypatch, config_manager, lambda staged, target, _reserved: os.link(staged, target))

    retry = run_pending_storage_migration(config_manager)

    assert retry["completed"] is True, retry
    assert (target_root / "memory").read_bytes() == b"memory file"


def _crash_while_moving_read_only_target(monkeypatch, tmp_path, *, after_move):
    from utils import storage_migration as storage_migration_module

    config_manager, _source_root, target_root = _overwrite_migration(tmp_path)
    (target_root / "config").chmod(0o555)
    read_only_mode = stat.S_IMODE((target_root / "config").stat().st_mode)

    def _crash_mid_move(source, destination):
        mode = stat.S_IMODE(Path(source).lstat().st_mode)
        os.chmod(source, mode | stat.S_IWUSR)
        if after_move:
            os.replace(source, destination)
        raise KeyboardInterrupt("simulated process loss")

    monkeypatch.setattr(storage_migration_module, "_move_entry_keeping_mode", _crash_mid_move)
    with pytest.raises(KeyboardInterrupt):
        run_pending_storage_migration(config_manager)
    monkeypatch.undo()
    _stop_after_recovery(monkeypatch, storage_migration_module)
    try:
        retry = run_pending_storage_migration(config_manager)
        restored_mode = stat.S_IMODE((target_root / "config").stat().st_mode)
    finally:
        for leftover in [target_root / "config", *(target_root / ".smtx").glob("*/backup/config")]:
            if leftover.exists():
                leftover.chmod(0o755)
    return retry, restored_mode, read_only_mode


@pytest.mark.unit
@pytest.mark.parametrize("after_move", [False, True], ids=["before-move", "after-move"])
def test_rollback_restores_the_mode_of_a_read_only_target_directory(tmp_path, monkeypatch, after_move):
    """The move into the backup widens a read-only directory; a process exit
    before the mode is put back must not leave the original widened."""
    retry, restored_mode, read_only_mode = _crash_while_moving_read_only_target(
        monkeypatch, tmp_path, after_move=after_move
    )

    assert retry["error_code"] == "stop_after_recovery"
    assert restored_mode == read_only_mode


def _recreate_target_at_publish(monkeypatch, storage_migration_module, *, then):
    original_publish = storage_migration_module._publish_without_overwrite

    def _recreate_then_publish(staged, target, **kwargs):
        Path(target).mkdir(parents=True, exist_ok=True)
        (Path(target) / "newcomer.json").write_text("newcomer", encoding="utf-8")
        if then == "crash":
            raise KeyboardInterrupt("simulated process loss")
        original_publish(staged, target, **kwargs)

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _recreate_then_publish)


@pytest.mark.unit
def test_publish_conflict_survives_a_failed_conflict_checkpoint_write(tmp_path, monkeypatch):
    """Rollback must not restore the backup over a newcomer just because the
    conflict could not be written down."""
    from utils import storage_migration as storage_migration_module

    config_manager, _source_root, target_root = _overwrite_migration(tmp_path)
    _recreate_target_at_publish(monkeypatch, storage_migration_module, then="publish")
    original_persist = storage_migration_module._persist_migration_payload

    def _persist(*args, **kwargs):
        if kwargs.get("publish_conflict_entry"):
            raise OSError("state directory full")
        return original_persist(*args, **kwargs)

    monkeypatch.setattr(storage_migration_module, "_persist_migration_payload", _persist)

    result = run_pending_storage_migration(config_manager)

    assert result["error_code"] == "migration_publish_conflict"
    assert (target_root / "config" / "newcomer.json").read_text(encoding="utf-8") == "newcomer"
    backups = list((target_root / ".smtx").glob("*/backup/config/characters.json"))
    assert [backup.read_text(encoding="utf-8") for backup in backups] == ["healthy"]


@pytest.mark.unit
def test_publish_conflict_is_found_again_after_a_process_exit(tmp_path, monkeypatch):
    from utils import storage_migration as storage_migration_module

    config_manager, _source_root, target_root = _overwrite_migration(tmp_path)
    _recreate_target_at_publish(monkeypatch, storage_migration_module, then="crash")
    with pytest.raises(KeyboardInterrupt):
        run_pending_storage_migration(config_manager)
    monkeypatch.undo()

    retry = run_pending_storage_migration(config_manager)

    assert retry["error_code"] == "migration_publish_conflict"
    assert (target_root / "config" / "newcomer.json").read_text(encoding="utf-8") == "newcomer"
    backups = list((target_root / ".smtx").glob("*/backup/config/characters.json"))
    assert [backup.read_text(encoding="utf-8") for backup in backups] == ["healthy"]


@pytest.mark.unit
@pytest.mark.skipif(os.name != "posix", reason="the hard-link fallback is the POSIX file path")
def test_file_publish_without_hard_links_prefers_the_no_replace_rename(tmp_path, monkeypatch):
    """Without hard links, an O_EXCL reservation is replaceable by rename(2)
    after another process has written into it; use the atomic no-replace
    rename whenever the system offers one."""
    import errno

    from utils import storage_migration as storage_migration_module

    staged = tmp_path / "staged.json"
    staged.write_text("staged", encoding="utf-8")
    target = tmp_path / "target.json"
    calls = []

    def _no_hard_links(_source, _destination):
        raise OSError(errno.EPERM, "hard links unsupported")

    def _no_replace(source, destination):
        calls.append((Path(source), Path(destination)))
        os.rename(source, destination)
        return True

    def _no_reservation(*_args, **_kwargs):
        raise AssertionError("the O_EXCL reservation is only the last resort")

    monkeypatch.setattr(storage_migration_module.os, "link", _no_hard_links)
    monkeypatch.setattr(storage_migration_module, "_rename_no_replace", _no_replace)
    monkeypatch.setattr(storage_migration_module.os, "open", _no_reservation)

    storage_migration_module._publish_without_overwrite(staged, target)

    assert calls == [(staged, target)]
    assert target.read_text(encoding="utf-8") == "staged"


@pytest.mark.unit
@pytest.mark.skipif(sys.platform not in {"linux", "darwin"}, reason="renameat2/renamex_np")
def test_native_no_replace_rename_refuses_an_existing_target(tmp_path):
    from utils import storage_migration as storage_migration_module

    source = tmp_path / "source.json"
    source.write_text("source", encoding="utf-8")
    target = tmp_path / "target.json"
    target.write_text("newcomer", encoding="utf-8")

    try:
        storage_migration_module._rename_no_replace(source, target)
    except FileExistsError:
        pass
    else:
        if storage_migration_module._native_no_replace_rename() is None:
            pytest.skip("no native no-replace rename in this libc")
        raise AssertionError("an existing target must be refused")
    assert target.read_text(encoding="utf-8") == "newcomer"

    target.unlink()
    assert storage_migration_module._rename_no_replace(source, target) is True
    assert target.read_text(encoding="utf-8") == "source"
    assert not source.exists()


@pytest.mark.unit
def test_no_replace_rename_reports_unsupported_systems(tmp_path, monkeypatch):
    from utils import storage_migration as storage_migration_module

    monkeypatch.setattr(storage_migration_module, "_native_no_replace_rename", lambda: None)
    source = tmp_path / "source.json"
    source.write_text("source", encoding="utf-8")

    assert storage_migration_module._rename_no_replace(source, tmp_path / "target.json") is False
    assert source.read_text(encoding="utf-8") == "source"


def _link_directory(link: Path, target: Path) -> None:
    if os.name == "nt":
        import subprocess

        created = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, text=True
        )
        if created.returncode != 0:
            pytest.skip(f"junction creation is unavailable: {created.stderr}")
    else:
        os.symlink(target, link, target_is_directory=True)


@pytest.mark.unit
@pytest.mark.parametrize("linked_dir", ["backup", "stage", "transaction"])
def test_recovery_refuses_linked_transaction_directories(tmp_path, monkeypatch, linked_dir):
    """Rollback must not move or delete entries through a linked transaction directory."""
    import shutil

    from utils import storage_migration as storage_migration_module

    config_manager, _source_root, target_root = _overwrite_migration(tmp_path)
    original_publish = storage_migration_module._publish_without_overwrite

    def _crash_after_publish(staged, target, **kwargs):
        original_publish(staged, target, **kwargs)
        raise KeyboardInterrupt("simulated process loss")

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _crash_after_publish)
    with pytest.raises(KeyboardInterrupt):
        run_pending_storage_migration(config_manager)
    monkeypatch.undo()

    (transaction_root,) = (target_root / ".smtx").iterdir()
    external = tmp_path / "external"
    real = transaction_root if linked_dir == "transaction" else transaction_root / linked_dir
    shutil.copytree(real, external)
    (external / "config").mkdir(exist_ok=True)
    (external / "config" / "sentinel.txt").write_text("keep", encoding="utf-8")
    shutil.rmtree(real)
    _link_directory(real, external)

    retry = run_pending_storage_migration(config_manager)

    assert retry["error_code"] == "migration_rollback_required"
    assert (external / "config" / "sentinel.txt").read_text(encoding="utf-8") == "keep"


@pytest.mark.unit
def test_read_only_workshop_config_is_rebased(tmp_path):
    """The staged copy keeps the read-only mode, and Windows refuses to
    replace a read-only file: the rewrite must lift it and put it back."""
    import json

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    workshop_file = source_root / "config" / "workshop_config.json"
    workshop_file.write_text(json.dumps({"user_mod_folder": str(source_root / "mods")}), encoding="utf-8")
    workshop_file.chmod(stat.S_IREAD)
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )

    try:
        result = run_pending_storage_migration(config_manager)
        published = target_root / "config" / "workshop_config.json"
        published_writable = bool(published.exists() and published.stat().st_mode & stat.S_IWUSR)
    finally:
        for path in (workshop_file, target_root / "config" / "workshop_config.json"):
            if path.exists():
                path.chmod(stat.S_IREAD | stat.S_IWRITE)

    assert result["completed"] is True, result
    rebased = json.loads(published.read_text(encoding="utf-8"))
    assert rebased["user_mod_folder"] == str((target_root / "mods").resolve())
    assert published_writable is False


def _reuse_target_whose_config_differs(tmp_path, *, target_points_into_source):
    import json

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    for root in (source_root, target_root):
        (root / "workshop" / "mods").mkdir(parents=True)
        (root / "workshop" / "mods" / "item.txt").write_bytes(b"same")
        (root / "config").mkdir(parents=True)
    (source_root / "config" / "workshop_config.json").write_text(
        json.dumps({"user_mod_folder": str(source_root / "workshop" / "mods")}), encoding="utf-8"
    )
    kept_folder = source_root / "workshop" / "mods" if target_points_into_source else tmp_path / "elsewhere"
    (target_root / "config" / "workshop_config.json").write_text(
        json.dumps({"user_mod_folder": str(kept_folder), "kept": True}), encoding="utf-8"
    )
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="legacy",
    )
    return run_pending_storage_migration(config_manager)


@pytest.mark.unit
def test_kept_target_config_pointing_into_the_source_withholds_cleanup_evidence(tmp_path):
    """The target's own config is kept as it is; while it still points into
    the source's workshop, that source copy must not become deletable."""
    result = _reuse_target_whose_config_differs(tmp_path, target_points_into_source=True)

    assert result["completed"] is True, result
    assert "workshop" not in result["payload"]["copied_entries"]


@pytest.mark.unit
def test_kept_target_config_pointing_elsewhere_keeps_cleanup_evidence(tmp_path):
    result = _reuse_target_whose_config_differs(tmp_path, target_points_into_source=False)

    assert result["completed"] is True, result
    assert "workshop" in result["payload"]["copied_entries"]


@pytest.mark.unit
def test_config_pointing_at_the_source_root_references_every_entry(tmp_path):
    import json

    from utils import storage_migration as storage_migration_module

    source_root = tmp_path / "source" / "N.E.K.O"
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "workshop_config.json").write_text(
        json.dumps({"default_workshop_folder": str(source_root)}), encoding="utf-8"
    )

    referenced = storage_migration_module._source_entries_referenced_by_config(
        config_root=tmp_path / "config", source_root=source_root
    )

    assert referenced == set(storage_migration_module.MIGRATED_RUNTIME_ENTRY_NAMES)


@pytest.mark.unit
def test_unreadable_config_references_every_entry(tmp_path):
    from utils import storage_migration as storage_migration_module

    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "workshop_config.json").write_bytes(b"{not json")

    referenced = storage_migration_module._source_entries_referenced_by_config(
        config_root=tmp_path / "config", source_root=tmp_path / "source" / "N.E.K.O"
    )

    assert referenced == set(storage_migration_module.MIGRATED_RUNTIME_ENTRY_NAMES)


@pytest.mark.unit
def test_source_written_after_staging_is_not_published(tmp_path, monkeypatch):
    """A write to the source after its copy was taken must stop the
    migration, not publish the copy from before it."""
    from utils import storage_migration as storage_migration_module

    config_manager, source_root, target_root = _overwrite_migration(tmp_path)
    original_copy = storage_migration_module._copy_runtime_entry

    def _copy_then_source_changes(source_path, target_path, **kwargs):
        widened = original_copy(source_path, target_path, **kwargs)
        (Path(source_path) / "characters.json").write_text("newer", encoding="utf-8")
        return widened

    monkeypatch.setattr(storage_migration_module, "_copy_runtime_entry", _copy_then_source_changes)

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is False
    assert result["error_code"] == "verification_failed"
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "healthy"
    assert (source_root / "config" / "characters.json").read_text(encoding="utf-8") == "newer"


@pytest.mark.unit
def test_metadata_fingerprint_sees_added_and_rewritten_files(tmp_path):
    from utils import storage_migration as storage_migration_module

    entry = tmp_path / "memory"
    (entry / "nested").mkdir(parents=True)
    (entry / "nested" / "facts.json").write_bytes(b"{}")
    before = storage_migration_module._metadata_fingerprint(entry)
    assert storage_migration_module._metadata_fingerprint(entry) == before

    (entry / "nested" / "facts.json").write_bytes(b'{"a": 1}')
    rewritten = storage_migration_module._metadata_fingerprint(entry)
    (entry / "nested" / "new.json").write_bytes(b"{}")

    assert rewritten != before
    assert storage_migration_module._metadata_fingerprint(entry) != rewritten


@pytest.mark.unit
def test_rollback_leaves_an_untouched_original_target_unlisted(tmp_path, monkeypatch):
    """Stopped before the original target moved into the backup: that target
    is never touched, so it must not need to be listable (0o300, ACLs)."""
    from utils import storage_migration as storage_migration_module

    config_manager, _source_root, target_root = _overwrite_migration(tmp_path)

    def _crash_before_move(_source, _destination):
        raise KeyboardInterrupt("simulated process loss")

    monkeypatch.setattr(storage_migration_module, "_move_entry_keeping_mode", _crash_before_move)
    with pytest.raises(KeyboardInterrupt):
        run_pending_storage_migration(config_manager)
    monkeypatch.undo()

    def _cannot_list(*_args, **_kwargs):
        raise PermissionError("cannot list the original target")

    monkeypatch.setattr(storage_migration_module, "_holds_only_own_publish_reservation", _cannot_list)
    _stop_after_recovery(monkeypatch, storage_migration_module)
    retry = run_pending_storage_migration(config_manager)

    assert retry["error_code"] == "stop_after_recovery"
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "healthy"


@pytest.mark.unit
def test_no_replace_rename_blocked_by_seccomp_falls_back(tmp_path, monkeypatch):
    import ctypes
    import errno

    from utils import storage_migration as storage_migration_module

    def _blocked(_source, _target):
        ctypes.set_errno(errno.EPERM)
        return -1

    monkeypatch.setattr(storage_migration_module, "_native_no_replace_rename", lambda: _blocked)
    source = tmp_path / "source.json"
    source.write_text("source", encoding="utf-8")

    assert storage_migration_module._rename_no_replace(source, tmp_path / "target.json") is False
    assert source.read_text(encoding="utf-8") == "source"


@pytest.mark.unit
@pytest.mark.skipif(os.name != "posix", reason="the reservation is the POSIX directory path")
def test_directory_publish_prefers_the_no_replace_rename(tmp_path, monkeypatch):
    from utils import storage_migration as storage_migration_module

    staged = tmp_path / "staged"
    staged.mkdir()
    (staged / "facts.json").write_bytes(b"{}")
    target = tmp_path / "target"

    def _no_reservation(*_args, **_kwargs):
        raise AssertionError("the mkdir reservation is only the fallback")

    def _no_replace(source, destination):
        os.rename(source, destination)
        return True

    monkeypatch.setattr(storage_migration_module, "_rename_no_replace", _no_replace)
    monkeypatch.setattr(storage_migration_module.os, "mkdir", _no_reservation)

    storage_migration_module._publish_without_overwrite(staged, target)

    assert (target / "facts.json").read_bytes() == b"{}"


@pytest.mark.unit
def test_migrated_entry_content_ignores_noise_and_empty_directories(tmp_path):
    from utils import storage_migration as storage_migration_module

    root = tmp_path / "N.E.K.O"
    (root / "pngtuber" / "Alice" / "frames").mkdir(parents=True)
    (root / "pngtuber" / ".DS_Store").write_bytes(b"finder")
    (root / "runtimes" / "__pycache__").mkdir(parents=True)
    (root / "runtimes" / "__pycache__" / "x.pyc").write_bytes(b"pyc")
    assert storage_migration_module.root_has_migrated_entry_content(root) is False

    (root / "pngtuber" / "Alice" / "frames" / "idle.png").write_bytes(b"png")
    assert storage_migration_module.root_has_migrated_entry_content(root) is True



@pytest.mark.unit
@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_rebased_workshop_config_keeps_its_mode(tmp_path):
    """The rewrite replaces the file with one created 0600; the published
    config must keep the mode it had."""
    import json

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    workshop_file = source_root / "config" / "workshop_config.json"
    workshop_file.write_text(json.dumps({"user_mod_folder": str(source_root / "mods")}), encoding="utf-8")
    workshop_file.chmod(0o644)
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is True, result
    published = target_root / "config" / "workshop_config.json"
    assert json.loads(published.read_text(encoding="utf-8"))["user_mod_folder"] == str((target_root / "mods").resolve())
    assert published.stat().st_mode & 0o777 == 0o644


@pytest.mark.unit
def test_recovery_keeps_an_empty_entry_created_after_the_interruption(tmp_path, monkeypatch):
    """Stopped before any reservation was recorded (Windows never reserves;
    POSIX needs none where the kernel has a no-replace rename): an empty
    entry at the target since was created by someone else."""
    from utils import storage_migration as storage_migration_module

    config_manager, target_root = _start_migration_into_empty_target(tmp_path)
    _crash_while_publishing(monkeypatch, config_manager, lambda staged, target, _reserved: None)
    (target_root / "memory").mkdir()

    _stop_after_recovery(monkeypatch, storage_migration_module)
    stopped = run_pending_storage_migration(config_manager)

    assert stopped["error_code"] == "stop_after_recovery"
    assert (target_root / "memory").is_dir()



def _crash_publishing_memory_after_config(tmp_path, monkeypatch):
    """Fresh target; config is published and recorded, then the process dies
    while publishing memory."""
    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("migrated", encoding="utf-8")
    (source_root / "memory").mkdir()
    (source_root / "memory" / "facts.json").write_bytes(b"{}")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    original_publish = storage_migration_module._publish_without_overwrite

    def _crash_on_memory(staged, target, **kwargs):
        if Path(staged).name == "memory":
            raise KeyboardInterrupt("simulated process loss")
        original_publish(staged, target, **kwargs)

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _crash_on_memory)
    with pytest.raises(KeyboardInterrupt):
        run_pending_storage_migration(config_manager)
    monkeypatch.undo()
    return config_manager, target_root


@pytest.mark.unit
def test_recovery_keeps_a_published_target_written_since(tmp_path, monkeypatch):
    """A sync client wrote into the published config while the app was down;
    rolling back would delete that write."""
    config_manager, target_root = _crash_publishing_memory_after_config(tmp_path, monkeypatch)
    (target_root / "config" / "characters.json").write_text("written since", encoding="utf-8")

    retry = run_pending_storage_migration(config_manager)

    assert retry["error_code"] == "migration_publish_conflict"
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "written since"


@pytest.mark.unit
def test_recovery_still_rolls_back_an_unchanged_published_target(tmp_path, monkeypatch):
    from utils import storage_migration as storage_migration_module

    config_manager, target_root = _crash_publishing_memory_after_config(tmp_path, monkeypatch)

    _stop_after_recovery(monkeypatch, storage_migration_module)
    retry = run_pending_storage_migration(config_manager)

    assert retry["error_code"] == "stop_after_recovery"
    assert not (target_root / "config").exists()


@pytest.mark.unit
def test_recovery_stops_when_target_and_backup_are_both_gone(tmp_path, monkeypatch):
    """Moved into the backup, then the backup was lost: the original is gone
    and a retry must not treat it as never touched."""
    import shutil

    from utils import storage_migration as storage_migration_module

    config_manager, _source_root, target_root = _overwrite_migration(tmp_path)
    original_move = storage_migration_module._move_entry_keeping_mode

    def _crash_after_move(source, destination):
        original_move(source, destination)
        raise KeyboardInterrupt("simulated process loss")

    monkeypatch.setattr(storage_migration_module, "_move_entry_keeping_mode", _crash_after_move)
    with pytest.raises(KeyboardInterrupt):
        run_pending_storage_migration(config_manager)
    monkeypatch.undo()
    (backup,) = (target_root / ".smtx").glob("*/backup/config")
    shutil.rmtree(backup)

    retry = run_pending_storage_migration(config_manager)

    assert retry["error_code"] == "migration_rollback_required"
    assert list((target_root / ".smtx").glob("*/stage/config"))


@pytest.mark.unit
def test_kept_target_config_withholds_evidence_for_an_entry_copied_into_the_target(tmp_path):
    """The target lacks workshop, so it is copied over; the kept target
    config still points at the source's workshop, which cleanup must keep."""
    import json

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "workshop" / "mods").mkdir(parents=True)
    (source_root / "workshop" / "mods" / "item.txt").write_bytes(b"mod")
    for root in (source_root, target_root):
        (root / "config").mkdir(parents=True)
    (source_root / "config" / "workshop_config.json").write_text("{}", encoding="utf-8")
    (target_root / "config" / "workshop_config.json").write_text(
        json.dumps({"user_mod_folder": str(source_root / "workshop" / "mods")}), encoding="utf-8"
    )
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="legacy",
    )

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is True, result
    assert (target_root / "workshop" / "mods" / "item.txt").read_bytes() == b"mod"
    assert "workshop" not in result["payload"]["copied_entries"]


@pytest.mark.unit
def test_migrated_entry_content_counts_a_transaction_backup(tmp_path):
    from utils import storage_migration as storage_migration_module

    root = tmp_path / "N.E.K.O"
    backup = root / "avatar_tools" / ".local-12345678-1234-4123-8123-123456789abc.backup"
    backup.mkdir(parents=True)

    assert storage_migration_module.root_has_migrated_entry_content(root, ["avatar_tools"]) is True


@pytest.mark.unit
@pytest.mark.skipif(os.name != "posix", reason="POSIX names may be any bytes")
def test_manifest_accepts_a_name_that_is_not_utf8(tmp_path):
    from utils import storage_migration as storage_migration_module

    entry = tmp_path / "memory"
    entry.mkdir()
    with open(os.path.join(os.fsencode(entry), b"\xff-imported.bin"), "wb") as stream:
        stream.write(b"asset")

    manifest = storage_migration_module.snapshot_runtime_entry(entry)

    assert manifest["file_count"] == 1
    assert storage_migration_module.snapshot_runtime_entry(entry) == manifest


@pytest.mark.unit
@pytest.mark.skipif(os.name != "posix", reason="only POSIX exposes a change time")
def test_metadata_fingerprint_sees_a_rewrite_that_restored_the_mtime(tmp_path):
    import time

    from utils import storage_migration as storage_migration_module

    entry = tmp_path / "memory"
    entry.mkdir()
    facts = entry / "facts.json"
    facts.write_bytes(b"aaaa")
    before_stat = facts.stat()
    before = storage_migration_module._metadata_fingerprint(entry)
    time.sleep(0.02)
    facts.write_bytes(b"bbbb")
    os.utime(facts, ns=(before_stat.st_atime_ns, before_stat.st_mtime_ns))

    assert storage_migration_module._metadata_fingerprint(entry) != before


@pytest.mark.unit
def test_recovery_keeps_a_target_written_before_its_publish_was_recorded(tmp_path, monkeypatch):
    """Moved in, then written to by another program, and the process stopped
    before the publish was recorded: the staged copy is gone, so only the
    staged manifest can show the target is no longer that copy."""
    from utils import storage_migration as storage_migration_module

    config_manager, _source_root, target_root = _overwrite_migration(tmp_path)
    original_publish = storage_migration_module._publish_without_overwrite

    def _publish_then_written_then_crash(staged, target, **kwargs):
        original_publish(staged, target, **kwargs)
        (Path(target) / "characters.json").write_text("written since", encoding="utf-8")
        raise KeyboardInterrupt("simulated process loss")

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _publish_then_written_then_crash)
    with pytest.raises(KeyboardInterrupt):
        run_pending_storage_migration(config_manager)
    monkeypatch.undo()

    retry = run_pending_storage_migration(config_manager)

    assert retry["error_code"] == "migration_publish_conflict"
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "written since"
    backups = list((target_root / ".smtx").glob("*/backup/config/characters.json"))
    assert [backup.read_text(encoding="utf-8") for backup in backups] == ["healthy"]



@pytest.mark.unit
def test_anchor_cleanup_stays_available_for_an_entry_left_under_its_private_name(tmp_path):
    """The last migrated entry of the anchor root was renamed by a cleanup
    that stopped: the cleanup must stay available to put it back."""
    anchor_root = tmp_path / "anchor" / "N.E.K.O"
    current_root = tmp_path / "current" / "N.E.K.O"
    anchor_root.mkdir(parents=True)
    current_root.mkdir(parents=True)
    (anchor_root / "state").mkdir()

    def _available():
        return is_retained_root_cleanup_available(
            anchor_root,
            current_root=current_root,
            anchor_root=anchor_root,
            target_root=current_root,
            require_exists=True,
            allow_anchor_root=True,
        )

    assert not _available()
    (anchor_root / ".neko-cleanup-memory-0123456789ab").mkdir()
    assert _available()
    (anchor_root / ".neko-cleanup-memory-0123456789ab").rename(anchor_root / ".neko-cleanup-notanentry-0123456789ab")
    assert not _available()



@pytest.mark.unit
def test_policy_that_cannot_be_looked_up_is_not_taken_as_absent(tmp_path, monkeypatch):
    """A policy file an ACL hides is not "never written": it may already
    select the target, so the publish must not be rolled back."""
    from utils import storage_migration as storage_migration_module
    from utils.storage_policy import get_storage_policy_path

    config_manager, _source_root, target_root = _overwrite_migration(tmp_path)

    def _lost_during_policy_commit(*_args, **_kwargs):
        raise KeyboardInterrupt("simulated process loss while committing the policy")

    monkeypatch.setattr(storage_migration_module, "save_storage_policy", _lost_during_policy_commit)
    with pytest.raises(KeyboardInterrupt):
        run_pending_storage_migration(config_manager)
    monkeypatch.undo()

    policy_path = get_storage_policy_path(config_manager)
    original_lstat = os.lstat

    def _lstat(path, *args, **kwargs):
        if Path(path) == policy_path:
            raise PermissionError(13, "access denied", str(path))
        return original_lstat(path, *args, **kwargs)

    monkeypatch.setattr(storage_migration_module, "load_storage_policy", lambda *_a, **_k: None)
    monkeypatch.setattr(os, "lstat", _lstat)
    try:
        result = run_pending_storage_migration(config_manager)
    finally:
        monkeypatch.undo()

    assert result["error_code"] == "migration_commit_ambiguous"
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "new"


@pytest.mark.unit
def test_reused_target_entry_appearing_before_publish_is_not_replaced(tmp_path, monkeypatch):
    """Reusing a target makes its entries authoritative: one a sync client
    creates after staging must not be swapped for the source copy."""
    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    for root in (source_root, target_root):
        (root / "config").mkdir(parents=True)
        (root / "config" / "characters.json").write_text("same", encoding="utf-8")
    (source_root / "memory").mkdir()
    (source_root / "memory" / "facts.json").write_text("source", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="legacy",
    )
    original_persist = storage_migration_module._persist_migration_payload

    def _target_entry_appears_at_verifying(*args, **kwargs):
        if kwargs.get("status") == storage_migration_module.STORAGE_MIGRATION_STATUS_VERIFYING:
            (target_root / "memory").mkdir(exist_ok=True)
            (target_root / "memory" / "facts.json").write_text("synced in", encoding="utf-8")
        return original_persist(*args, **kwargs)

    monkeypatch.setattr(storage_migration_module, "_persist_migration_payload", _target_entry_appears_at_verifying)

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is False
    assert result["error_code"] == "target_changed_during_migration"
    assert (target_root / "memory" / "facts.json").read_text(encoding="utf-8") == "synced in"


@pytest.mark.unit
@pytest.mark.skipif(os.name == "nt", reason="Windows publishes without a reservation or link")
def test_recovery_keeps_a_hard_link_written_through_before_recovery(tmp_path, monkeypatch):
    """Linked in, the staged name not yet removed, then written to through
    the target: both names show the write, so only the staged manifest can
    show the file is no longer the staged copy."""
    config_manager, target_root = _start_migration_into_empty_target(tmp_path, memory_as_file=True)
    _crash_while_publishing(monkeypatch, config_manager, lambda staged, target, _reserved: os.link(staged, target))
    with open(target_root / "memory", "ab") as stream:
        stream.write(b" + written since")

    run_pending_storage_migration(config_manager)

    assert (target_root / "memory").read_bytes() == b"memory file + written since"



@pytest.mark.unit
def test_v1_checkpoint_keeps_the_transaction_id_it_is_given(tmp_path, monkeypatch):
    """A v1 checkpoint has no txid. The one an upgraded attempt uses must be
    in the checkpoint before its transaction exists, or the next launch
    looks under another id and strands the first attempt's copies."""
    from utils import storage_migration as storage_migration_module

    config_manager, _source_root, target_root = _overwrite_migration(tmp_path)
    v1_payload = dict(load_storage_migration(config_manager))
    v1_payload["version"] = 1
    v1_payload.pop("txid", None)
    save_storage_migration(config_manager, v1_payload)
    original_publish = storage_migration_module._publish_without_overwrite

    def _crash_after_publish(staged, target, **kwargs):
        original_publish(staged, target, **kwargs)
        raise KeyboardInterrupt("simulated process loss")

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _crash_after_publish)
    with pytest.raises(KeyboardInterrupt):
        run_pending_storage_migration(config_manager)
    monkeypatch.undo()

    txid = load_storage_migration(config_manager).get("txid")
    assert txid
    assert [path.name for path in (target_root / ".smtx").iterdir()] == [txid[:12]]

    _stop_after_recovery(monkeypatch, storage_migration_module)
    retry = run_pending_storage_migration(config_manager)

    assert retry["error_code"] == "stop_after_recovery"
    # The interrupted publish was found and rolled back: the original target is back.
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "healthy"
    assert not (target_root / ".smtx").exists()



@pytest.mark.unit
def test_reused_target_config_changed_after_staging_is_not_replaced(tmp_path, monkeypatch):
    """The reused target's config matched the source and was staged for the
    path rewrite; a sync client changing it meanwhile must stop the
    migration instead of having the change replaced by the staged copy."""
    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    for root in (source_root, target_root):
        (root / "config").mkdir(parents=True)
        (root / "config" / "characters.json").write_text("same", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="legacy",
    )
    original_persist = storage_migration_module._persist_migration_payload

    def _config_changed_at_verifying(*args, **kwargs):
        if kwargs.get("status") == storage_migration_module.STORAGE_MIGRATION_STATUS_VERIFYING:
            (target_root / "config" / "characters.json").write_text("synced in", encoding="utf-8")
        return original_persist(*args, **kwargs)

    monkeypatch.setattr(storage_migration_module, "_persist_migration_payload", _config_changed_at_verifying)

    result = run_pending_storage_migration(config_manager)

    assert result["error_code"] == "target_changed_during_migration"
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "synced in"



@pytest.mark.unit
def test_an_unlistable_stage_counts_as_diverged(tmp_path, monkeypatch):
    """Recovery cannot tell what the stage holds; it may hold the only copy
    of an entry gone from the source, so the transaction must be kept."""
    from utils import storage_migration as storage_migration_module

    source_root = tmp_path / "source"
    transaction_root = tmp_path / "tx"
    (transaction_root / "stage").mkdir(parents=True)
    source_root.mkdir()
    original_iterdir = Path.iterdir

    def _iterdir(self):
        if self == transaction_root / "stage":
            raise PermissionError(13, "listing denied", str(self))
        return original_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", _iterdir)

    with pytest.raises(StorageMigrationError) as raised:
        storage_migration_module._transaction_entries_diverged_from_source(
            payload={}, source_root=source_root, transaction_root=transaction_root
        )

    # Its own code: the source is fine, only the stage cannot be read.
    assert raised.value.error_code == "migration_stage_unreadable"


@pytest.mark.unit
def test_an_unlistable_stage_keeps_the_transaction_and_stays_retryable(tmp_path, monkeypatch):
    config_manager, target_root = _crash_publishing_memory_after_config(tmp_path, monkeypatch)
    (stage,) = (target_root / ".smtx").glob("*/stage")
    original_iterdir = Path.iterdir

    def _iterdir(self):
        if self == stage:
            raise PermissionError(13, "listing denied", str(self))
        return original_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", _iterdir)
    retry = run_pending_storage_migration(config_manager)
    monkeypatch.undo()

    assert retry["error_code"] == "migration_stage_unreadable"
    assert retry["payload"]["status"] == "rollback_required"
    assert stage.is_dir()
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "migrated"


@pytest.mark.unit
def test_recorded_staged_entries_are_checked_without_listing_the_stage(tmp_path):
    from utils import storage_migration as storage_migration_module

    source_root = tmp_path / "source"
    source_root.mkdir()
    transaction_root = tmp_path / "tx"  # no stage directory at all

    diverged = storage_migration_module._transaction_entries_diverged_from_source(
        payload={"staged_source_manifests": {"memory": {"kind": "dir"}}},
        source_root=source_root,
        transaction_root=transaction_root,
    )

    assert diverged == ["memory"]



def _checkpoint_marked_restoring(tmp_path, monkeypatch):
    """A rollback that recorded the restore of config: the published copy is
    in the transaction trash, the original still in its backup."""
    from utils import storage_migration as storage_migration_module

    config_manager, _source_root, target_root = _overwrite_migration(tmp_path)
    original_publish = storage_migration_module._publish_without_overwrite

    def _crash_after_publish(staged, target, **kwargs):
        original_publish(staged, target, **kwargs)
        raise KeyboardInterrupt("simulated process loss")

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _crash_after_publish)
    with pytest.raises(KeyboardInterrupt):
        run_pending_storage_migration(config_manager)
    monkeypatch.undo()
    payload = dict(load_storage_migration(config_manager))
    payload["published_entries"] = ["config"]
    payload["publishing_entry"] = ""
    payload["restoring_entries"] = ["config"]
    staged = payload.get("staged_target_manifests") or {}
    payload["copied_entries"] = {
        "config": {"source_manifest": staged.get("config"), "target_manifest": staged.get("config"), "transaction": payload.get("txid")}
    }
    save_storage_migration(config_manager, payload)
    transaction_root = storage_migration_module._transaction_path(target_root, payload["txid"])
    (transaction_root / "trash").mkdir()
    (target_root / "config").rename(transaction_root / "trash" / "config")
    return config_manager, target_root, transaction_root


@pytest.mark.unit
def test_recovery_finishes_a_restore_that_stopped_after_trashing_the_target(tmp_path, monkeypatch):
    """Our own published copy is in the trash; the next recovery must finish
    restoring the backup."""
    from utils import storage_migration as storage_migration_module

    config_manager, target_root, transaction_root = _checkpoint_marked_restoring(tmp_path, monkeypatch)

    _stop_after_recovery(monkeypatch, storage_migration_module)
    retry = run_pending_storage_migration(config_manager)

    assert retry["error_code"] == "stop_after_recovery"
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "healthy"
    assert not transaction_root.exists()


@pytest.mark.unit
def test_recovery_keeps_a_target_recreated_after_the_restore_was_recorded(tmp_path, monkeypatch):
    """Recorded as restoring with the backup still there: the published copy
    already went to the trash, so what is at the target now was put there
    since and must not be deleted -- even when it looks like that copy."""
    import shutil

    config_manager, target_root, transaction_root = _checkpoint_marked_restoring(tmp_path, monkeypatch)
    shutil.copytree(transaction_root / "trash" / "config", target_root / "config")
    (target_root / "config" / "notes.txt").write_text("written since", encoding="utf-8")

    retry = run_pending_storage_migration(config_manager)

    assert retry["error_code"] == "migration_publish_conflict"
    assert (target_root / "config" / "notes.txt").read_text(encoding="utf-8") == "written since"
    assert (transaction_root / "backup" / "config" / "characters.json").read_text(encoding="utf-8") == "healthy"


@pytest.mark.unit
def test_rollback_moves_the_target_whole_into_the_trash_before_recording_the_restore(tmp_path, monkeypatch):
    """Stopping right after the mark must leave the target empty, not half
    removed: a half-removed target could not be told from an outside write."""
    from utils import storage_migration as storage_migration_module

    config_manager, _source_root, target_root = _overwrite_migration(tmp_path)
    original_persist = storage_migration_module._persist_migration_payload

    def _crash_once_published(*args, **kwargs):
        if kwargs.get("status") == "committing":
            raise KeyboardInterrupt("simulated process loss after publish")
        return original_persist(*args, **kwargs)

    monkeypatch.setattr(storage_migration_module, "_persist_migration_payload", _crash_once_published)
    with pytest.raises(KeyboardInterrupt):
        run_pending_storage_migration(config_manager)
    monkeypatch.setattr(storage_migration_module, "_persist_migration_payload", original_persist)
    target_at_mark = []

    def _stop_at_mark(*args, **kwargs):
        if kwargs.get("restoring_entries"):
            target_at_mark.append(os.path.lexists(target_root / "config"))
            raise KeyboardInterrupt("simulated process loss right after the mark")
        return original_persist(*args, **kwargs)

    monkeypatch.setattr(storage_migration_module, "_persist_migration_payload", _stop_at_mark)
    with pytest.raises(KeyboardInterrupt):
        run_pending_storage_migration(config_manager)

    assert target_at_mark == [False]


@pytest.mark.unit
def test_source_entry_appearing_during_staging_stops_the_migration(tmp_path, monkeypatch):
    """Absent when the source was listed, so never staged; committing would
    put the target live without it."""
    from utils import storage_migration as storage_migration_module

    config_manager, source_root, target_root = _overwrite_migration(tmp_path)
    original_copy = storage_migration_module._copy_runtime_entry

    def _copy_then_new_source_entry(source_path, target_path, **kwargs):
        widened = original_copy(source_path, target_path, **kwargs)
        (source_root / "pngtuber").mkdir(exist_ok=True)
        (source_root / "pngtuber" / "new.png").write_bytes(b"png")
        return widened

    monkeypatch.setattr(storage_migration_module, "_copy_runtime_entry", _copy_then_new_source_entry)

    result = run_pending_storage_migration(config_manager)

    assert result["error_code"] == "verification_failed"
    assert "pngtuber" in result["payload"]["error_message"]
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "healthy"



@pytest.mark.unit
def test_source_written_while_publishing_is_rolled_back(tmp_path, monkeypatch):
    """Publishing hashes every target and takes a while; a source written in
    that time must not go live as its older copy."""
    from utils import storage_migration as storage_migration_module

    config_manager, source_root, target_root = _overwrite_migration(tmp_path)
    original_publish = storage_migration_module._publish_without_overwrite

    def _publish_then_source_changes(staged, target, **kwargs):
        original_publish(staged, target, **kwargs)
        (source_root / "config" / "characters.json").write_text("written while publishing", encoding="utf-8")

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _publish_then_source_changes)

    result = run_pending_storage_migration(config_manager)

    assert result["error_code"] == "verification_failed"
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "healthy"
    assert (source_root / "config" / "characters.json").read_text(encoding="utf-8") == "written while publishing"


@pytest.mark.unit
def test_source_entry_gone_while_publishing_keeps_the_published_copy(tmp_path, monkeypatch):
    """The published copy may be the only one left once the source entry is
    gone: keep the transaction for recovery rather than rolling it back."""
    import shutil

    from utils import storage_migration as storage_migration_module

    config_manager, source_root, target_root = _overwrite_migration(tmp_path)
    original_publish = storage_migration_module._publish_without_overwrite

    def _publish_then_source_gone(staged, target, **kwargs):
        original_publish(staged, target, **kwargs)
        shutil.rmtree(source_root / "config")

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _publish_then_source_gone)

    result = run_pending_storage_migration(config_manager)

    assert result["error_code"] == "migration_source_missing"
    assert result["payload"]["status"] == "rollback_required"
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "new"
    backups = list((target_root / ".smtx").glob("*/backup/config/characters.json"))
    assert [backup.read_text(encoding="utf-8") for backup in backups] == ["healthy"]


@pytest.mark.unit
def test_source_entry_gone_after_staging_keeps_the_staged_copy(tmp_path, monkeypatch):
    import shutil

    from utils import storage_migration as storage_migration_module

    config_manager, source_root, target_root = _overwrite_migration(tmp_path)
    original_copy = storage_migration_module._copy_runtime_entry

    def _copy_then_source_gone(source_path, target_path, **kwargs):
        widened = original_copy(source_path, target_path, **kwargs)
        shutil.rmtree(source_path)
        return widened

    monkeypatch.setattr(storage_migration_module, "_copy_runtime_entry", _copy_then_source_gone)

    result = run_pending_storage_migration(config_manager)

    assert result["error_code"] == "migration_source_missing"
    assert list((target_root / ".smtx").glob("*/stage/config/characters.json"))
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "healthy"


@pytest.mark.unit
def test_source_entry_appearing_while_publishing_is_rolled_back(tmp_path, monkeypatch):
    from utils import storage_migration as storage_migration_module

    config_manager, source_root, target_root = _overwrite_migration(tmp_path)
    original_publish = storage_migration_module._publish_without_overwrite

    def _publish_then_new_source_entry(staged, target, **kwargs):
        original_publish(staged, target, **kwargs)
        (source_root / "pngtuber").mkdir(exist_ok=True)
        (source_root / "pngtuber" / "new.png").write_bytes(b"png")

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _publish_then_new_source_entry)

    result = run_pending_storage_migration(config_manager)

    assert result["error_code"] == "verification_failed"
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "healthy"


@pytest.mark.unit
def test_reused_target_entry_removed_before_commit_stops_the_migration(tmp_path, monkeypatch):
    """Reused as the target's own copy rather than staged: if it is gone by
    commit time, switching roots would leave it out."""
    import shutil

    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    for root in (source_root, target_root):
        (root / "config").mkdir(parents=True)
        (root / "config" / "characters.json").write_text("same", encoding="utf-8")
        (root / "memory").mkdir()
        (root / "memory" / "facts.json").write_text("same", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="legacy",
    )
    original_publish = storage_migration_module._publish_without_overwrite

    def _publish_then_reused_entry_gone(staged, target, **kwargs):
        original_publish(staged, target, **kwargs)
        shutil.rmtree(target_root / "memory", ignore_errors=True)

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _publish_then_reused_entry_gone)

    result = run_pending_storage_migration(config_manager)

    assert result["error_code"] == "target_changed_during_migration"



@pytest.mark.unit
def test_authoritative_target_entry_removed_before_commit_stops_the_migration(tmp_path, monkeypatch):
    """A target entry that differs from the source is kept as authoritative
    rather than staged; if it is gone by commit time, the target would go
    live without it."""
    import shutil

    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    for root in (source_root, target_root):
        (root / "config").mkdir(parents=True)
        (root / "config" / "characters.json").write_text("same", encoding="utf-8")
        (root / "memory").mkdir()
    (source_root / "memory" / "facts.json").write_text("source", encoding="utf-8")
    (target_root / "memory" / "facts.json").write_text("target's own", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="legacy",
    )
    original_publish = storage_migration_module._publish_without_overwrite

    def _publish_then_authoritative_entry_gone(staged, target, **kwargs):
        original_publish(staged, target, **kwargs)
        shutil.rmtree(target_root / "memory", ignore_errors=True)

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _publish_then_authoritative_entry_gone)

    result = run_pending_storage_migration(config_manager)

    assert result["error_code"] == "target_changed_during_migration"


@pytest.mark.unit
def test_target_only_entry_removed_before_commit_stops_the_migration(tmp_path, monkeypatch):
    """An entry the source does not have is kept from the target as it is; if
    it is gone by commit time, the target would go live without it."""
    import shutil

    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    for root in (source_root, target_root):
        (root / "config").mkdir(parents=True)
        (root / "config" / "characters.json").write_text("same", encoding="utf-8")
    (target_root / "memory").mkdir()
    (target_root / "memory" / "facts.json").write_text("target only", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="legacy",
    )
    original_publish = storage_migration_module._publish_without_overwrite

    def _publish_then_target_only_entry_gone(staged, target, **kwargs):
        original_publish(staged, target, **kwargs)
        shutil.rmtree(target_root / "memory", ignore_errors=True)

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _publish_then_target_only_entry_gone)

    result = run_pending_storage_migration(config_manager)

    assert result["error_code"] == "target_changed_during_migration"


@pytest.mark.unit
def test_kept_target_config_edited_during_publish_stops_the_migration(tmp_path, monkeypatch):
    """Scanned for paths into the source before publishing; edited afterwards
    to point at the source workshop, which would otherwise be recorded as
    deletable copy evidence."""
    import json

    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    for root in (source_root, target_root):
        (root / "workshop" / "mods").mkdir(parents=True)
        (root / "workshop" / "mods" / "item.txt").write_bytes(b"same")
        (root / "config").mkdir(parents=True)
    (source_root / "config" / "workshop_config.json").write_text("{}", encoding="utf-8")
    (target_root / "config" / "workshop_config.json").write_text(
        json.dumps({"user_mod_folder": str(tmp_path / "elsewhere"), "kept": True}), encoding="utf-8"
    )
    # Only in the source, so something is staged and published.
    (source_root / "memory").mkdir()
    (source_root / "memory" / "facts.json").write_text("{}", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="legacy",
    )
    original_publish = storage_migration_module._publish_without_overwrite

    def _publish_then_config_points_into_source(staged, target, **kwargs):
        original_publish(staged, target, **kwargs)
        (target_root / "config" / "workshop_config.json").write_text(
            json.dumps({"user_mod_folder": str(source_root / "workshop" / "mods"), "kept": True, "edited": 1}),
            encoding="utf-8",
        )

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _publish_then_config_points_into_source)

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is False
    assert result["error_code"] == "target_changed_during_migration"


def _migration_with_game_scores(tmp_path, *, target_scores=None):
    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("new", encoding="utf-8")
    (source_root / "state" / "game_scores").mkdir(parents=True)
    (source_root / "state" / "game_scores" / "badminton_scores.db").write_bytes(b"source scores")
    # Stands for what else lives in state (the storage policy at the anchor).
    (source_root / "state" / "storage_policy.json").write_text("{}", encoding="utf-8")
    if target_scores is not None:
        (target_root / "state" / "game_scores").mkdir(parents=True)
        (target_root / "state" / "game_scores" / "badminton_scores.db").write_bytes(target_scores)
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="custom",
        confirmed_existing_target_content=target_scores is not None,
    )
    return config_manager, source_root, target_root


@pytest.mark.unit
def test_game_scores_move_without_the_rest_of_state(tmp_path):
    config_manager, source_root, target_root = _migration_with_game_scores(tmp_path)

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is True, result
    assert (target_root / "state" / "game_scores" / "badminton_scores.db").read_bytes() == b"source scores"
    assert "state/game_scores" in result["payload"]["copied_entries"]
    assert not (target_root / "state" / "storage_policy.json").exists()
    assert (source_root / "state" / "storage_policy.json").is_file()


@pytest.mark.unit
def test_game_scores_replace_the_targets_own_once_confirmed(tmp_path):
    config_manager, _source_root, target_root = _migration_with_game_scores(tmp_path, target_scores=b"target scores")

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is True, result
    assert (target_root / "state" / "game_scores" / "badminton_scores.db").read_bytes() == b"source scores"


@pytest.mark.unit
def test_game_scores_published_over_a_target_are_rolled_back_with_it(tmp_path, monkeypatch):
    from utils import storage_migration as storage_migration_module

    config_manager, _source_root, target_root = _migration_with_game_scores(tmp_path, target_scores=b"target scores")
    original_publish = storage_migration_module._publish_without_overwrite

    def _publish_then_fail(staged, target, **kwargs):
        original_publish(staged, target, **kwargs)
        if Path(target).name == "game_scores":
            raise RuntimeError("simulated failure after publishing the scores")

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _publish_then_fail)

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is False
    assert (target_root / "state" / "game_scores" / "badminton_scores.db").read_bytes() == b"target scores"
    assert not list(target_root.glob(".smtx/*"))


@pytest.mark.unit
def test_staged_game_scores_count_when_the_stage_is_listed(tmp_path):
    """Recovery lists the stage for entries whose record may not have landed;
    a nested entry sits one level down."""
    from utils import storage_migration as storage_migration_module

    source_root = tmp_path / "source"
    source_root.mkdir()
    transaction_root = tmp_path / "txn"
    (transaction_root / "stage" / "state" / "game_scores").mkdir(parents=True)

    diverged = storage_migration_module._transaction_entries_diverged_from_source(
        payload={},
        source_root=source_root,
        transaction_root=transaction_root,
    )

    assert diverged == ["state/game_scores"]


@pytest.mark.unit
@pytest.mark.skipif(os.name == "nt", reason="needs a symlink in place of state")
def test_game_scores_are_never_published_through_a_linked_state(tmp_path):
    config_manager, _source_root, target_root = _migration_with_game_scores(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    target_root.mkdir(parents=True)
    os.symlink(elsewhere, target_root / "state")

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is False
    # Refused while staging already, before anything is published.
    assert result["error_code"] == "path_link_unsupported"
    assert not any(elsewhere.iterdir())


@pytest.mark.unit
def test_a_migrated_file_is_read_once_from_the_source_and_once_staged(tmp_path, monkeypatch):
    """The copy hashes what it reads and the published copy is the staged one
    verified just before: two full reads per file, not four."""
    from utils import storage_migration as storage_migration_module

    config_manager, target_root = _start_migration_into_empty_target(tmp_path)
    source_root = config_manager.app_docs_dir
    hashed: list[Path] = []
    copied: list[Path] = []
    original_hash = storage_migration_module._hash_regular_file
    original_copy_file = storage_migration_module._copy_regular_file_no_follow

    def _counting_hash(path):
        hashed.append(Path(path))
        return original_hash(path)

    def _counting_copy(source_path, target_path):
        copied.append(Path(source_path))
        return original_copy_file(source_path, target_path)

    monkeypatch.setattr(storage_migration_module, "_hash_regular_file", _counting_hash)
    monkeypatch.setattr(storage_migration_module, "_copy_regular_file_no_follow", _counting_copy)

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is True, result
    assert copied == [source_root / "memory" / "facts.json"]
    assert len(hashed) == 1 and ".smtx" in hashed[0].parts
    evidence = result["payload"]["copied_entries"]["memory"]
    assert evidence["target_manifest"] == storage_migration_module._snapshot_path(target_root / "memory")
    assert evidence["source_manifest"] == evidence["target_manifest"]


@pytest.mark.unit
def test_metadata_fingerprint_sees_a_same_size_rewrite_with_its_mtime_set_back(tmp_path):
    """POSIX ctime and the NTFS change time move on every write and on
    setting the timestamps back; the mtime alone would not show it."""
    import time

    from utils import storage_migration as storage_migration_module

    entry = tmp_path / "memory"
    entry.mkdir()
    data = entry / "facts.json"
    data.write_bytes(b"aaaa")
    before_stat = os.stat(data)
    before = storage_migration_module._metadata_fingerprint(entry)
    time.sleep(0.1)
    with open(data, "r+b") as stream:
        stream.write(b"bbbb")
    os.utime(data, ns=(before_stat.st_atime_ns, before_stat.st_mtime_ns))

    assert os.stat(data).st_mtime_ns == before_stat.st_mtime_ns
    assert storage_migration_module._metadata_fingerprint(entry) != before


@pytest.mark.unit
def test_a_target_written_right_after_publishing_is_not_recorded_as_the_copy(tmp_path, monkeypatch):
    """The evidence describes the staged copy; a write the moment it went live
    (a sync client) would make cleanup trust a copy the target no longer is.
    Caught from metadata, without reading the entry a third time."""
    from utils import storage_migration as storage_migration_module

    config_manager, target_root = _start_migration_into_empty_target(tmp_path)
    original_publish = storage_migration_module._publish_without_overwrite

    def _publish_then_written(staged, target, **kwargs):
        original_publish(staged, target, **kwargs)
        if Path(target).name == "memory":
            (Path(target) / "facts.json").write_bytes(b"{} rewritten")

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _publish_then_written)

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is False
    # Not committed on the staged manifest; and since rolling back would
    # delete that write, it is kept for a person to decide.
    assert result["error_code"] == "migration_publish_conflict"
    assert (target_root / "memory" / "facts.json").read_bytes() == b"{} rewritten"


def _link_directory(link: Path, target: Path) -> None:
    """A directory link: a junction on Windows (no privilege needed), else a symlink."""
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link)


@pytest.mark.unit
def test_migration_refuses_a_nested_source_entry_behind_a_linked_parent(tmp_path):
    """source/state is a link: what lies below it is somewhere else entirely,
    as with a top-level entry that is a link."""
    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("new", encoding="utf-8")
    elsewhere = tmp_path / "elsewhere-state"
    (elsewhere / "game_scores").mkdir(parents=True)
    (elsewhere / "game_scores" / "badminton_scores.db").write_bytes(b"not this root's")
    _link_directory(source_root / "state", elsewhere)
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="custom",
    )

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is False
    assert result["error_code"] == "path_link_unsupported"
    assert not (target_root / "state" / "game_scores").exists()


@pytest.mark.unit
def test_migration_stops_when_it_cannot_tell_whether_an_entry_exists(tmp_path, monkeypatch):
    """state/ without access right now: game_scores may well be there, and
    switching roots without it would leave it behind unannounced."""
    from utils import storage_migration as storage_migration_module

    config_manager, _source_root, target_root = _migration_with_game_scores(tmp_path)
    original_lstat = os.lstat

    def _lstat(path, *args, **kwargs):
        if Path(path).name == "game_scores":
            raise PermissionError(13, "access denied", str(path))
        return original_lstat(path, *args, **kwargs)

    monkeypatch.setattr(storage_migration_module.os, "lstat", _lstat)

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is False
    assert result["error_code"] == "manifest_read_failed"
    assert not (target_root / "config").exists()


@pytest.mark.unit
def test_migration_refuses_a_reused_target_entry_behind_a_linked_parent(tmp_path):
    """Reusing the target, target/state is a link: its game_scores lies outside
    the selected root and is never published, so nothing else would catch it."""
    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    for root in (source_root, target_root):
        (root / "config").mkdir(parents=True)
        (root / "config" / "characters.json").write_text("same", encoding="utf-8")
    (source_root / "state" / "game_scores").mkdir(parents=True)
    (source_root / "state" / "game_scores" / "badminton_scores.db").write_bytes(b"scores")
    elsewhere = tmp_path / "elsewhere-state"
    (elsewhere / "game_scores").mkdir(parents=True)
    (elsewhere / "game_scores" / "badminton_scores.db").write_bytes(b"scores")
    _link_directory(target_root / "state", elsewhere)
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="legacy",
    )

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is False
    assert result["error_code"] == "path_link_unsupported"


@pytest.mark.unit
def test_an_earlier_published_entry_changed_before_commit_stops_the_migration(tmp_path, monkeypatch):
    """config was published and checked; a sync client rewrote it while memory
    was being published. Its recorded manifest no longer describes it."""
    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("new", encoding="utf-8")
    (source_root / "memory").mkdir()
    (source_root / "memory" / "facts.json").write_text("{}", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    original_publish = storage_migration_module._publish_without_overwrite

    def _publish_then_earlier_one_rewritten(staged, target, **kwargs):
        original_publish(staged, target, **kwargs)
        if Path(target).name == "memory":
            (target_root / "config" / "characters.json").write_text("rewritten by a sync client", encoding="utf-8")

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _publish_then_earlier_one_rewritten)

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is False
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "rewritten by a sync client"


@pytest.mark.unit
def test_a_completed_transaction_puts_user_data_from_its_trash_back_before_going(tmp_path):
    """A v1 catch-up stopped right after moving the new root's scaffold aside,
    and a file had arrived in it: the leftover cleanup must not delete it."""
    from utils import storage_migration as storage_migration_module

    config_manager, target_root = _start_migration_into_empty_target(tmp_path)
    assert run_pending_storage_migration(config_manager)["completed"] is True
    txid = "0123456789abcdef0123456789abcdef"
    payload = dict(load_storage_migration(config_manager))
    payload["txid"] = txid
    save_storage_migration(config_manager, payload)
    trashed = storage_migration_module._transaction_path(target_root, txid) / "trash" / "pngtuber"
    trashed.mkdir(parents=True)
    (trashed / "arrived.png").write_bytes(b"new root data")

    run_pending_storage_migration(config_manager)

    assert (target_root / "pngtuber" / "arrived.png").read_bytes() == b"new root data"
    assert not storage_migration_module._transaction_path(target_root, txid).exists()


def _reuse_target_with_memory(tmp_path):
    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    for root in (source_root, target_root):
        (root / "config").mkdir(parents=True)
        (root / "config" / "characters.json").write_text("same", encoding="utf-8")
    (target_root / "memory").mkdir()
    (target_root / "memory" / "facts.json").write_text("target only", encoding="utf-8")
    (source_root / "pngtuber").mkdir()
    (source_root / "pngtuber" / "idle.png").write_bytes(b"png")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="legacy",
    )
    return config_manager, target_root


@pytest.mark.unit
def test_a_reused_target_entry_replaced_by_a_link_before_commit_stops_the_migration(tmp_path, monkeypatch):
    """Taken as is when the migration started, then swapped for a link to
    somewhere else: switching roots would make that outside data live."""
    import shutil

    from utils import storage_migration as storage_migration_module

    config_manager, target_root = _reuse_target_with_memory(tmp_path)
    elsewhere = tmp_path / "elsewhere-memory"
    elsewhere.mkdir()
    (elsewhere / "facts.json").write_text("not this root's", encoding="utf-8")
    original_publish = storage_migration_module._publish_without_overwrite

    def _publish_then_memory_swapped_for_a_link(staged, target, **kwargs):
        original_publish(staged, target, **kwargs)
        if Path(target).name == "pngtuber":
            shutil.rmtree(target_root / "memory")
            _link_directory(target_root / "memory", elsewhere)

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _publish_then_memory_swapped_for_a_link)

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is False
    assert result["error_code"] == "target_changed_during_migration"


@pytest.mark.unit
def test_a_reused_target_entry_that_was_a_link_all_along_is_still_reused(tmp_path):
    """A link the user keeps in the existing root (models elsewhere, say) was
    reusable before; only a change since the start stops the migration."""
    import shutil

    config_manager, target_root = _reuse_target_with_memory(tmp_path)
    elsewhere = tmp_path / "elsewhere-memory"
    shutil.copytree(target_root / "memory", elsewhere)
    shutil.rmtree(target_root / "memory")
    _link_directory(target_root / "memory", elsewhere)

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is True, result


@pytest.mark.unit
def test_a_reused_identical_target_entry_edited_before_commit_stops_the_migration(tmp_path, monkeypatch):
    """memory matched the source and was reused, its manifest taken as copy
    evidence; a sync client then edited it. That evidence must not survive."""
    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    for root in (source_root, target_root):
        (root / "config").mkdir(parents=True)
        (root / "config" / "characters.json").write_text("same", encoding="utf-8")
        (root / "memory").mkdir()
        (root / "memory" / "facts.json").write_text("same facts", encoding="utf-8")
    (source_root / "pngtuber").mkdir()
    (source_root / "pngtuber" / "idle.png").write_bytes(b"png")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="legacy",
    )
    original_publish = storage_migration_module._publish_without_overwrite

    def _publish_then_reused_memory_edited(staged, target, **kwargs):
        original_publish(staged, target, **kwargs)
        if Path(target).name == "pngtuber":
            (target_root / "memory" / "facts.json").write_text("edited by a sync client", encoding="utf-8")

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _publish_then_reused_memory_edited)

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is False
    assert result["error_code"] == "target_changed_during_migration"


@pytest.mark.unit
def test_a_live_config_that_cannot_be_looked_up_references_every_entry(tmp_path, monkeypatch):
    from utils import storage_migration as storage_migration_module

    config_root = tmp_path / "config"
    config_root.mkdir()
    (config_root / "workshop_config.json").write_text("{}", encoding="utf-8")
    original_lstat = os.lstat

    def _lstat(path, *args, **kwargs):
        if Path(path).name == "workshop_config.json":
            raise PermissionError(13, "access denied", str(path))
        return original_lstat(path, *args, **kwargs)

    monkeypatch.setattr(storage_migration_module.os, "lstat", _lstat)

    referenced = storage_migration_module.source_entries_referenced_by_config(
        config_root=config_root, source_root=tmp_path / "old"
    )

    assert referenced == set(storage_migration_module.MIGRATED_RUNTIME_ENTRY_NAMES)


@pytest.mark.unit
def test_a_dropped_failed_checkpoint_still_gets_its_transaction_removed(tmp_path):
    """The failed migration's stage could not be removed (a locked file); the
    checkpoint holding its id is then deleted by the recovery. The next start
    must still find and remove the stage."""
    from utils import storage_migration as storage_migration_module

    config_manager, target_root = _start_migration_into_empty_target(tmp_path)
    txid = "fedcba9876543210fedcba9876543210"
    payload = dict(load_storage_migration(config_manager))
    payload.update({"status": "failed", "txid": txid, "target_root": str(target_root)})
    save_storage_migration(config_manager, payload)
    stage = storage_migration_module._transaction_path(target_root, txid) / "stage" / "memory"
    stage.mkdir(parents=True)
    (stage / "facts.json").write_bytes(b"{}")

    storage_migration_module.delete_storage_migration(config_manager)
    run_pending_storage_migration(config_manager)

    assert not storage_migration_module._transaction_path(target_root, txid).exists()


@pytest.mark.unit
def test_a_replaced_checkpoint_still_gets_its_transaction_removed(tmp_path):
    from utils import storage_migration as storage_migration_module

    config_manager, target_root = _start_migration_into_empty_target(tmp_path)
    txid = "fedcba9876543210fedcba9876543210"
    payload = dict(load_storage_migration(config_manager))
    payload.update({"status": "failed", "txid": txid, "target_root": str(target_root)})
    save_storage_migration(config_manager, payload)
    stage = storage_migration_module._transaction_path(target_root, txid) / "stage"
    stage.mkdir(parents=True)

    other_target = tmp_path / "other-target" / "N.E.K.O"
    create_pending_storage_migration(
        config_manager,
        source_root=config_manager.app_docs_dir,
        target_root=other_target,
        selection_source="recommended",
    )
    run_pending_storage_migration(config_manager)

    assert not storage_migration_module._transaction_path(target_root, txid).exists()


@pytest.mark.unit
def test_an_entry_appearing_in_a_fresh_target_after_staging_stops_the_migration(tmp_path, monkeypatch):
    """The target was empty; a sync client created memory there while config
    was being published. Nobody confirmed replacing it: it must not go into
    the backup and be dropped with the transaction."""
    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("new", encoding="utf-8")
    (source_root / "memory").mkdir()
    (source_root / "memory" / "facts.json").write_text("source facts", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    original_publish = storage_migration_module._publish_without_overwrite

    def _publish_then_memory_appears(staged, target, **kwargs):
        original_publish(staged, target, **kwargs)
        if Path(target).name == "config":
            (target_root / "memory").mkdir()
            (target_root / "memory" / "facts.json").write_text("arrived from a sync client", encoding="utf-8")

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _publish_then_memory_appears)

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is False
    assert result["error_code"] == "target_changed_during_migration"
    assert (target_root / "memory" / "facts.json").read_text(encoding="utf-8") == "arrived from a sync client"


@pytest.mark.unit
def test_rolling_back_a_file_entry_keeps_a_file_recreated_meanwhile(tmp_path, monkeypatch):
    """memory is a file. While the rollback recorded the restore, a sync client
    put a new memory file at the target; putting the backup back must not
    replace it."""
    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    source_root.mkdir(parents=True)
    target_root.mkdir(parents=True)
    (source_root / "memory").write_bytes(b"source memory")
    (target_root / "memory").write_bytes(b"target's original")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="custom",
        confirmed_existing_target_content=True,
    )
    original_persist = storage_migration_module._persist_migration_payload

    def _persist(*args, **kwargs):
        if kwargs.get("status") == "committing":
            raise RuntimeError("simulated failure before committing")
        result = original_persist(*args, **kwargs)
        if kwargs.get("restoring_entries"):
            (target_root / "memory").write_bytes(b"recreated by a sync client")
        return result

    monkeypatch.setattr(storage_migration_module, "_persist_migration_payload", _persist)

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is False
    assert result["error_code"] == "migration_publish_conflict"
    assert (target_root / "memory").read_bytes() == b"recreated by a sync client"
    assert list(target_root.glob(".smtx/*/backup/memory"))[0].read_bytes() == b"target's original"


@pytest.mark.unit
def test_an_entry_appearing_in_the_target_while_staging_stops_the_migration(tmp_path, monkeypatch):
    """The target was empty; a sync client created memory there while config
    was being staged. It was never confirmed for replacing either."""
    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("new", encoding="utf-8")
    (source_root / "memory").mkdir()
    (source_root / "memory" / "facts.json").write_text("source facts", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    original_copy = storage_migration_module._copy_runtime_entry

    def _copy_while_memory_appears(source_path, target_path, **kwargs):
        result = original_copy(source_path, target_path, **kwargs)
        if Path(source_path).name == "config":
            (target_root / "memory").mkdir(parents=True)
            (target_root / "memory" / "facts.json").write_text("arrived from a sync client", encoding="utf-8")
        return result

    monkeypatch.setattr(storage_migration_module, "_copy_runtime_entry", _copy_while_memory_appears)

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is False
    assert result["error_code"] == "target_changed_during_migration"
    assert (target_root / "memory" / "facts.json").read_text(encoding="utf-8") == "arrived from a sync client"


@pytest.mark.unit
def test_a_leftover_record_outlives_a_target_that_is_out_of_reach(tmp_path):
    """The target drive is unplugged at startup: its transaction looks absent,
    but the record is the only way back to it once the drive returns."""
    from utils import storage_migration as storage_migration_module

    config_manager, target_root = _start_migration_into_empty_target(tmp_path)
    txid = "fedcba9876543210fedcba9876543210"
    payload = dict(load_storage_migration(config_manager))
    payload.update({"status": "failed", "txid": txid, "target_root": str(target_root)})
    save_storage_migration(config_manager, payload)
    stage = storage_migration_module._transaction_path(target_root, txid) / "stage"
    stage.mkdir(parents=True)
    storage_migration_module.delete_storage_migration(config_manager)
    unplugged = tmp_path / "unplugged"
    target_root.rename(unplugged)

    storage_migration_module.remove_remembered_transaction_leftovers(config_manager, anchor_root=None)
    unplugged.rename(target_root)
    storage_migration_module.remove_remembered_transaction_leftovers(config_manager, anchor_root=None)

    assert not storage_migration_module._transaction_path(target_root, txid).exists()


@pytest.mark.unit
def test_a_checkpoint_dropped_while_its_target_is_out_of_reach_is_still_remembered(tmp_path):
    from utils import storage_migration as storage_migration_module

    config_manager, target_root = _start_migration_into_empty_target(tmp_path)
    txid = "fedcba9876543210fedcba9876543210"
    payload = dict(load_storage_migration(config_manager))
    payload.update({"status": "failed", "txid": txid, "target_root": str(target_root)})
    save_storage_migration(config_manager, payload)
    (storage_migration_module._transaction_path(target_root, txid) / "stage").mkdir(parents=True)
    unplugged = tmp_path / "unplugged"
    target_root.rename(unplugged)

    storage_migration_module.delete_storage_migration(config_manager)
    unplugged.rename(target_root)
    storage_migration_module.remove_remembered_transaction_leftovers(config_manager, anchor_root=None)

    assert not storage_migration_module._transaction_path(target_root, txid).exists()



def _leftover_with_checkpoint_dropped(tmp_path, txid):
    from utils import storage_migration as storage_migration_module

    config_manager, target_root = _start_migration_into_empty_target(tmp_path)
    payload = dict(load_storage_migration(config_manager))
    payload.update({"status": "failed", "txid": txid, "target_root": str(target_root)})
    save_storage_migration(config_manager, payload)
    (storage_migration_module._transaction_path(target_root, txid) / "stage").mkdir(parents=True)
    return config_manager, target_root


@pytest.mark.unit
def test_an_unreadable_leftover_list_keeps_its_earlier_records(tmp_path, monkeypatch):
    """The list is locked when another record is added: neither the earlier
    record nor the new one may be lost."""
    import json

    from utils import storage_migration as storage_migration_module

    newer_txid = "fedcba9876543210fedcba9876543210"
    config_manager, target_root = _leftover_with_checkpoint_dropped(tmp_path, newer_txid)
    earlier_txid = "0123456789abcdef0123456789abcdef"
    (storage_migration_module._transaction_path(target_root, earlier_txid) / "stage").mkdir(parents=True)
    storage_migration_module._transaction_leftovers_path(config_manager, anchor_root=None).write_text(
        json.dumps([{"status": "completed", "target_root": str(target_root), "txid": earlier_txid}]),
        encoding="utf-8",
    )
    leftovers_path = storage_migration_module._transaction_leftovers_path(config_manager, anchor_root=None)
    real_read_json = storage_migration_module.read_json

    def _locked(path, *args, **kwargs):
        if Path(path) == leftovers_path:
            raise PermissionError(13, "locked by a sync client")
        return real_read_json(path, *args, **kwargs)

    monkeypatch.setattr(storage_migration_module, "read_json", _locked)
    storage_migration_module.delete_storage_migration(config_manager)
    monkeypatch.undo()
    storage_migration_module.remove_remembered_transaction_leftovers(config_manager, anchor_root=None)

    assert not storage_migration_module._transaction_path(target_root, earlier_txid).exists()
    assert not storage_migration_module._transaction_path(target_root, newer_txid).exists()
    assert not list(leftovers_path.parent.glob("storage_migration_leftovers*"))


@pytest.mark.unit
def test_a_corrupt_leftover_list_is_put_aside_before_being_rewritten(tmp_path):
    from utils import storage_migration as storage_migration_module

    txid = "fedcba9876543210fedcba9876543210"
    config_manager, target_root = _leftover_with_checkpoint_dropped(tmp_path, txid)
    leftovers_path = storage_migration_module._transaction_leftovers_path(config_manager, anchor_root=None)
    leftovers_path.write_text("{not json", encoding="utf-8")

    storage_migration_module.delete_storage_migration(config_manager)

    kept = list(leftovers_path.parent.glob("storage_migration_leftovers.json.corrupt-*"))
    assert len(kept) == 1 and kept[0].read_text(encoding="utf-8") == "{not json"
    storage_migration_module.remove_remembered_transaction_leftovers(config_manager, anchor_root=None)
    assert not storage_migration_module._transaction_path(target_root, txid).exists()



@pytest.mark.unit
def test_a_confirmed_target_entry_edited_during_staging_is_not_replaced(tmp_path, monkeypatch):
    """The user confirmed replacing the target's memory; a sync client edited
    it while config was being staged. That edit must not go into the backup
    and be dropped with it."""
    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("new", encoding="utf-8")
    (source_root / "memory").mkdir()
    (source_root / "memory" / "facts.json").write_text("source facts", encoding="utf-8")
    (target_root / "memory").mkdir(parents=True)
    (target_root / "memory" / "facts.json").write_text("target facts", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="custom",
        confirmed_existing_target_content=True,
    )
    original_copy = storage_migration_module._copy_runtime_entry

    def _copy_while_memory_is_edited(source_path, target_path, **kwargs):
        result = original_copy(source_path, target_path, **kwargs)
        if Path(source_path).name == "config":
            (target_root / "memory" / "facts.json").write_text("edited by a sync client", encoding="utf-8")
        return result

    monkeypatch.setattr(storage_migration_module, "_copy_runtime_entry", _copy_while_memory_is_edited)

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is False
    assert result["error_code"] == "target_changed_during_migration"
    assert (target_root / "memory" / "facts.json").read_text(encoding="utf-8") == "edited by a sync client"


@pytest.mark.unit
def test_a_record_lands_beside_the_list_when_the_list_cannot_be_replaced(tmp_path, monkeypatch):
    """The list reads fine but cannot be replaced (a scanner holds it): the
    checkpoint is dropped anyway, so the record must still be kept."""
    from utils import storage_migration as storage_migration_module

    txid = "fedcba9876543210fedcba9876543210"
    config_manager, target_root = _leftover_with_checkpoint_dropped(tmp_path, txid)
    leftovers_path = storage_migration_module._transaction_leftovers_path(config_manager, anchor_root=None)
    real_write = storage_migration_module.atomic_write_json

    def _held_open(path, *args, **kwargs):
        if Path(path) == leftovers_path:
            raise PermissionError(13, "held open by a scanner")
        return real_write(path, *args, **kwargs)

    monkeypatch.setattr(storage_migration_module, "atomic_write_json", _held_open)
    storage_migration_module.delete_storage_migration(config_manager)
    monkeypatch.undo()
    storage_migration_module.remove_remembered_transaction_leftovers(config_manager, anchor_root=None)

    assert not storage_migration_module._transaction_path(target_root, txid).exists()


@pytest.mark.unit
def test_side_records_are_merged_even_when_the_list_is_malformed(tmp_path):
    """A list of the wrong shape must not keep the records beside it hidden."""
    import json

    from utils import storage_migration as storage_migration_module

    txid = "fedcba9876543210fedcba9876543210"
    config_manager, target_root = _leftover_with_checkpoint_dropped(tmp_path, txid)
    leftovers_path = storage_migration_module._transaction_leftovers_path(config_manager, anchor_root=None)
    leftovers_path.write_text('{"not": "a list"}', encoding="utf-8")
    storage_migration_module._transaction_leftover_side_path(leftovers_path, txid).write_text(
        json.dumps([{"status": "failed", "target_root": str(target_root), "txid": txid}]),
        encoding="utf-8",
    )

    storage_migration_module.remove_remembered_transaction_leftovers(config_manager, anchor_root=None)

    assert not storage_migration_module._transaction_path(target_root, txid).exists()
    kept = list(leftovers_path.parent.glob("storage_migration_leftovers.json.corrupt-*"))
    assert len(kept) == 1 and kept[0].read_text(encoding="utf-8") == '{"not": "a list"}'



@pytest.mark.unit
def test_a_published_copy_is_kept_when_a_file_inside_its_source_is_removed(tmp_path, monkeypatch):
    """memory was published; then a sync client removed one of its files from
    the source. The published copy may be that file's only one: no rollback."""
    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("new", encoding="utf-8")
    (source_root / "memory").mkdir()
    (source_root / "memory" / "facts.json").write_text("facts", encoding="utf-8")
    (source_root / "memory" / "recent.json").write_text("recent", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    original_publish = storage_migration_module._publish_without_overwrite

    def _publish_then_a_file_goes(staged, target, **kwargs):
        original_publish(staged, target, **kwargs)
        if Path(target).name == "memory":
            (source_root / "memory" / "facts.json").unlink()

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _publish_then_a_file_goes)

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is False
    assert result["error_code"] == "migration_source_missing"
    assert (target_root / "memory" / "facts.json").read_text(encoding="utf-8") == "facts"


@pytest.mark.unit
def test_a_leftover_catch_up_trash_that_is_a_link_is_left_alone(tmp_path):
    """The trash of a finished catch-up's transaction was replaced by a link:
    nothing is pulled in from where it points."""
    from utils import storage_migration as storage_migration_module

    config_manager, target_root = _start_migration_into_empty_target(tmp_path)
    txid = "fedcba9876543210fedcba9876543210"
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "pngtuber").mkdir(parents=True)
    (elsewhere / "pngtuber" / "someone_elses.png").write_bytes(b"not ours")
    transaction_root = storage_migration_module._transaction_path(target_root, txid)
    transaction_root.mkdir(parents=True)
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(elsewhere), str(transaction_root / "trash"))
    else:
        os.symlink(elsewhere, transaction_root / "trash")

    storage_migration_module._remove_completed_transaction_leftover(
        {"status": "completed", "target_root": str(target_root), "txid": txid}
    )

    assert (elsewhere / "pngtuber" / "someone_elses.png").read_bytes() == b"not ours"
    assert not os.path.lexists(target_root / "pngtuber")


@pytest.mark.unit
@pytest.mark.parametrize("interrupted", ["before", "empty", "complete", "partial"])
def test_unrecorded_hobby_stage_keeps_nonempty_copies_outside_the_transaction(
    tmp_path, monkeypatch, interrupted,
):
    from utils import storage_migration as migration

    manager, target = _start_migration_into_empty_target(tmp_path)
    source = manager.app_docs_dir
    name = "companion/hobbies"
    original = source / name / "book.sqlite3"
    original.parent.mkdir(parents=True)
    original.write_bytes(b"complete work")
    copy = migration._copy_and_verify_entry
    reader = tuple(entry for entry in migration.MIGRATED_RUNTIME_ENTRY_NAMES if entry != name)

    def stop_during_copy(src, dst, **kwargs):
        if src != source / name:
            return copy(src, dst, **kwargs)
        if interrupted == "complete":
            copy(src, dst, **kwargs)
        elif interrupted != "before":
            dst.mkdir(parents=True)
            if interrupted == "partial":
                (dst / original.name).write_bytes(b"part")
        raise KeyboardInterrupt("interrupted during staging")

    with monkeypatch.context() as writer:
        writer.setattr(migration, "MIGRATED_RUNTIME_ENTRY_NAMES", (*reader, name))
        writer.setattr(migration, "_copy_and_verify_entry", stop_during_copy)
        with pytest.raises(KeyboardInterrupt, match="during staging"):
            run_pending_storage_migration(manager)
    monkeypatch.setattr(migration, "MIGRATED_RUNTIME_ENTRY_NAMES", reader)
    checkpoint = load_storage_migration(manager)
    assert name not in checkpoint["staged_source_manifests"]
    transaction = Path(migration.migration_transaction_root(checkpoint))
    result = run_pending_storage_migration(manager)
    assert result["error_code"] == "migration_requires_newer_version"
    assert not transaction.exists()
    paths = result["payload"].get("retained_hobby_paths", [])
    if interrupted in {"complete", "partial"}:
        kept, = paths
        assert Path(kept).parent == target / "companion"
        expected = b"part" if interrupted == "partial" else b"complete work"
        assert (Path(kept) / original.name).read_bytes() == expected
    else:
        assert not paths
    assert original.read_bytes() == b"complete work"
    assert not (target / name).exists()


@pytest.mark.unit
def test_hobby_rescue_rejects_an_unexpected_entry_before_reading_contents(tmp_path, monkeypatch):
    from utils import storage_migration as migration

    _, target = _start_migration_into_empty_target(tmp_path)
    txid = "f2" * 16
    entry = "companion/hobbies"
    leftover = migration._transaction_path(target, txid) / "trash" / entry
    leftover.parent.mkdir(parents=True)
    leftover.write_bytes(b"not a directory")
    inspected = []
    has_content = migration._tree_has_user_file

    def observe(path, **kwargs):
        inspected.append(path)
        return has_content(path, **kwargs)

    monkeypatch.setattr(migration, "_tree_has_user_file", observe)
    migration._remove_completed_transaction_leftover(
        {"status": "completed", "target_root": str(target), "txid": txid}
    )
    assert leftover not in inspected
    assert leftover.read_bytes() == b"not a directory"
    assert not (target / entry).exists()


@pytest.mark.unit
def test_a_leftover_catch_up_trash_with_a_linked_parent_is_left_alone(tmp_path):
    """trash/state is a link: state/game_scores below it is not ours."""
    from utils import storage_migration as storage_migration_module

    config_manager, target_root = _start_migration_into_empty_target(tmp_path)
    txid = "fedcba9876543210fedcba9876543210"
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "game_scores").mkdir(parents=True)
    (elsewhere / "game_scores" / "someone_elses.db").write_bytes(b"not ours")
    trash_root = storage_migration_module._transaction_path(target_root, txid) / "trash"
    trash_root.mkdir(parents=True)
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(elsewhere), str(trash_root / "state"))
    else:
        os.symlink(elsewhere, trash_root / "state")

    storage_migration_module._remove_completed_transaction_leftover(
        {"status": "completed", "target_root": str(target_root), "txid": txid}
    )

    assert (elsewhere / "game_scores" / "someone_elses.db").read_bytes() == b"not ours"
    assert not os.path.lexists(target_root / "state" / "game_scores")



@pytest.mark.unit
def test_a_file_restore_stopped_between_link_and_unlink_is_finished(tmp_path, monkeypatch):
    """Restoring a file links the backup into place, then unlinks the backup.
    Stopped in between, both names are the original: the next launch must
    finish the restore, not report a conflict forever."""
    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    source_root.mkdir(parents=True)
    target_root.mkdir(parents=True)
    (source_root / "memory").write_bytes(b"source memory")
    (target_root / "memory").write_bytes(b"target's original")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="custom",
        confirmed_existing_target_content=True,
    )
    original_persist = storage_migration_module._persist_migration_payload
    original_publish = storage_migration_module._publish_without_overwrite

    def _persist(*args, **kwargs):
        if kwargs.get("status") == "committing":
            raise RuntimeError("simulated failure before committing")
        return original_persist(*args, **kwargs)

    def _publish(staged, target, **kwargs):
        if Path(staged).parent.name == "backup":
            os.link(staged, target)
            raise RuntimeError("stopped between link and unlink")
        return original_publish(staged, target, **kwargs)

    monkeypatch.setattr(storage_migration_module, "_persist_migration_payload", _persist)
    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _publish)
    first = run_pending_storage_migration(config_manager)
    assert first["completed"] is False
    monkeypatch.undo()

    result = run_pending_storage_migration(config_manager)

    assert result.get("error_code") != "migration_publish_conflict", result
    assert result["completed"] is True, result
    assert (target_root / "memory").read_bytes() == b"source memory"



@pytest.mark.unit
def test_a_confirmed_target_entry_edited_as_it_is_moved_into_the_backup_is_put_back(tmp_path, monkeypatch):
    """The target's memory passed its check, then was edited while the
    checkpoint was written, before the move: the backup holds the edit, and
    the migration must stop and put it back rather than drop it."""
    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "memory").mkdir(parents=True)
    (source_root / "memory" / "facts.json").write_text("source facts", encoding="utf-8")
    (target_root / "memory").mkdir(parents=True)
    (target_root / "memory" / "facts.json").write_text("target facts", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="custom",
        confirmed_existing_target_content=True,
    )
    original_persist = storage_migration_module._persist_migration_payload
    original_publish = storage_migration_module._publish_without_overwrite
    published = []

    def _persist(*args, **kwargs):
        result = original_persist(*args, **kwargs)
        if kwargs.get("publishing_entry") == "memory" and kwargs.get("publishing_target_existed"):
            (target_root / "memory" / "facts.json").write_text("edited by a sync client", encoding="utf-8")
        return result

    def _publish(staged, target, **kwargs):
        if Path(staged).parent.name == "stage":
            published.append(Path(target).name)
        return original_publish(staged, target, **kwargs)

    monkeypatch.setattr(storage_migration_module, "_persist_migration_payload", _persist)
    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _publish)

    result = run_pending_storage_migration(config_manager)

    # Stopped as soon as the move showed it, before the source copy went out.
    assert "memory" not in published

    assert result["completed"] is False
    assert result["error_code"] == "target_changed_during_migration"
    assert (target_root / "memory" / "facts.json").read_text(encoding="utf-8") == "edited by a sync client"


@pytest.mark.unit
def test_a_published_file_is_kept_when_its_source_becomes_a_directory(tmp_path, monkeypatch):
    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    source_root.mkdir(parents=True)
    (source_root / "memory").write_bytes(b"only these bytes")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    original_publish = storage_migration_module._publish_without_overwrite

    def _publish_then_source_becomes_a_directory(staged, target, **kwargs):
        original_publish(staged, target, **kwargs)
        if Path(target).name == "memory":
            (source_root / "memory").unlink()
            (source_root / "memory").mkdir()

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _publish_then_source_becomes_a_directory)

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is False
    assert result["error_code"] == "migration_source_missing"
    assert (target_root / "memory").read_bytes() == b"only these bytes"


@pytest.mark.unit
def test_a_leftover_catch_up_under_a_linked_transaction_parent_is_left_alone(tmp_path):
    """.smtx itself is a link: everything below it looks real, but is not ours."""
    import shutil

    from utils import storage_migration as storage_migration_module

    config_manager, target_root = _start_migration_into_empty_target(tmp_path)
    txid = "fedcba9876543210fedcba9876543210"
    elsewhere = tmp_path / "elsewhere"
    transaction_name = storage_migration_module._transaction_path(target_root, txid).name
    (elsewhere / transaction_name / "trash" / "pngtuber").mkdir(parents=True)
    (elsewhere / transaction_name / "trash" / "pngtuber" / "someone_elses.png").write_bytes(b"not ours")
    smtx = storage_migration_module._transaction_path(target_root, txid).parent
    shutil.rmtree(smtx, ignore_errors=True)
    smtx.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(elsewhere), str(smtx))
    else:
        os.symlink(elsewhere, smtx)

    storage_migration_module._remove_completed_transaction_leftover(
        {"status": "completed", "target_root": str(target_root), "txid": txid}
    )

    assert (elsewhere / transaction_name / "trash" / "pngtuber" / "someone_elses.png").read_bytes() == b"not ours"
    assert not os.path.lexists(target_root / "pngtuber")


@pytest.mark.unit
def test_a_linked_workshop_config_counts_as_referencing_every_entry(tmp_path):
    from utils import storage_migration as storage_migration_module

    config_root = tmp_path / "config"
    config_root.mkdir()
    elsewhere = tmp_path / "workshop_config_elsewhere.json"
    elsewhere.write_text("{}", encoding="utf-8")
    try:
        os.symlink(elsewhere, config_root / "workshop_config.json")
    except OSError:
        pytest.skip("creating a file symlink needs extra privileges here")

    referenced = storage_migration_module.source_entries_referenced_by_config(
        config_root=config_root, source_root=tmp_path / "old-root"
    )

    assert referenced == set(storage_migration_module.MIGRATED_RUNTIME_ENTRY_NAMES)


@pytest.mark.unit
def test_a_backup_written_to_before_committing_is_put_back(tmp_path, monkeypatch):
    """A handle still open on the target's memory wrote to it after it was
    moved into the backup: committing would drop that write with the
    transaction, so the migration stops and puts the backup back."""
    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "memory").mkdir(parents=True)
    (source_root / "memory" / "facts.json").write_text("source facts", encoding="utf-8")
    (target_root / "memory").mkdir(parents=True)
    (target_root / "memory" / "facts.json").write_text("target facts", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="custom",
        confirmed_existing_target_content=True,
    )
    original_publish = storage_migration_module._publish_without_overwrite

    def _publish_then_the_backup_is_written(staged, target, **kwargs):
        original_publish(staged, target, **kwargs)
        if Path(target).name == "memory":
            backup = list(target_root.glob(".smtx/*/backup/memory/facts.json"))[0]
            backup.write_text("written through an open handle", encoding="utf-8")

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _publish_then_the_backup_is_written)

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is False
    assert result["error_code"] == "target_changed_during_migration"
    assert (target_root / "memory" / "facts.json").read_text(encoding="utf-8") == "written through an open handle"



@pytest.mark.unit
def test_a_backup_written_to_while_committing_keeps_its_transaction(tmp_path, monkeypatch):
    """After the last check, while the completion was being recorded, a handle
    still open on the target's original memory wrote to it in the backup: the
    transaction must stay, now and on later launches."""
    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "memory").mkdir(parents=True)
    (source_root / "memory" / "facts.json").write_text("source facts", encoding="utf-8")
    (target_root / "memory").mkdir(parents=True)
    (target_root / "memory" / "facts.json").write_text("target facts", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="custom",
        confirmed_existing_target_content=True,
    )
    original_persist = storage_migration_module._persist_migration_payload

    def _persist(*args, **kwargs):
        if kwargs.get("status") == "completed":
            backup = list(target_root.glob(".smtx/*/backup/memory/facts.json"))[0]
            backup.write_text("written through an open handle", encoding="utf-8")
        return original_persist(*args, **kwargs)

    monkeypatch.setattr(storage_migration_module, "_persist_migration_payload", _persist)
    result = run_pending_storage_migration(config_manager)
    monkeypatch.undo()

    assert result["completed"] is True
    kept = list(target_root.glob(".smtx/*/backup/memory/facts.json"))
    assert len(kept) == 1 and kept[0].read_text(encoding="utf-8") == "written through an open handle"
    run_pending_storage_migration(config_manager)
    assert kept[0].read_text(encoding="utf-8") == "written through an open handle"
    storage_migration_module.delete_storage_migration(config_manager)
    storage_migration_module.remove_remembered_transaction_leftovers(config_manager, anchor_root=None)
    assert kept[0].read_text(encoding="utf-8") == "written through an open handle"



@pytest.mark.unit
def test_a_same_sized_rewrite_of_a_file_target_entry_is_noticed(tmp_path, monkeypatch):
    """The target's memory is a file. A sync client rewrote it with other
    bytes of the same size and put the mtime back while the source was being
    staged: replacing it would drop that rewrite with the backup."""
    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    source_root.mkdir(parents=True)
    target_root.mkdir(parents=True)
    (source_root / "memory").write_bytes(b"source memory")
    (target_root / "memory").write_bytes(b"target AAAA")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="custom",
        confirmed_existing_target_content=True,
    )
    original_copy = storage_migration_module._copy_runtime_entry

    def _copy_while_target_is_rewritten(source_path, target_path, **kwargs):
        result = original_copy(source_path, target_path, **kwargs)
        target_file = target_root / "memory"
        before = target_file.stat()
        target_file.write_bytes(b"target BBBB")
        os.utime(target_file, ns=(before.st_atime_ns, before.st_mtime_ns))
        return result

    monkeypatch.setattr(storage_migration_module, "_copy_runtime_entry", _copy_while_target_is_rewritten)

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is False
    assert result["error_code"] == "target_changed_during_migration"
    assert (target_root / "memory").read_bytes() == b"target BBBB"



@pytest.mark.unit
def test_a_published_copy_is_kept_when_a_nested_source_file_becomes_a_directory(tmp_path, monkeypatch):
    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "memory").mkdir(parents=True)
    (source_root / "memory" / "facts.json").write_text("only here", encoding="utf-8")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="recommended",
    )
    original_publish = storage_migration_module._publish_without_overwrite

    def _publish_then_a_file_becomes_a_directory(staged, target, **kwargs):
        original_publish(staged, target, **kwargs)
        if Path(target).name == "memory":
            (source_root / "memory" / "facts.json").unlink()
            (source_root / "memory" / "facts.json").mkdir()

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _publish_then_a_file_becomes_a_directory)

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is False
    assert result["error_code"] == "migration_source_missing"
    assert (target_root / "memory" / "facts.json").read_text(encoding="utf-8") == "only here"


@pytest.mark.unit
def test_a_locked_file_backup_keeps_the_transaction_and_completes(tmp_path, monkeypatch):
    """The original target memory file is locked while the finished migration
    checks its backup: unreadable counts as changed, the transaction stays,
    and the migration still completes."""
    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    source_root.mkdir(parents=True)
    target_root.mkdir(parents=True)
    (source_root / "memory").write_bytes(b"source memory")
    (target_root / "memory").write_bytes(b"target's original")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="custom",
        confirmed_existing_target_content=True,
    )
    original_persist = storage_migration_module._persist_migration_payload
    original_manifest = storage_migration_module._manifest_path
    locked = {"on": False}

    def _persist(*args, **kwargs):
        if kwargs.get("status") == "completed":
            locked["on"] = True
        return original_persist(*args, **kwargs)

    def _manifest(path):
        if locked["on"] and Path(path).parent.name == "backup":
            raise PermissionError(13, "locked by a scanner")
        return original_manifest(path)

    monkeypatch.setattr(storage_migration_module, "_persist_migration_payload", _persist)
    monkeypatch.setattr(storage_migration_module, "_manifest_path", _manifest)

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is True, result
    assert (target_root / "memory").read_bytes() == b"source memory"
    kept = list(target_root.glob(".smtx/*/backup/memory"))
    assert len(kept) == 1 and kept[0].read_bytes() == b"target's original"


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize('from_anchor', [False, True])
async def test_chat_sync_migrates_all_durable_work_with_the_same_device_witness(tmp_path, from_anchor):
    """Moving storage preserves queued originals/deletes without promoting the retained copy."""
    from contextlib import closing
    from dataclasses import asdict
    import hashlib
    import json
    import sqlite3
    from services.chat_sync.ledger import ChatDomain, ChatOriginal
    from services.chat_sync.runtime import DesktopChatSyncRuntime
    from services.chat_sync.source import ChatOriginalSource
    from services.chat_sync.writer import WriterQuarantined, store_connection
    from tests.unit.test_chat_sync_runtime import BINDING, OWNER, UID, capture

    def rows(path, query):
        with closing(sqlite3.connect(path)) as conn:
            return conn.execute(query).fetchall()

    config_manager = (_make_anchor_root_config_manager if from_anchor else _make_config_manager)(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / 'sync-target' / 'N.E.K.O'
    witness = config_manager.local_state_dir / 'chat_sync_writer.json'
    async def no_session():
        return {'logged_in': False}
    runtime = DesktopChatSyncRuntime(source_root / 'chat_sync', no_session, witness_path=witness)
    domain = ChatDomain(OWNER, UID)
    source = ChatOriginalSource(source_root / 'chat_sync' / 'sources.sqlite3')
    runtime.state.activate(runtime.state.prepare_binding(domain), BINDING)
    source.commit(OWNER, UID, 'b' * 32, ChatOriginal('user', 'pending raw 中文🙂'))
    source.commit_unbound(UID, 'c' * 32, ChatOriginal('user', 'local trusted history'))
    reply = json.dumps(asdict(ChatOriginal('assistant', 'local tool reply')), ensure_ascii=False, sort_keys=True,
                       separators=(',', ':'), allow_nan=False)
    with closing(store_connection(source.path)) as conn, conn:
        # Local-only replies saved by an earlier release move with the source file.
        conn.execute('INSERT INTO source_local_replies (record_id,uid,origin,original,original_hash) VALUES (?,?,?,?,?)',
                     ('d' * 32, UID, 'tool', reply, hashlib.sha256(reply.encode('utf-8')).hexdigest()))
    capture(runtime)
    visible_originals = runtime.ledger.visible_originals(domain)
    deletion = runtime.ledger.queue_deletion(domain, ['e' * 32])
    request = {'requestId': 'f' * 32, 'epoch': list(runtime.writer.epoch()), 'canonical': '{}'}
    runtime.state.queue_new_role(UID, request)
    runtime.state.save_choice(UID, True)
    bound_sources = rows(source.path, 'SELECT * FROM source_originals ORDER BY rowid')
    saved_request = runtime.state.new_role(UID)
    await runtime.close()
    originals = {path.name: path.read_bytes() for path in (source_root / 'chat_sync').iterdir() if path.is_file()}
    witness_before = witness.read_bytes()

    create_pending_storage_migration(config_manager, source_root=source_root, target_root=target_root,
                                     selection_source='custom')
    result = run_pending_storage_migration(config_manager)
    assert result['completed'] is True, result
    assert {path.name: path.read_bytes() for path in (target_root / 'chat_sync').iterdir() if path.is_file()} == originals
    assert witness.read_bytes() == witness_before
    assert not (target_root / 'state' / 'chat_sync_writer.json').exists()

    reopened = DesktopChatSyncRuntime(target_root / 'chat_sync', no_session, witness_path=witness)
    try:
        reopened.writer.check()
        assert reopened.state.binding(UID)['enabled']
        assert reopened.state.choices()[UID] is True
        assert reopened.state.new_role(UID) == saved_request
        assert reopened.ledger.visible_originals(domain) == visible_originals
        assert rows(reopened.ledger.path, 'SELECT deletion_id, payload FROM chat_deletions') == [
            (deletion.deletion_id, deletion.payload)]
        moved_source = ChatOriginalSource(target_root / 'chat_sync' / 'sources.sqlite3')
        assert rows(moved_source.path, 'SELECT * FROM source_originals ORDER BY rowid') == bound_sources
        assert moved_source.read_local_replies(moved_source.path, UID)[0]['text'] == 'local tool reply'
        # The retained source is an old snapshot, not another writable device.
        with pytest.raises(WriterQuarantined):
            runtime.writer.check()
    finally:
        await reopened.close()


def _nekopower_with_links(tmp_path):
    """A data root whose NekoPower directory holds what a task agent and a browser leave there."""
    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("new", encoding="utf-8")
    nekopower = source_root / "nekopower"
    nekopower.mkdir()
    (nekopower / "ledger.db").write_bytes(b"ledger")
    (nekopower / "ledger.db-wal").write_bytes(b"not yet in the ledger file")
    (nekopower / "permissions.json").write_text('{"browser": "always"}', encoding="utf-8")
    (nekopower / "browser.json").write_text('{"mode": "own_profile"}', encoding="utf-8")
    # What task agents keep for later commissions, and what a plugin publishes for others.
    space = nekopower / "task_agent_space"
    (space / "projects" / "Budget app" / "reviews").mkdir(parents=True)
    (space / "memory").mkdir()
    (space / "MEMORY.md").write_text("- [Use uv](memory/use-uv.md)\n", encoding="utf-8")
    (space / "memory" / "use-uv.md").write_text("Run Python through uv.", encoding="utf-8")
    (space / "projects" / "Budget app" / "reviews" / "c1.md").write_text("It was done.", encoding="utf-8")
    (source_root / "plugin_shared" / "weather").mkdir(parents=True)
    (source_root / "plugin_shared" / "weather" / "cities.json").write_text("[]", encoding="utf-8")
    # A working directory with a virtual environment: links to an interpreter elsewhere.
    work = nekopower / "task_agents" / "projects" / "_daily" / "sessions" / "c1" / "work"
    work.mkdir(parents=True)
    (work / "notes.txt").write_text("half done", encoding="utf-8")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    _link_directory(work / "venv", elsewhere)
    # The profile of a browser that was killed: its lock is a link.
    profile = nekopower / "browser_profile"
    profile.mkdir()
    (profile / "Preferences").write_text("{}", encoding="utf-8")
    _link_directory(profile / "SingletonLock", elsewhere)
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="custom",
    )
    return config_manager, source_root, target_root


@pytest.mark.unit
def test_links_below_nekopower_do_not_stop_a_migration_and_its_plain_files_move(tmp_path):
    config_manager, source_root, target_root = _nekopower_with_links(tmp_path)

    result = run_pending_storage_migration(config_manager)

    # A link anywhere in a migrated entry stops the whole migration; these are in none.
    assert result["completed"] is True, result
    moved = target_root / "nekopower"
    assert (moved / "ledger.db").read_bytes() == b"ledger"
    assert (moved / "ledger.db-wal").read_bytes() == b"not yet in the ledger file"
    assert (moved / "permissions.json").read_text(encoding="utf-8") == '{"browser": "always"}'
    assert (moved / "browser.json").read_text(encoding="utf-8") == '{"mode": "own_profile"}'
    copied = set(result["payload"]["copied_entries"])
    assert {"nekopower/ledger.db", "nekopower/ledger.db-wal", "nekopower/permissions.json", "nekopower/browser.json"} <= copied
    # A file that is not there (nothing was learned about a model yet) is no entry.
    assert "nekopower/model_capabilities.json" not in copied
    # The task agent space moves whole, and so does what plugins share.
    assert {"nekopower/task_agent_space", "plugin_shared"} <= copied
    assert (moved / "task_agent_space" / "MEMORY.md").read_text(encoding="utf-8") == "- [Use uv](memory/use-uv.md)\n"
    assert (moved / "task_agent_space" / "memory" / "use-uv.md").read_text(encoding="utf-8") == "Run Python through uv."
    assert (moved / "task_agent_space" / "projects" / "Budget app" / "reviews" / "c1.md").is_file()
    assert (target_root / "plugin_shared" / "weather" / "cities.json").read_text(encoding="utf-8") == "[]"
    # The working directories and the browser profile stay in the old root, untouched.
    assert not (moved / "task_agents").exists() and not (moved / "browser_profile").exists()
    assert (source_root / "nekopower" / "task_agents" / "projects" / "_daily" / "sessions" / "c1" / "work" / "notes.txt").is_file()
    assert (source_root / "nekopower" / "browser_profile" / "Preferences").is_file()


# ---------------------------------------------------------------------------
# The ledger and its write-ahead log go together
# ---------------------------------------------------------------------------

_LEDGER = "nekopower/ledger.db"
_LEDGER_LOG = "nekopower/ledger.db-wal"


def _ledger_roots(tmp_path, *, source: dict, target: dict, selection_source: str):
    """Two roots holding the given ``nekopower`` files, and a migration from one to the other pending."""
    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("source", encoding="utf-8")
    (target_root / "config").mkdir(parents=True)
    (target_root / "config" / "characters.json").write_text("target", encoding="utf-8")
    for root, files in ((source_root, source), (target_root, target)):
        for name, content in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_bytes(content)
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source=selection_source,
        confirmed_existing_target_content=selection_source == "custom",
    )
    return config_manager, source_root, target_root


def _ledger_files(root) -> dict:
    return {name: (root / name).read_bytes() for name in (_LEDGER, _LEDGER_LOG) if (root / name).exists()}


@pytest.mark.unit
@pytest.mark.parametrize("target_ledger", [b"the target's ledger", b"the source's ledger"])
def test_a_target_that_keeps_its_ledger_is_not_given_the_log_of_the_sources(tmp_path, target_ledger):
    # The target was used before and closed down in order; the source was killed and left its log.
    source = {_LEDGER: b"the source's ledger", _LEDGER_LOG: b"commits of the source"}
    config_manager, source_root, target_root = _ledger_roots(
        tmp_path, source=source, target={_LEDGER: target_ledger}, selection_source="legacy"
    )

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is True, result
    # The log would be replayed into a database it was never written for: also one that
    # happens to be the same file, whose own log (none) says where it stands.
    assert _ledger_files(target_root) == {_LEDGER: target_ledger}
    assert _LEDGER_LOG not in result["payload"]["copied_entries"]
    assert _ledger_files(source_root) == source


@pytest.mark.unit
def test_a_target_that_keeps_its_ledger_keeps_its_own_log_with_it(tmp_path):
    target = {_LEDGER: b"the target's ledger", _LEDGER_LOG: b"commits of the target"}
    config_manager, _source_root, target_root = _ledger_roots(
        tmp_path,
        source={_LEDGER: b"the source's ledger", _LEDGER_LOG: b"commits of the source"},
        target=target,
        selection_source="legacy",
    )

    assert run_pending_storage_migration(config_manager)["completed"] is True
    assert _ledger_files(target_root) == target


@pytest.mark.unit
@pytest.mark.parametrize("selection_source", ["legacy", "custom"])
def test_a_ledger_that_is_copied_takes_its_log_along(tmp_path, selection_source):
    source = {_LEDGER: b"the source's ledger", _LEDGER_LOG: b"commits of the source"}
    # Confirmed for replacing, the target's pair makes way for the source's; reused, the target has no ledger yet.
    target = {_LEDGER: b"the target's ledger", _LEDGER_LOG: b"commits of the target"} if selection_source == "custom" else {}
    config_manager, _source_root, target_root = _ledger_roots(
        tmp_path, source=source, target=target, selection_source=selection_source
    )

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is True, result
    assert _ledger_files(target_root) == source
    assert {_LEDGER, _LEDGER_LOG} <= set(result["payload"]["copied_entries"])


@pytest.mark.unit
@pytest.mark.parametrize(
    ("selection_source", "source", "target"),
    [
        # Replacing the target's ledger would leave the target's log next to the source's ledger.
        ("custom", {_LEDGER: b"the source's ledger"}, {_LEDGER: b"the target's ledger", _LEDGER_LOG: b"commits of the target"}),
        # A log without its ledger in a reused target: the source's ledger would come to stand next to it.
        ("legacy", {_LEDGER: b"the source's ledger"}, {_LEDGER_LOG: b"commits of nobody knows what"}),
        ("legacy", {_LEDGER: b"the source's ledger", _LEDGER_LOG: b"commits of the source"}, {_LEDGER_LOG: b"commits of nobody knows what"}),
        # Also one of no bytes, when the source has a log that would have to take its place and cannot.
        ("legacy", {_LEDGER: b"the source's ledger", _LEDGER_LOG: b"commits of the source"}, {_LEDGER_LOG: b""}),
    ],
)
def test_a_ledger_is_not_put_next_to_a_log_the_target_left_behind(tmp_path, monkeypatch, selection_source, source, target):
    from utils import storage_migration as storage_migration_module

    config_manager, source_root, target_root = _ledger_roots(
        tmp_path, source=source, target=target, selection_source=selection_source
    )

    def unexpected_copy(*_args, **_kwargs):
        pytest.fail("the conflict must stop the migration before anything is staged")

    monkeypatch.setattr(storage_migration_module, "_copy_and_verify_entry", unexpected_copy)

    result = run_pending_storage_migration(config_manager)

    assert result["error_code"] == "companion_entry_conflict"
    assert _LEDGER_LOG in result["error_message"]
    assert _ledger_files(target_root) == target and _ledger_files(source_root) == source
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "target"


@pytest.mark.unit
def test_a_log_without_its_ledger_is_not_copied(tmp_path):
    config_manager, source_root, target_root = _ledger_roots(
        tmp_path, source={_LEDGER_LOG: b"commits of nobody knows what"}, target={}, selection_source="custom"
    )

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is True, result
    assert _ledger_files(target_root) == {}
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "source"
    assert (source_root / _LEDGER_LOG).is_file()


@pytest.mark.unit
@pytest.mark.parametrize(
    ("selection_source", "target"),
    [
        ("custom", {_LEDGER: b"the target's ledger", _LEDGER_LOG: b""}),
        ("legacy", {_LEDGER_LOG: b""}),
    ],
)
def test_a_log_of_no_bytes_in_the_target_does_not_stop_the_migration(tmp_path, selection_source, target):
    config_manager, _source_root, target_root = _ledger_roots(
        tmp_path, source={_LEDGER: b"the source's ledger"}, target=target, selection_source=selection_source
    )

    result = run_pending_storage_migration(config_manager)

    # Nothing in it could be replayed into the ledger that comes to stand next to it.
    assert result["completed"] is True, result
    assert _ledger_files(target_root) == {_LEDGER: b"the source's ledger", _LEDGER_LOG: b""}


@pytest.mark.unit
@pytest.mark.parametrize(
    ("source_log", "is_evidence"),
    [
        # The log holds commits the identical ledger file in the target does not have.
        (b"commits of the source", False),
        # Nothing in one of no bytes, and nothing where there is none.
        (b"", True),
        (None, True),
    ],
)
def test_a_ledger_the_target_already_has_is_no_proof_of_a_copy_while_its_log_stays_behind(tmp_path, source_log, is_evidence):
    source = {_LEDGER: b"the same ledger"}
    if source_log is not None:
        source[_LEDGER_LOG] = source_log
    config_manager, source_root, target_root = _ledger_roots(
        tmp_path, source=source, target={_LEDGER: b"the same ledger"}, selection_source="legacy"
    )

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is True, result
    assert _ledger_files(target_root) == {_LEDGER: b"the same ledger"}
    assert _ledger_files(source_root) == source
    # Taken for copied, cleanup would delete the source's ledger and leave its log with nothing to be replayed into.
    assert (_LEDGER in result["payload"]["copied_entries"]) is is_evidence
    assert _LEDGER_LOG not in result["payload"]["copied_entries"]


@pytest.mark.unit
@pytest.mark.parametrize("target_before", [{}, {_LEDGER_LOG: b""}], ids=["no log", "a log of no bytes"])
def test_a_log_that_comes_to_be_in_the_target_while_the_source_is_staged_stops_the_migration(
    tmp_path, monkeypatch, target_before
):
    from utils import storage_migration as storage_migration_module

    source = {_LEDGER: b"the source's ledger"}
    config_manager, source_root, target_root = _ledger_roots(
        tmp_path, source=source, target=target_before, selection_source="custom"
    )
    original_copy = storage_migration_module._copy_and_verify_entry

    def _copy_then_a_log_is_put_back(source_entry, staged_entry, **kwargs):
        copied = original_copy(source_entry, staged_entry, **kwargs)
        # A sync client restores the log the target had some time ago.
        (target_root / _LEDGER_LOG).parent.mkdir(parents=True, exist_ok=True)
        (target_root / _LEDGER_LOG).write_bytes(b"commits of nobody knows what")
        return copied

    monkeypatch.setattr(storage_migration_module, "_copy_and_verify_entry", _copy_then_a_log_is_put_back)

    result = run_pending_storage_migration(config_manager)

    # Stopped before anything is published: the source's ledger never stands next to that log.
    assert result["error_code"] == "companion_entry_conflict", result
    assert _LEDGER_LOG in result["error_message"]
    assert _LEDGER not in _ledger_files(target_root)
    assert (target_root / _LEDGER_LOG).read_bytes() == b"commits of nobody knows what"
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "target"
    assert _ledger_files(source_root) == source


@pytest.mark.unit
def test_a_log_that_comes_to_be_in_the_target_while_the_entries_are_published_is_rolled_back(tmp_path, monkeypatch):
    from utils import storage_migration as storage_migration_module

    source = {_LEDGER: b"the source's ledger"}
    config_manager, source_root, target_root = _ledger_roots(tmp_path, source=source, target={}, selection_source="custom")
    original_publish = storage_migration_module._publish_without_overwrite

    def _publish_then_a_log_is_put_back(staged, target, **kwargs):
        original_publish(staged, target, **kwargs)
        (target_root / _LEDGER_LOG).parent.mkdir(parents=True, exist_ok=True)
        (target_root / _LEDGER_LOG).write_bytes(b"commits of nobody knows what")

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _publish_then_a_log_is_put_back)

    result = run_pending_storage_migration(config_manager)

    assert result["error_code"] == "companion_entry_conflict", result
    # What was published is taken back; the roots are not switched to a ledger with a log that is not its own.
    assert _LEDGER not in _ledger_files(target_root)
    assert (target_root / "config" / "characters.json").read_text(encoding="utf-8") == "target"
    assert _ledger_files(source_root) == source


def _crash_publishing_character_cards_after_referenced_workshop(tmp_path, monkeypatch):
    """Keep target config referencing source workshop, publish workshop, then crash on character_cards."""
    import json
    from utils import storage_migration as storage_migration_module

    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-selected" / "N.E.K.O"
    (source_root / "workshop" / "mods").mkdir(parents=True)
    (source_root / "workshop" / "mods" / "item.txt").write_bytes(b"mod")
    (source_root / "character_cards").mkdir(parents=True)
    (source_root / "character_cards" / "cat.json").write_bytes(b"{}")
    for root in (source_root, target_root):
        (root / "config").mkdir(parents=True)
    (source_root / "config" / "workshop_config.json").write_text("{}", encoding="utf-8")
    (target_root / "config" / "workshop_config.json").write_text(
        json.dumps({"user_mod_folder": str(source_root / "workshop" / "mods")}),
        encoding="utf-8",
    )
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="legacy",
    )
    original_publish = storage_migration_module._publish_without_overwrite

    def _crash_on_cards(staged, target, **kwargs):
        if Path(staged).name == "character_cards":
            raise KeyboardInterrupt("simulated process loss")
        original_publish(staged, target, **kwargs)

    monkeypatch.setattr(storage_migration_module, "_publish_without_overwrite", _crash_on_cards)
    with pytest.raises(KeyboardInterrupt):
        run_pending_storage_migration(config_manager)
    monkeypatch.undo()
    return config_manager, source_root, target_root


@pytest.mark.unit
def test_recovery_keeps_published_referenced_entry_written_since(tmp_path, monkeypatch):
    """Published entries omitted from copied_entries must still detect post-publish writes via staged_target_manifests."""
    config_manager, source_root, target_root = _crash_publishing_character_cards_after_referenced_workshop(
        tmp_path, monkeypatch
    )
    (target_root / "workshop" / "mods" / "item.txt").write_bytes(b"post-publish edit")

    retry = run_pending_storage_migration(config_manager)

    assert retry["error_code"] == "migration_publish_conflict", retry
    assert (target_root / "workshop" / "mods" / "item.txt").read_bytes() == b"post-publish edit"
    assert (source_root / "workshop" / "mods" / "item.txt").read_bytes() == b"mod"
    assert list((target_root / ".smtx").iterdir())


@pytest.mark.unit
def test_recovery_rolls_back_unchanged_published_referenced_entry(tmp_path, monkeypatch):
    """Unmodified published entries omitted from copied_entries must roll back cleanly."""
    from utils import storage_migration as storage_migration_module

    config_manager, source_root, target_root = _crash_publishing_character_cards_after_referenced_workshop(
        tmp_path, monkeypatch
    )
    _stop_after_recovery(monkeypatch, storage_migration_module)
    retry = run_pending_storage_migration(config_manager)

    assert retry["error_code"] == "stop_after_recovery", retry
    assert not (target_root / "workshop").exists()
    assert (source_root / "workshop" / "mods" / "item.txt").read_bytes() == b"mod"


@pytest.mark.unit
def test_recovery_fails_closed_when_published_entry_has_no_manifest(tmp_path, monkeypatch):
    """Missing manifest for a published target must raise migration_rollback_required without deleting target."""
    from utils import storage_migration as storage_migration_module

    config_manager, _source_root, target_root = _crash_publishing_character_cards_after_referenced_workshop(
        tmp_path, monkeypatch
    )
    payload = storage_migration_module.load_storage_migration(config_manager)
    assert isinstance(payload, dict)
    payload["copied_entries"].pop("workshop", None)
    payload["staged_target_manifests"].pop("workshop", None)
    storage_migration_module.save_storage_migration(config_manager, payload)

    _stop_after_recovery(monkeypatch, storage_migration_module)
    retry = run_pending_storage_migration(config_manager)

    assert retry["error_code"] == "migration_rollback_required", retry
    assert (target_root / "workshop" / "mods" / "item.txt").read_bytes() == b"mod"


@pytest.mark.unit
def test_self_settings_ledger_and_wal_migrate_together_and_keep_target_pair_intact(tmp_path):
    """self_settings_ledger.db and its -wal move together, skip -shm, and never mix across roots."""
    config_manager = _make_config_manager(tmp_path)
    source_root = config_manager.app_docs_dir
    target_root = tmp_path / "target-self-settings" / "N.E.K.O"
    (source_root / "config").mkdir(parents=True)
    (source_root / "config" / "characters.json").write_text("source", encoding="utf-8")
    (source_root / "self_settings_ledger.db").write_bytes(b"self-ledger")
    (source_root / "self_settings_ledger.db-wal").write_bytes(b"self-wal")
    (source_root / "self_settings_ledger.db-shm").write_bytes(b"self-shm")
    create_pending_storage_migration(
        config_manager,
        source_root=source_root,
        target_root=target_root,
        selection_source="custom",
    )

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is True, result
    assert (target_root / "self_settings_ledger.db").read_bytes() == b"self-ledger"
    assert (target_root / "self_settings_ledger.db-wal").read_bytes() == b"self-wal"
    assert not (target_root / "self_settings_ledger.db-shm").exists()
    assert {"self_settings_ledger.db", "self_settings_ledger.db-wal"} <= set(
        result["payload"]["copied_entries"]
    )

    # When an existing target keeps its own ledger, the source's -wal must not be copied onto it.
    config_manager2, _src2, tgt2 = _ledger_roots(
        tmp_path / "keep-target",
        source={
            "self_settings_ledger.db": b"source-ledger",
            "self_settings_ledger.db-wal": b"source-wal",
        },
        target={"self_settings_ledger.db": b"target-ledger"},
        selection_source="legacy",
    )
    result2 = run_pending_storage_migration(config_manager2)

    assert result2["completed"] is True, result2
    assert (tgt2 / "self_settings_ledger.db").read_bytes() == b"target-ledger"
    assert not (tgt2 / "self_settings_ledger.db-wal").exists()

    # An orphaned non-empty -wal on the target must block copying the source ledger on top of it.
    config_manager3, _src3, tgt3 = _ledger_roots(
        tmp_path / "orphan-wal",
        source={"self_settings_ledger.db": b"source-ledger"},
        target={"self_settings_ledger.db-wal": b"stray-target-wal"},
        selection_source="legacy",
    )
    result3 = run_pending_storage_migration(config_manager3)

    assert result3["completed"] is False, result3
    assert result3["error_code"] == "companion_entry_conflict", result3
    assert not (tgt3 / "self_settings_ledger.db").exists()


@pytest.mark.unit
@pytest.mark.parametrize(
    "restored_target_ledger",
    [b"target-ledger-restored", b"source-ledger"],
    ids=["different-db", "identical-db"],
)
def test_a_ledger_appearing_in_reused_target_mid_staging_stops_source_wal_publication(
    tmp_path, monkeypatch, restored_target_ledger
):
    """If a reused target gains its own ledger mid-staging, the source WAL must not be published beside it."""
    from utils import storage_migration as storage_migration_module

    config_manager, source_root, target_root = _ledger_roots(
        tmp_path,
        source={
            "memory/item.txt": b"mem",
            "self_settings_ledger.db": b"source-ledger",
            "self_settings_ledger.db-wal": b"source-wal",
        },
        target={},
        selection_source="legacy",
    )
    original_copy = storage_migration_module._copy_and_verify_entry

    def _copy_then_target_gains_ledger(source_entry, staged_entry, **kwargs):
        copied = original_copy(source_entry, staged_entry, **kwargs)
        if source_entry == source_root / "memory":
            (target_root / "self_settings_ledger.db").write_bytes(restored_target_ledger)
        return copied

    monkeypatch.setattr(storage_migration_module, "_copy_and_verify_entry", _copy_then_target_gains_ledger)

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is False, result
    assert result["error_code"] == "companion_entry_conflict", result
    assert (target_root / "self_settings_ledger.db").read_bytes() == restored_target_ledger
    assert not (target_root / "self_settings_ledger.db-wal").exists()


@pytest.mark.unit
def test_a_source_wal_appearing_mid_staging_prevents_identical_ledger_copy_evidence(tmp_path, monkeypatch):
    """A source WAL restored during staging must prevent recording copy evidence for the reused identical ledger."""
    from utils import storage_migration as storage_migration_module

    config_manager, source_root, target_root = _ledger_roots(
        tmp_path,
        source={
            "memory/item.txt": b"mem",
            "self_settings_ledger.db": b"same-ledger",
        },
        target={"self_settings_ledger.db": b"same-ledger"},
        selection_source="legacy",
    )
    original_copy = storage_migration_module._copy_and_verify_entry

    def _copy_then_source_gains_wal(source_entry, staged_entry, **kwargs):
        copied = original_copy(source_entry, staged_entry, **kwargs)
        if source_entry == source_root / "memory":
            (source_root / "self_settings_ledger.db-wal").write_bytes(b"late-source-wal")
        return copied

    monkeypatch.setattr(storage_migration_module, "_copy_and_verify_entry", _copy_then_source_gains_wal)

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is True, result
    assert "self_settings_ledger.db" not in result["payload"]["copied_entries"]
    assert "self_settings_ledger.db-wal" not in result["payload"]["copied_entries"]
    assert not (target_root / "self_settings_ledger.db-wal").exists()


@pytest.mark.unit
@pytest.mark.parametrize(
    ("source_wal", "expect_completed"),
    [
        (b"uncheckpointed-source-wal", False),
        (b"", True),
        (None, True),
    ],
    ids=["nonempty-source-wal", "empty-source-wal", "no-source-wal"],
)
def test_target_ledger_vanishing_mid_staging_blocks_only_when_source_has_nonempty_wal(
    tmp_path, monkeypatch, source_wal, expect_completed
):
    """If a reused target loses its ledger mid-staging, publishing the source ledger must stop when a non-empty source WAL was excluded."""
    from utils import storage_migration as storage_migration_module

    source = {
        "memory/item.txt": b"mem",
        "self_settings_ledger.db": b"source-ledger",
    }
    if source_wal is not None:
        source["self_settings_ledger.db-wal"] = source_wal
    config_manager, source_root, target_root = _ledger_roots(
        tmp_path,
        source=source,
        target={"self_settings_ledger.db": b"target-ledger"},
        selection_source="legacy",
    )
    original_copy = storage_migration_module._copy_and_verify_entry

    def _copy_then_target_loses_ledger(source_entry, staged_entry, **kwargs):
        copied = original_copy(source_entry, staged_entry, **kwargs)
        if source_entry == source_root / "memory":
            (target_root / "self_settings_ledger.db").unlink()
        return copied

    monkeypatch.setattr(storage_migration_module, "_copy_and_verify_entry", _copy_then_target_loses_ledger)

    result = run_pending_storage_migration(config_manager)

    assert result["completed"] is expect_completed, result
    if expect_completed:
        assert (target_root / "self_settings_ledger.db").read_bytes() == b"source-ledger"
    else:
        assert result["error_code"] == "verification_failed", result
        assert not (target_root / "self_settings_ledger.db").exists()
