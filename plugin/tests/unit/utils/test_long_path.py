from __future__ import annotations

import os
from pathlib import Path
import stat
from types import SimpleNamespace
import zipfile

import pytest

from plugin.utils import long_path
from plugin.utils.long_path import (
    extract_zip_long,
    is_symlink_or_junction,
    replace_long,
    rmtree_long,
    to_long_path,
)

pytestmark = pytest.mark.plugin_unit


def test_to_long_path_passthrough_on_non_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(long_path, "_is_windows", lambda: False)
    sample = Path("/tmp/a/b/c")
    assert to_long_path(sample) is sample
    assert to_long_path("/tmp/raw") == "/tmp/raw"


def test_to_long_path_windows_formats_drive_unc_and_existing_prefixes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(long_path, "_is_windows", lambda: True)

    assert to_long_path("C:\\foo\\bar") == "\\\\?\\C:\\foo\\bar"
    assert to_long_path("C:/foo/bar/../baz") == "\\\\?\\C:\\foo\\baz"
    assert to_long_path("\\\\server\\share\\dir\\file.txt") == (
        "\\\\?\\UNC\\server\\share\\dir\\file.txt"
    )
    assert to_long_path("//server/share/a/../b") == "\\\\?\\UNC\\server\\share\\b"
    assert to_long_path("\\\\?\\C:\\already\\long") == "\\\\?\\C:\\already\\long"
    assert to_long_path("\\\\?\\UNC\\srv\\shr\\x") == "\\\\?\\UNC\\srv\\shr\\x"
    assert to_long_path("\\\\.\\pipe\\neko") == "\\\\.\\pipe\\neko"


def _make_deep_subpath(root: Path, depth: int = 8, seg_len: int = 40) -> Path:
    cur = root
    for i in range(depth):
        cur = cur / f"seg_{i:02d}_{'a' * (seg_len - 7)}"
    return cur


def test_rmtree_long_removes_deep_and_readonly_tree(tmp_path: Path) -> None:
    tree_root = tmp_path / "deep-tree"
    deep_dir = _make_deep_subpath(tree_root)
    os.makedirs(to_long_path(deep_dir), exist_ok=True)
    deep_file = deep_dir / "readonly_payload.txt"
    with open(to_long_path(deep_file), "wb") as fp:
        fp.write(b"secret")
    os.chmod(to_long_path(deep_file), stat.S_IREAD)

    assert len(str(deep_file)) > 260
    assert os.path.exists(to_long_path(deep_file))

    rmtree_long(tree_root)
    assert not tree_root.exists()

    # ignore_errors=True is safe on nonexistent paths.
    rmtree_long(tree_root, ignore_errors=True)


def test_replace_long_replaces_deep_path_atomically(tmp_path: Path) -> None:
    deep_dir = _make_deep_subpath(tmp_path / "replace-root")
    os.makedirs(to_long_path(deep_dir), exist_ok=True)
    src = deep_dir / "source_file.tmp"
    dst = deep_dir / "target_file.bin"
    assert len(str(dst)) > 260

    with open(to_long_path(dst), "wb") as fp:
        fp.write(b"old")
    with open(to_long_path(src), "wb") as fp:
        fp.write(b"new-content")

    replace_long(src, dst)
    assert not os.path.exists(to_long_path(src))
    with open(to_long_path(dst), "rb") as fp:
        assert fp.read() == b"new-content"


def test_extract_zip_long_extracts_deep_paths_and_subsets(tmp_path: Path) -> None:
    archive_path = tmp_path / "deep.zip"
    deep_rel = "/".join(f"dir_{i:02d}_{'x' * 35}" for i in range(8)) + "/leaf.txt"
    with zipfile.ZipFile(archive_path, "w") as zf:
        zf.writestr("empty_dir/", "")
        zf.writestr("top.txt", "hello")
        zf.writestr(deep_rel, "deep-value")

    dest = tmp_path / "out"
    result = extract_zip_long(archive_path, dest)
    assert result == dest.resolve()

    extracted_deep = dest.joinpath(*deep_rel.split("/"))
    assert len(str(extracted_deep)) > 260
    assert os.path.isdir(to_long_path(dest / "empty_dir"))
    with open(to_long_path(extracted_deep), "rb") as fp:
        assert fp.read() == b"deep-value"

    # Also accepts an open ZipFile and explicit members list.
    subset_dest = tmp_path / "subset"
    with zipfile.ZipFile(archive_path, "r") as zf:
        extract_zip_long(zf, subset_dest, members=["top.txt"])
    assert (subset_dest / "top.txt").read_text(encoding="utf-8") == "hello"
    assert not (subset_dest / "empty_dir").exists()

    rmtree_long(dest)


@pytest.mark.parametrize(
    "bad_name",
    [
        "../escape.txt",
        "safe/../../escape.txt",
        "/etc/passwd",
        "\\windows\\system32\\cmd.exe",
        "C:/evil.txt",
    ],
)
def test_extract_zip_long_rejects_unsafe_member_paths(
    tmp_path: Path,
    bad_name: str,
) -> None:
    archive_path = tmp_path / "bad.zip"
    with zipfile.ZipFile(archive_path, "w") as zf:
        zf.writestr(bad_name, "nope")

    with pytest.raises(ValueError, match="Unsafe"):
        extract_zip_long(archive_path, tmp_path / "dest")


def test_validated_zip_member_parts_rejects_nul_byte() -> None:
    with pytest.raises(ValueError, match="NUL"):
        long_path._validated_zip_member_parts("bad\x00name.txt")


def test_clear_readonly_and_retry_rejects_symlinks_and_parent_at_or_above_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "tree"
    sub = root / "sub"
    sub.mkdir(parents=True)
    file_in_root = root / "top.txt"
    file_in_root.write_text("hi", encoding="utf-8")
    file_in_sub = sub / "nested.txt"
    file_in_sub.write_text("hi", encoding="utf-8")

    chmod_calls: list[tuple[str, int]] = []
    monkeypatch.setattr(long_path.os, "chmod", lambda p, m: chmod_calls.append((str(p), m)))

    # 1. Symlink path: never chmods symlink or parent
    monkeypatch.setattr(long_path.os.path, "islink", lambda p: str(p) == str(file_in_sub))
    with pytest.raises(PermissionError):
        long_path._clear_readonly_and_retry(
            lambda _p: None,
            str(file_in_sub),
            PermissionError("denied"),
            ignore_errors=False,
            root_target=str(root),
        )
    assert chmod_calls == []

    # 2. Failed path directly under root: parent == root (at root) MUST NOT be chmodded
    monkeypatch.setattr(long_path.os.path, "islink", lambda _p: False)
    long_path._clear_readonly_and_retry(
        lambda _p: None,
        str(file_in_root),
        PermissionError("denied"),
        ignore_errors=False,
        root_target=str(root),
    )
    assert [p for p, _ in chmod_calls] == [str(file_in_root)]
    assert chmod_calls[0][1] & (stat.S_IRUSR | stat.S_IWUSR) == (stat.S_IRUSR | stat.S_IWUSR)

    # 3. Failed dir inside sub: chmods dir with S_IRWXU and parent strictly under root
    chmod_calls.clear()
    inner_dir = sub / "inner"
    inner_dir.mkdir()
    long_path._clear_readonly_and_retry(
        lambda _p: None,
        str(inner_dir),
        PermissionError("denied"),
        ignore_errors=False,
        root_target=str(root),
    )
    assert [p for p, _ in chmod_calls] == [str(inner_dir), str(sub)]
    assert (chmod_calls[0][1] & stat.S_IRWXU) == stat.S_IRWXU
    assert (chmod_calls[1][1] & stat.S_IRWXU) == stat.S_IRWXU

    # 4. Failed path IS root: parent is above root -> MUST NOT chmod parent
    chmod_calls.clear()
    long_path._clear_readonly_and_retry(
        lambda _p: None,
        str(root),
        PermissionError("denied"),
        ignore_errors=False,
        root_target=str(root),
    )
    assert [p for p, _ in chmod_calls] == [str(root)]
    assert (chmod_calls[0][1] & stat.S_IRWXU) == stat.S_IRWXU


def test_is_symlink_or_junction_rejects_lx_symlink_and_allows_onedrive_cloud_tag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "entry"
    target.mkdir()

    monkeypatch.setattr(long_path.os.path, "islink", lambda _p: False)
    if hasattr(long_path.os.path, "isjunction"):
        monkeypatch.setattr(long_path.os.path, "isjunction", lambda _p: False)

    # WSL LX symlink reparse tag (IO_REPARSE_TAG_LX_SYMLINK = 0xA000001D) must be rejected.
    lx_stat = SimpleNamespace(
        st_mode=stat.S_IFDIR,
        st_file_attributes=long_path._FILE_ATTRIBUTE_REPARSE_POINT,
        st_reparse_tag=0xA000001D,
    )
    monkeypatch.setattr(long_path.os, "lstat", lambda _p: lx_stat)
    assert is_symlink_or_junction(str(target)) is True

    # Windows OneDrive cloud placeholder tag (0x9000101A) must remain allowed.
    onedrive_stat = SimpleNamespace(
        st_mode=stat.S_IFREG,
        st_file_attributes=long_path._FILE_ATTRIBUTE_REPARSE_POINT,
        st_reparse_tag=0x9000101A,
    )
    monkeypatch.setattr(long_path.os, "lstat", lambda _p: onedrive_stat)
    assert is_symlink_or_junction(str(target)) is False


def test_is_symlink_or_junction_checks_raw_path_islink_before_long_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "raw_link"
    target.write_text("x", encoding="utf-8")

    monkeypatch.setattr(long_path.os.path, "islink", lambda p: str(p) == str(target))
    assert is_symlink_or_junction(str(target)) is True
