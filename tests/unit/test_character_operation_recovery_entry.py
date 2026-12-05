"""The command-line recovery the container runs before it starts the servers.

``launcher_core.character_operation_recovery`` does for a start without the
launcher what the launcher does before it starts the servers. The data root
here is a hand-made one behind a ``SimpleNamespace`` config manager; no real
``ConfigManager`` is built, and log files go to a temporary directory.
"""

from __future__ import annotations

import json
import logging
import runpy
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import utils.config_manager as config_manager_module
import utils.logger_config as logger_config
from config import APP_NAME
from launcher_core import character_operation_recovery as entry
from services import character_operation_journal as journal_module
from services.character_operation_journal import OPERATION_RENAME, CharacterOperationJournal
from utils.logging_layout import log_filename

ENTRY_MODULE = "launcher_core.character_operation_recovery"


@pytest.fixture(autouse=True)
def log_dir(tmp_path, monkeypatch):
    """Log files under ``tmp_path``; the loggers the entry point configures are put back afterwards."""
    directory = tmp_path / "logs"
    monkeypatch.setattr(logger_config.RobustLoggerConfig, "_get_log_directory", lambda _self: directory)
    # The old-log sweep of a source run also covers the repository's logs/.
    monkeypatch.setattr(logger_config, "_get_development_log_directory", lambda: tmp_path / "dev-logs")
    project_loggers = [logging.getLogger(APP_NAME), logging.getLogger(f"{APP_NAME}.Main")]
    levels = [project_logger.level for project_logger in project_loggers]
    for project_logger in project_loggers:
        # Fresh lists: setting up the logging closes the handlers it replaces.
        monkeypatch.setattr(project_logger, "handlers", [])
        monkeypatch.setattr(project_logger, "propagate", True)
    root = logging.getLogger()
    root_handlers, root_level = list(root.handlers), root.level
    yield directory
    added = {id(handler): handler for project_logger in project_loggers for handler in project_logger.handlers}
    added.update({id(handler): handler for handler in root.handlers if handler not in root_handlers})
    for handler in added.values():
        for configured in (*project_loggers, root):
            configured.removeHandler(handler)
        handler.close()
    for project_logger, level in zip(project_loggers, levels):
        project_logger.setLevel(level)
    root.setLevel(root_level)


def _data_root(tmp_path: Path):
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
    return cm, root


def _interrupted_rename(tmp_path: Path):
    """A data root in the state of a rename killed after the memory move, before the roster was saved."""
    cm, root = _data_root(tmp_path)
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


def _serve_config_manager(monkeypatch, cm) -> list:
    calls = []

    def get_config_manager(*args, **kwargs):
        calls.append((args, kwargs))
        return cm

    monkeypatch.setattr(config_manager_module, "get_config_manager", get_config_manager)
    return calls


def _main_log(log_dir: Path) -> str:
    return (log_dir / log_filename("Main", app_name=APP_NAME)).read_text(encoding="utf-8")


@pytest.mark.unit
def test_pending_rename_is_recovered_and_reported(tmp_path, monkeypatch, capsys, log_dir):
    cm, journal, root = _interrupted_rename(tmp_path)
    calls = _serve_config_manager(monkeypatch, cm)

    assert entry.main() == 0

    # Got the config manager the way the launcher does.
    assert calls == [((APP_NAME,), {"migrate": False})]
    assert (root / "memory" / "Old" / "facts.json").read_text(encoding="utf-8") == "old"
    assert not (root / "memory" / "New").exists()
    assert not journal.path.exists()
    # On the container's console and in the main server's log file, with the time it took.
    for output in (capsys.readouterr().out, _main_log(log_dir)):
        assert "character operation recovery:" in output
        assert "rolled_back" in output
        assert "character operation recovery handled 1 journal(s) in" in output


@pytest.mark.unit
def test_nothing_pending_still_says_the_recovery_ran(tmp_path, monkeypatch, capsys, log_dir):
    cm, _root = _data_root(tmp_path)
    _serve_config_manager(monkeypatch, cm)

    assert entry.main() == 0

    for output in (capsys.readouterr().out, _main_log(log_dir)):
        assert "no interrupted character rename or delete to recover (" in output


@pytest.mark.unit
@pytest.mark.parametrize("failing", ["recovery", "config_manager"])
def test_failure_is_logged_and_the_exit_status_stays_zero(tmp_path, monkeypatch, capsys, log_dir, failing):
    cm, journal, root = _interrupted_rename(tmp_path)

    def boom(*_args, **_kwargs):
        raise RuntimeError("disk unplugged")

    if failing == "recovery":
        _serve_config_manager(monkeypatch, cm)
        monkeypatch.setattr(journal_module, "recover_pending_character_operations", boom)
    else:
        monkeypatch.setattr(config_manager_module, "get_config_manager", boom)

    assert entry.main() == 0

    for output in (capsys.readouterr().out, _main_log(log_dir)):
        assert "character operation recovery could not run" in output
        assert "disk unplugged" in output
    # Nothing was touched: the journal is still there for the next start.
    assert journal.path.exists()
    assert (root / "memory" / "New" / "facts.json").exists()


@pytest.mark.unit
def test_logging_that_cannot_be_set_up_falls_back_to_stdout(tmp_path, monkeypatch, capsys, log_dir):
    cm, journal, root = _interrupted_rename(tmp_path)
    _serve_config_manager(monkeypatch, cm)

    def no_log_file(*_args, **_kwargs):
        raise OSError("read-only volume")

    monkeypatch.setattr(logger_config, "setup_logging", no_log_file)

    assert entry.main() == 0

    captured = capsys.readouterr()
    assert "log file unavailable, logging to stdout only" in captured.err
    assert "rolled_back" in captured.out
    assert (root / "memory" / "Old" / "facts.json").exists()
    assert not journal.path.exists()


@pytest.mark.unit
def test_run_as_a_module_exits_zero_even_when_the_recovery_raises(tmp_path, monkeypatch):
    cm, _journal, _root = _interrupted_rename(tmp_path)
    _serve_config_manager(monkeypatch, cm)

    def boom(*_args, **_kwargs):
        raise RuntimeError("disk unplugged")

    monkeypatch.setattr(journal_module, "recover_pending_character_operations", boom)
    # A fresh run as ``python -m`` does it, without runpy warning about a loaded copy.
    monkeypatch.delitem(sys.modules, ENTRY_MODULE, raising=False)

    with pytest.raises(SystemExit) as exited:
        runpy.run_module(ENTRY_MODULE, run_name="__main__")

    assert exited.value.code == 0
