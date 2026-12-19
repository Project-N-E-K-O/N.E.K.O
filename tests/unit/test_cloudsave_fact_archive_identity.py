"""Flat and sharded fact archives must describe the same logical Steam snapshot."""

from __future__ import annotations

import json

import pytest

from memory.archive_shards import fact_archive_shard_paths, read_fact_archive_sync
from tests.unit.test_cloudsave_fact_archive_import import NAME, ROWS, _files, _fixture, _restore
from utils import cloudsave_runtime
from utils.archive_layout import ARCHIVE_FILE_MAX_ENTRIES
from utils.cloudsave_runtime.staging import _materialize_facts_archive_bytes


pytestmark = pytest.mark.unit


def _wire(cm):
    return cm.cloudsave_dir / "characters" / NAME / "memory" / "facts_archive.json"


def test_repeated_flat_import_preserves_rows_and_has_a_stable_logical_fingerprint(tmp_path):
    # Keep duplicate copies on either side of a shard boundary, as can happen
    # when an older writer retries an archive commit. Field order is immaterial.
    first = {"id": 1, "text": "first", "created_at": "2026-01-01"}
    copy = dict(reversed(list(first.items())))
    middle = [{"id": str(i), "text": "record"} for i in range(ARCHIVE_FILE_MAX_ENTRIES)]
    anonymous = {"text": "same body without an identity"}
    scoped = [
        {"id": 1, "subject_kind": "participant", "subject_id": subject, "scope": "group:1"}
        for subject in ("alice", "bob")
    ]
    rows = [first, *middle, copy, *scoped, anonymous, anonymous]
    logical = [copy, *middle, *scoped, anonymous, anonymous]
    cm, dst = _fixture(tmp_path)
    wire = _wire(cm)
    original = json.dumps(rows, separators=(",", ":")).encode()
    wire.write_bytes(original)

    for _ in range(2):
        detail = _restore(cm, "single")["detail"]
        assert wire.read_bytes() == original
        assert len(fact_archive_shard_paths(str(dst))) >= 2
        assert read_fact_archive_sync(str(dst), strict=True) == rows
        assert detail["item"]["relation_state"] == "matched"

    cloudsave_runtime.export_cloudsave_character_unit(cm, NAME, overwrite=True)
    canonical = wire.read_bytes()
    assert json.loads(canonical) == logical
    assert (cm.cloudsave_dir / "memory" / NAME / wire.name).read_bytes() == canonical
    assert _restore(cm, "single")["detail"]["item"]["relation_state"] == "matched"
    cloudsave_runtime.export_cloudsave_character_unit(cm, NAME, overwrite=True)
    assert wire.read_bytes() == canonical


@pytest.mark.parametrize("kind", ["single", "full"])
def test_flat_export_and_native_reexport_agree_on_equivalent_facts(tmp_path, kind):
    rows = [ROWS[0], ROWS[0], ROWS[1]]
    cm, dst = _fixture(tmp_path, kind=kind, raw=json.dumps(rows).encode())
    wire = _wire(cm)
    assert json.loads(wire.read_bytes()) == ROWS
    _restore(cm, kind)
    assert read_fact_archive_sync(str(dst), strict=True) == ROWS
    assert _materialize_facts_archive_bytes(dst)[0] == wire.read_bytes()


@pytest.mark.parametrize("replacement", [True, 1.0, 2])
def test_same_identity_with_different_json_values_cannot_be_collapsed(tmp_path, replacement):
    # Python would consider True, 1 and 1.0 equal. The migration format does not.
    rows = [{"id": "shared", "value": 1}, {"id": "shared", "value": replacement}]
    raw = json.dumps(rows, separators=(",", ":")).encode()
    cm, dst = _fixture(tmp_path, raw=raw)
    before = _files(dst)
    assert _wire(cm).read_bytes() == raw
    with pytest.raises(ValueError, match="conflicting archived fact"):
        _restore(cm, "single")
    assert _files(dst) == before
