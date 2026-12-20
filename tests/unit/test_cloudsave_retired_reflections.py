"""A committed reflection archive stays local even if Windows retained its input."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from memory import archive_shards, cold_store
from tests.unit.test_cloudsave_fact_archive_import import NAME, _restore
from tests.unit.test_cloudsave_runtime import _make_config_manager, _write_runtime_state
from utils import cloudsave_runtime
from utils.archive_layout import REFLECTION_ARCHIVE_LEGACY_FILENAME as FLAT


pytestmark = pytest.mark.unit
ORIGINAL = b'[{"id":"old","text":"retired"}]\r\n'


def _source(tmp_path):
    cm = _make_config_manager(tmp_path)
    _write_runtime_state(cm, character_name=NAME)
    flat = Path(cm.memory_dir) / NAME / FLAT
    flat.write_bytes(ORIGINAL)
    return cm, flat


def _retire(flat, monkeypatch):
    folder = flat.parent / "reflection_archive"
    real_remove = archive_shards.os.remove

    def locked(path, *args, **kwargs):
        if Path(path) == flat:
            raise PermissionError("retained input")
        return real_remove(path, *args, **kwargs)

    with monkeypatch.context() as publishing:
        publishing.setattr(archive_shards.os, "remove", locked)
        assert archive_shards.migrate_flat_archive_to_shards_sync(str(flat), str(folder)) == (True, 1, 1)
    assert cold_store.rewrite_rows(str(flat.parent), lambda _: None, kind="reflection")
    assert cold_store.read_full(str(flat.parent), kind="reflection") == []
    assert flat.read_bytes() == ORIGINAL


def _export(cm, kind, now=1000):
    options = {"now_fn": lambda: now, "delete_grace_seconds": 30}
    if kind == "single":
        return cloudsave_runtime.export_cloudsave_character_unit(cm, NAME, overwrite=True, **options)
    return cloudsave_runtime.export_local_cloudsave_snapshot(cm, **options)


def _mirrors(cm):
    return (
        cm.cloudsave_dir / "memory" / NAME / FLAT,
        cm.cloudsave_dir / "characters" / NAME / "memory" / FLAT,
    )


@pytest.mark.parametrize("kind", ["single", "full"])
def test_retired_reflection_never_returns_on_another_device(tmp_path, monkeypatch, kind):
    source, flat = _source(tmp_path / "source")
    _retire(flat, monkeypatch)
    _export(source, kind)
    assert not any(path.exists() for path in _mirrors(source))
    assert FLAT not in cloudsave_runtime._memory_file_hashes_from_root(flat.parent)
    assert flat.read_bytes() == ORIGINAL

    target = _make_config_manager(tmp_path / "target")
    _write_runtime_state(target, character_name=NAME)
    shutil.copytree(source.cloudsave_dir, target.cloudsave_dir, dirs_exist_ok=True)
    _restore(target, kind)
    assert cold_store.read_full(str(Path(target.memory_dir) / NAME), kind="reflection") == []

    # An older client can subsequently restore a different legacy archive.
    changed = ORIGINAL.replace(b"old", b"new")
    flat.write_bytes(changed)
    _export(source, kind)
    assert FLAT in cloudsave_runtime._memory_file_hashes_from_root(flat.parent)
    assert all(path.read_bytes() == changed for path in _mirrors(source))
    shutil.copytree(source.cloudsave_dir, target.cloudsave_dir, dirs_exist_ok=True)
    _restore(target, kind)
    assert (Path(target.memory_dir) / NAME / FLAT).read_bytes() == changed


@pytest.mark.parametrize("kind", ["single", "full"])
def test_retired_reflection_uses_normal_cloud_deletion_grace(tmp_path, monkeypatch, kind):
    cm, flat = _source(tmp_path)
    _export(cm, kind)
    _retire(flat, monkeypatch)
    _export(cm, kind, now=1005)
    assert all(path.read_bytes() == ORIGINAL for path in _mirrors(cm))
    _export(cm, kind, now=1040)
    assert not any(path.exists() for path in _mirrors(cm))
    assert flat.read_bytes() == ORIGINAL
