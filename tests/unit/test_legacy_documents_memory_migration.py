"""Which data root may take over the memory an older version left in Documents.

The migration copies the folders and then deletes them, so it belongs to the
root the user's N.E.K.O runs on and to no other. Deleting is replaced by a
recorder here: no test in this file can remove anything.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from utils.config_manager import ConfigManager
from utils.config_manager.storage_roots import StorageRootsMixin

pytestmark = pytest.mark.unit


class Machine:
    """A made-up user whose Documents folder holds the memory of the default character."""

    def __init__(self, tmp_path: Path) -> None:
        self.appdata = tmp_path / "AppData"
        self.standard_root = self.appdata / "N.E.K.O"
        self.documents_root = tmp_path / "Documents" / "N.E.K.O"
        self.elsewhere = tmp_path / "elsewhere" / "N.E.K.O"
        self.appdata.mkdir()
        self.memory = self.documents_root / "memory" / "YUI"
        self.memory.mkdir(parents=True)
        (self.memory / "facts.json").write_text("[1]", encoding="utf-8")
        self.deleted: list[Path] = []

    def choose_root(self, root: Path) -> None:
        policy = self.standard_root / "state" / "storage_policy.json"
        policy.parent.mkdir(parents=True)
        policy.write_text(
            json.dumps({
                "anchor_root": str(self.standard_root),
                "selected_root": str(root),
                "first_run_completed": True,
            }),
            encoding="utf-8",
        )
        root.mkdir(parents=True, exist_ok=True)

    def migrate(self) -> ConfigManager:
        manager = ConfigManager()
        manager.migrate_config_files()
        assert "YUI" in manager.load_characters()["猫娘"]
        manager.migrate_legacy_documents_memory()
        return manager


@pytest.fixture
def machine(tmp_path, monkeypatch) -> Machine:
    user = Machine(tmp_path)
    for name in ("NEKO_STORAGE_SELECTED_ROOT", "NEKO_STORAGE_ANCHOR_ROOT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(ConfigManager, "_get_standard_data_directory_candidates", lambda self: [user.appdata])
    for name in ("_get_legacy_storage_candidates", "_get_legacy_document_candidates"):
        monkeypatch.setattr(ConfigManager, name, lambda self: [user.documents_root.parent])
    # The suite replaces these on ConfigManager itself: tests/real_root_isolation.py the first, and the
    # session-scoped clean_user_data_dir both, for every test that runs after it on the same worker.
    for name in ("get_legacy_app_root_candidates", "_get_documents_directory"):
        monkeypatch.setattr(ConfigManager, name, getattr(StorageRootsMixin, name))
    monkeypatch.setattr(shutil, "rmtree", lambda path, *args, **kwargs: user.deleted.append(Path(path)))
    return user


@pytest.fixture
def session_wide_root(tmp_path, monkeypatch) -> Path:
    """What clean_user_data_dir leaves on ConfigManager for the rest of the worker once any test used it."""
    root = tmp_path / "session-wide"
    root.mkdir()
    monkeypatch.setattr(ConfigManager, "_get_documents_directory", lambda self: root)
    return root


def test_the_made_up_machine_holds_on_a_worker_with_a_session_wide_root(session_wide_root, machine):
    manager = machine.migrate()

    assert manager.app_docs_dir == machine.standard_root
    assert machine.deleted == [machine.memory]
    assert list(session_wide_root.iterdir()) == []


@pytest.mark.parametrize("with_anchor", [True, False], ids=["both-variables", "selected-root-only"])
@pytest.mark.parametrize("runs_in_documents", [True, False], ids=["data-in-documents", "no-policy"])
def test_a_process_on_a_root_of_its_own_leaves_the_users_memory(
    machine, tmp_path, monkeypatch, with_anchor, runs_in_documents
):
    if runs_in_documents:
        machine.choose_root(machine.documents_root)
    private = tmp_path / "private"
    private.mkdir()
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(private))
    if with_anchor:
        monkeypatch.setenv("NEKO_STORAGE_ANCHOR_ROOT", str(private))

    manager = machine.migrate()

    assert manager.app_docs_dir == private
    assert machine.deleted == []
    assert not (manager.memory_dir / "YUI").exists()


@pytest.mark.parametrize("from_launcher", [True, False])
@pytest.mark.parametrize("custom_root", [True, False])
def test_the_users_own_root_takes_over_the_old_memory(machine, monkeypatch, custom_root, from_launcher):
    root = machine.elsewhere if custom_root else machine.standard_root
    if custom_root:
        machine.choose_root(root)
    if from_launcher:
        monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(root))
        monkeypatch.setenv("NEKO_STORAGE_ANCHOR_ROOT", str(machine.standard_root))

    manager = machine.migrate()

    assert manager.app_docs_dir == root
    assert (root / "memory" / "YUI" / "facts.json").read_text(encoding="utf-8") == "[1]"
    assert machine.deleted == [machine.memory]


@pytest.mark.parametrize(
    "content",
    ["{", "{}", '{"selected_root": ""}', None],
    ids=["broken", "no-selected-root", "empty-selected-root", "unreadable"],
)
def test_a_policy_that_cannot_be_read_is_not_taken_for_no_choice(machine, monkeypatch, content):
    # N.E.K.O falls back to the default root here, though the user may have chosen Documents.
    policy = machine.standard_root / "state" / "storage_policy.json"
    if content is None:
        policy.mkdir(parents=True)
    else:
        policy.parent.mkdir(parents=True)
        policy.write_text(content, encoding="utf-8")
    # An empty path resolves to the working directory.
    monkeypatch.chdir(machine.standard_root)

    manager = machine.migrate()

    assert manager.app_docs_dir == machine.standard_root
    assert machine.deleted == []
    assert not (manager.memory_dir / "YUI").exists()
