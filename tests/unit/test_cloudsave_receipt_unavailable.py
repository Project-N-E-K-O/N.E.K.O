"""An unavailable migration receipt must never re-export a retired archive."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from memory.analytics.snapshots import create_snapshot_sync
from memory.long_term_sync import read_views
from tests.unit.test_cloudsave_fact_archive_import import NAME, _files
from tests.unit.test_cloudsave_runtime import _make_config_manager, _write_runtime_state
from utils import archive_layout, cloudsave_runtime
from utils.file_utils import atomic_write_json


pytestmark = pytest.mark.unit


def _retired(directory, kind):
    flat = directory / f"{kind}s_archive.json"
    original = b'[{"id":"old","text":"retired","entity":"master"}]'
    flat.write_bytes(original)
    marker = directory / f"{kind}_archive" / archive_layout.MIGRATION_SENTINEL_FILENAME
    atomic_write_json(marker, {"source": flat.name, "source_sha256": hashlib.sha256(original).hexdigest()})
    return flat, marker


def _deny_receipt(monkeypatch, marker):
    read = archive_layout.read_json_tolerating_replace

    def unavailable(path, **kwargs):
        if Path(path) == marker:
            raise PermissionError("busy migration receipt")
        return read(path, **kwargs)

    monkeypatch.setattr(archive_layout, "read_json_tolerating_replace", unavailable)


@pytest.mark.parametrize("kind", ["fact", "reflection"])
@pytest.mark.parametrize("single", [True, False])
def test_busy_receipt_aborts_cloud_export_without_overwriting_last_backup(tmp_path, monkeypatch, kind, single):
    cm = _make_config_manager(tmp_path)
    _write_runtime_state(cm, character_name=NAME)
    directory = Path(cm.memory_dir) / NAME

    def export():
        if single:
            return cloudsave_runtime.export_cloudsave_character_unit(cm, NAME, overwrite=True)
        return cloudsave_runtime.export_local_cloudsave_snapshot(cm)

    export()
    cloud = _files(cm.cloudsave_dir)
    assert cloud
    flat, marker = _retired(directory, kind)
    local = _files(directory)
    with monkeypatch.context() as busy:
        _deny_receipt(busy, marker)
        with pytest.raises(PermissionError, match="busy migration receipt"):
            export()
    assert _files(cm.cloudsave_dir) == cloud
    assert _files(directory) == local
    export()
    for mirror in (cm.cloudsave_dir / "memory" / NAME, cm.cloudsave_dir / "characters" / NAME / "memory"):
        if kind == "fact":
            assert json.loads((mirror / flat.name).read_bytes()) == []
        else:
            assert not (mirror / flat.name).exists()
    assert _files(directory) == local


@pytest.mark.parametrize("kind", ["fact", "reflection"])
def test_busy_receipt_cannot_publish_compressed_or_portable_snapshot(tmp_path, monkeypatch, kind):
    directory = tmp_path / NAME
    directory.mkdir()
    flat, marker = _retired(directory, kind)
    with monkeypatch.context() as busy:
        _deny_receipt(busy, marker)
        with pytest.raises(PermissionError, match="busy migration receipt"):
            create_snapshot_sync(NAME, memory_dir=tmp_path)
        assert not list((directory / "browser_snapshots").iterdir())
        with pytest.raises(ValueError, match="invalid_long_term_"):
            read_views(directory)

    assert flat.name not in create_snapshot_sync(NAME, memory_dir=tmp_path)["files"]
    views = read_views(directory)
    assert not views["archive"] and not views["coldStubs"]["reflection"]


@pytest.mark.parametrize("kind", ["fact", "reflection"])
def test_export_cannot_treat_a_disappearing_receipt_as_a_fresh_import(tmp_path, monkeypatch, kind):
    flat, marker = _retired(tmp_path, kind)
    read = archive_layout.read_json_tolerating_replace

    def remove_after_stat(path):
        assert Path(path) == marker
        marker.unlink()
        return read(path)

    monkeypatch.setattr(archive_layout, "read_json_tolerating_replace", remove_after_stat)
    with pytest.raises(FileNotFoundError):
        archive_layout.safe_to_export_flat_archive(flat, marker.parent)


@pytest.mark.parametrize("kind", ["fact", "reflection"])
def test_export_distinguishes_absent_foreign_and_unusable_receipts(tmp_path, kind):
    flat, marker = _retired(tmp_path, kind)
    select = archive_layout.safe_to_export_flat_archive
    assert not select(flat, marker.parent)
    for invalid in (b"{", b"null", b"{}", json.dumps({"source": flat.name, "source_sha256": ""}).encode()):
        marker.write_bytes(invalid)
        with pytest.raises(OSError, match="Invalid archive migration"):
            select(flat, marker.parent)
    atomic_write_json(marker, {"source": "other.json"})
    assert select(flat, marker.parent)
    atomic_write_json(marker, {"source": flat.name})
    assert select(flat, marker.parent) == (kind == "fact")
    marker.unlink()
    assert select(flat, marker.parent)
    flat.unlink()
    assert not select(flat, marker.parent)
