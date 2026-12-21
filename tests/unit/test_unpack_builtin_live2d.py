"""Live2D archives use raw UTF-8 names and may omit explicit directory entries."""

import io
import tarfile
from pathlib import Path

import pytest

from scripts.unpack_builtin_live2d import unpack_model


def _bundle(path: Path, extra: tarfile.TarInfo) -> None:
    with tarfile.open(path, "w:gz", format=tarfile.USTAR_FORMAT, encoding="utf-8") as tar:
        marker = tarfile.TarInfo("model/model.moc3")
        marker.size = 3
        marker.mtime = 1
        tar.addfile(marker, io.BytesIO(b"moc"))
        tar.addfile(extra, io.BytesIO(b"{}"))


def test_extracts_utf8_paths_with_a_fresh_marker_and_preserves_existing_files(tmp_path):
    archive = tmp_path / "model.tar.gz"
    dest = tmp_path / "model"
    entry = tarfile.TarInfo("model/expressions/流汗.exp3.json")
    entry.size = 2
    _bundle(archive, entry)
    unpack_model(archive, dest)
    marker = dest / "model.moc3"
    assert marker.stat().st_mtime >= archive.stat().st_mtime
    assert (dest / "expressions/流汗.exp3.json").read_bytes() == b"{}"
    marker.write_bytes(b"custom")
    with pytest.raises(ValueError):
        unpack_model(archive, dest)
    assert marker.read_bytes() == b"custom"


@pytest.mark.parametrize("path", [
    "other/file", "model/../outside", "model/..\\outside", "model/C:/file", "model/CON.txt",
])
def test_invalid_member_cannot_publish_a_partial_model(tmp_path, path):
    archive = tmp_path / "model.tar.gz"
    _bundle(archive, tarfile.TarInfo(path))
    with pytest.raises(ValueError, match="Invalid Live2D archive entry"):
        unpack_model(archive, tmp_path / "model")
    assert list(tmp_path.iterdir()) == [archive]


@pytest.mark.parametrize("kind", [tarfile.SYMTYPE, tarfile.LNKTYPE])
def test_rejects_links_even_when_the_target_is_in_the_model(tmp_path, kind):
    archive = tmp_path / "model.tar.gz"
    link = tarfile.TarInfo("model/link")
    link.type = kind
    link.linkname = "model/model.moc3"
    _bundle(archive, link)
    with pytest.raises(ValueError, match="Invalid Live2D archive entry"):
        unpack_model(archive, tmp_path / "model")
    assert list(tmp_path.iterdir()) == [archive]
