"""Card-face files whose on-disk name differs from the character name only in case.

Windows NTFS and default macOS APFS ignore case but preserve it: with
``YUI.png`` on disk, saving the face of character ``Yui`` writes into
``YUI.png`` and the file keeps its old name. The list endpoints used to
compare names exactly and reported such a file as an orphan.

CI runs on case-sensitive Linux, so the case-insensitive filesystem is
simulated by the ``case_insensitive_faces_dir`` fixture: under the card-face
directory, a path that does not exist exactly is redirected to its existing
case variant for ``os.stat`` / ``os.lstat``, ``open`` and the source of
``os.rename`` / ``os.replace``, which is what NTFS does for lookups,
overwrites, reads and renames (an ``os.replace`` onto a differently-cased
existing entry ends up under the new name). These behaviours, and the
helper's resolve / normalize / case-only rename results, were also checked
once on a real Windows 11 NTFS volume. Tests without the fixture run
on the real (case-sensitive) filesystem.
"""
from __future__ import annotations

import asyncio
import builtins
import contextlib
import importlib
import io
import json
import logging
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from main_routers.shared_state import init_shared_state
from utils.card_face_files import (
    match_card_asset_files,
    normalize_card_asset_path,
    resolve_card_asset_path,
    write_card_asset_beside_leftover,
)
from utils.cloudsave_runtime import bootstrap_local_cloudsave_environment
from utils.config_manager import ConfigManager, ensure_catgirl_character_id


# ---------------------------------------------------------------------------
# Pure matching rules
# ---------------------------------------------------------------------------

@pytest.mark.unit
def test_exact_file_wins_and_unique_case_variant_is_adopted():
    owners = match_card_asset_files(["YUI.png", "Mio.png", "notes.txt"], ["Yui", "Mio"], ".png")
    assert owners == {"Yui": "YUI.png", "Mio": "Mio.png"}


@pytest.mark.unit
def test_two_characters_differing_in_case_keep_their_own_files():
    owners = match_card_asset_files(["YUI.png", "Yui.png"], ["YUI", "Yui"], ".png")
    assert owners == {"YUI": "YUI.png", "Yui": "Yui.png"}


@pytest.mark.unit
def test_case_variant_owned_exactly_by_another_character_is_not_borrowed():
    owners = match_card_asset_files(["YUI.png"], ["YUI", "Yui"], ".png")
    assert owners == {"YUI": "YUI.png"}


@pytest.mark.unit
def test_ambiguous_case_variants_are_not_claimed():
    # Two candidate files for one character, or two characters for one file.
    assert match_card_asset_files(["YUI.png", "yui.png"], ["Yui"], ".png") == {}
    assert match_card_asset_files(["YUI.png"], ["Yui", "yui"], ".png") == {}


@pytest.mark.unit
def test_unicode_normalization_variant_is_matched():
    nfd = "Café"
    nfc = "Café"
    assert match_card_asset_files([f"{nfd}.json"], [nfc], ".json") == {nfc: f"{nfd}.json"}


@pytest.mark.unit
def test_full_case_folding_is_not_treated_as_the_same_name():
    # NTFS / APFS map case per character: "ß" and "SS" are different files.
    assert match_card_asset_files(["STRASSE.png"], ["Straße"], ".png") == {}
    assert match_card_asset_files(["ﬁle.png"], ["FILE"], ".png") == {}
    # Simple per-character case differences are still matched.
    assert match_card_asset_files(["ÄRGER.png"], ["Ärger"], ".png") == {"Ärger": "ÄRGER.png"}
    # Distinct capitals that only share a lowercase form stay apart.
    assert match_card_asset_files(["ẞ.png"], ["ß"], ".png") == {}
    assert match_card_asset_files(["ϴ.png"], ["θ"], ".png") == {}
    assert match_card_asset_files(["ϴ.png"], ["Θ"], ".png") == {}
    # Final sigma has no case of its own; NTFS / APFS treat it as "σ" / "Σ".
    assert match_card_asset_files(["ΟΔΥΣΣΕΥΣ.png"], ["Οδυσσευς"], ".png") == {
        "Οδυσσευς": "ΟΔΥΣΣΕΥΣ.png"
    }


@pytest.mark.unit
def test_resolve_and_normalize_on_disk(tmp_path):
    (tmp_path / "YUI.png").write_bytes(b"face")
    canonical = tmp_path / "Yui.png"

    assert resolve_card_asset_path(canonical, "Yui", ["Yui"]) == tmp_path / "YUI.png"
    # A registered "YUI" owns the file; "Yui" must not take it.
    assert resolve_card_asset_path(canonical, "Yui", ["Yui", "YUI"]) == canonical
    # The roster is only read when an exact file is missing.
    assert resolve_card_asset_path(tmp_path / "YUI.png", "YUI", _boom) == tmp_path / "YUI.png"
    # An unreadable roster disables the fallback instead of guessing.
    assert resolve_card_asset_path(canonical, "Yui", _boom) == canonical
    # A name that is not registered (e.g. sent by a request) adopts nothing.
    assert resolve_card_asset_path(canonical, "Yui", ["Mio"]) == canonical
    assert resolve_card_asset_path(canonical, "Yui", []) == canonical

    assert normalize_card_asset_path(canonical, "Yui", ["Yui", "YUI"]) == canonical
    assert sorted(os.listdir(tmp_path)) == ["YUI.png"]
    assert normalize_card_asset_path(canonical, "Yui", ["Yui"]) == canonical
    assert sorted(os.listdir(tmp_path)) == ["Yui.png"]
    assert canonical.read_bytes() == b"face"


@pytest.mark.unit
def test_failed_normalize_rename_keeps_writing_to_the_existing_file(tmp_path, monkeypatch):
    from utils import character_memory

    def refuse(*_args, **_kwargs):
        raise PermissionError("locked")

    monkeypatch.setattr(character_memory, "two_step_samefile_rename", refuse)
    (tmp_path / "YUI.json").write_text("{}", encoding="utf-8")
    # Writing to the exact name instead would add a second, shadowing sidecar
    # on case-sensitive filesystems.
    assert normalize_card_asset_path(tmp_path / "Yui.json", "Yui", ["Yui"]) == tmp_path / "YUI.json"
    assert sorted(os.listdir(tmp_path)) == ["YUI.json"]


@pytest.mark.unit
def test_delete_keeps_a_face_shared_with_another_characters_case_variant(tmp_path):
    from main_routers.characters_router import crud

    (tmp_path / "MIO.png").write_bytes(b"mio")
    try:
        os.symlink(tmp_path / "MIO.png", tmp_path / "Yui.png")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available")
    cm = SimpleNamespace(
        card_faces_dir=tmp_path,
        card_face_meta_path=lambda name: tmp_path / f"{name}.json",
    )
    assert crud._find_card_asset_co_owner_sync(
        cm, "Yui", tmp_path / "Yui.png", is_meta=False, existing_names=["Yui", "Mio"],
    ) == "Mio"
    assert crud._find_card_asset_co_owner_sync(
        cm, "Yui", tmp_path / "Yui.png", is_meta=False, existing_names=["Yui", "Rin"],
    ) is None


class _CaseBlindPath(type(Path())):
    # Path equality and hashing as on Windows, where they ignore case.
    def __eq__(self, other):
        return str(self).lower() == str(other).lower()

    def __hash__(self):
        return hash(str(self).lower())


@pytest.mark.unit
def test_delete_co_owner_check_survives_case_blind_path_equality(tmp_path, monkeypatch):
    from main_routers.characters_router import crud

    # Every path the check builds compares case-blind, as WindowsPath does.
    real_resolve = crud.resolve_card_asset_path
    monkeypatch.setattr(
        crud, "resolve_card_asset_path", lambda *args: _CaseBlindPath(real_resolve(*args)),
    )
    monkeypatch.setattr(crud, "Path", _CaseBlindPath)
    faces = _CaseBlindPath(tmp_path)
    (faces / "MIO.png").write_bytes(b"mio")
    try:
        os.symlink(faces / "MIO.png", faces / "Yui.png")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available")
    if _fs_ignores_case(tmp_path):
        pytest.skip("needs a case-sensitive directory")
    cm = SimpleNamespace(
        card_faces_dir=faces,
        card_face_meta_path=lambda name: faces / f"{name}.json",
    )
    # "Mio.png" and the resolved "MIO.png" compare equal here; both must be checked.
    assert crud._find_card_asset_co_owner_sync(
        cm, "Yui", faces / "Yui.png", is_meta=False, existing_names=["Yui", "Mio"],
    ) == "Mio"


@pytest.mark.unit
def test_failed_backup_stops_the_import_write(tmp_path, monkeypatch):
    from utils import card_face_files

    (tmp_path / "YUI.png").write_bytes(b"leftover")
    monkeypatch.setattr(card_face_files.shutil, "copy2", MagicMock(side_effect=PermissionError("locked")))
    write = MagicMock()
    with pytest.raises(OSError):
        write_card_asset_beside_leftover(tmp_path / "Yui.png", "Yui", ["Yui"], write)
    write.assert_not_called()
    assert os.listdir(tmp_path) == ["YUI.png"]


@pytest.mark.unit
def test_leftover_stays_readable_until_the_import_write_is_done(tmp_path):
    (tmp_path / "YUI.json").write_bytes(b"leftover")

    def dying_write(path):
        # What a process killed at this point leaves behind.
        current = resolve_card_asset_path(path, "Yui", ["Yui"])
        assert current.read_bytes() == b"leftover"
        raise OSError("disk full")

    with pytest.raises(OSError, match="disk full"):
        write_card_asset_beside_leftover(tmp_path / "Yui.json", "Yui", ["Yui"], dying_write)
    assert os.listdir(tmp_path) == ["YUI.json"]
    assert (tmp_path / "YUI.json").read_bytes() == b"leftover"


@pytest.mark.unit
def test_failed_leftover_cleanup_does_not_fail_the_import_write(tmp_path, monkeypatch):
    (tmp_path / "YUI.json").write_bytes(b"leftover")
    canonical = tmp_path / "Yui.json"
    monkeypatch.setattr(Path, "unlink", MagicMock(side_effect=PermissionError("read-only")))

    written = write_card_asset_beside_leftover(canonical, "Yui", ["Yui"], lambda path: path.write_bytes(b"new"))
    assert written == canonical
    assert resolve_card_asset_path(canonical, "Yui", ["Yui"]).read_bytes() == b"new"


def _fs_ignores_case(directory: Path) -> bool:
    probe = directory / ".case-probe-a"
    probe.write_bytes(b"")
    try:
        return (directory / ".CASE-PROBE-A").exists()
    finally:
        probe.unlink()


# Two names differing only in case cannot both exist on disk where the
# filesystem ignores case (the Windows CI runner), so these scenarios only
# apply to case-sensitive filesystems.
case_sensitive_only = pytest.mark.usefixtures("_require_case_sensitive_fs")


@pytest.fixture
def _require_case_sensitive_fs(tmp_path):
    if _fs_ignores_case(tmp_path):
        pytest.skip("needs a case-sensitive filesystem")


def _boom():
    raise RuntimeError("roster unavailable")


# ---------------------------------------------------------------------------
# Endpoints on a real config manager
# ---------------------------------------------------------------------------

def _make_config_manager(tmp_root: Path):
    with patch.object(ConfigManager, "_get_documents_directory", return_value=tmp_root), patch.object(
        ConfigManager, "_get_standard_data_directory_candidates", return_value=[tmp_root],
    ), patch.object(
        ConfigManager, "get_legacy_app_root_candidates", return_value=[],
    ), patch.object(
        ConfigManager, "_get_project_root", return_value=tmp_root,
    ):
        config_manager = ConfigManager("N.E.K.O")
    config_manager._get_standard_data_directory_candidates = lambda: [tmp_root]
    config_manager.get_legacy_app_root_candidates = lambda: []
    config_manager.project_memory_dir = tmp_root / "memory" / "store"
    return config_manager


async def _noop(*_args, **_kwargs):
    return None


@pytest.fixture
def stage(tmp_path):
    cm = _make_config_manager(tmp_path)
    bootstrap_local_cloudsave_environment(cm)
    with patch("utils.config_manager._config_manager", cm):
        init_shared_state(
            role_state={},
            steamworks=None,
            templates=None,
            config_manager=cm,
            initialize_character_data=_noop,
            switch_current_catgirl_fast=_noop,
            init_one_catgirl=_noop,
            remove_one_catgirl=_noop,
        )
        crud = importlib.reload(importlib.import_module("main_routers.characters_router.crud"))
        cards = importlib.import_module("main_routers.characters_router.cards")
        with (
            patch.object(crud, "release_memory_server_character", AsyncMock(return_value=True)),
            patch.object(crud, "notify_memory_server_reload", AsyncMock(return_value=True)),
            patch.object(cards, "get_config_manager", return_value=cm),
        ):
            cm.card_faces_dir.mkdir(parents=True, exist_ok=True)
            yield SimpleNamespace(cm=cm, crud=crud, cards=cards, faces=Path(cm.card_faces_dir))


def _add_character(cm, name: str) -> None:
    characters = cm.load_characters()
    entry = {"昵称": name}
    ensure_catgirl_character_id(entry)
    characters.setdefault("猫娘", {})[name] = entry
    cm.save_characters(characters, bypass_write_fence=True)
    memory_dir = Path(cm.memory_dir) / name
    memory_dir.mkdir(parents=True, exist_ok=True)
    (memory_dir / "recent.json").write_text("[]", encoding="utf-8")


def _only_characters(cm, *names: str) -> None:
    characters = cm.load_characters()
    for existing in list((characters.get("猫娘") or {}).keys()):
        if existing not in names:
            characters["猫娘"].pop(existing)
    if characters.get("当前猫娘") not in names:
        characters["当前猫娘"] = names[0]
    cm.save_characters(characters, bypass_write_fence=True)
    for name in names:
        if name not in characters["猫娘"]:
            _add_character(cm, name)


def _png_upload():
    from PIL import Image
    from starlette.datastructures import Headers, UploadFile

    buf = io.BytesIO()
    Image.new("RGB", (4, 4), color="red").save(buf, format="PNG")
    buf.seek(0)
    return UploadFile(file=buf, filename="face.png", headers=Headers({"content-type": "image/png"}))


def _body(response) -> dict:
    if isinstance(response, dict):
        return response
    return json.loads(response.body)


def _status(response) -> int:
    return 200 if isinstance(response, dict) else response.status_code


def _files(directory: Path) -> list[str]:
    return sorted(entry for entry in os.listdir(directory) if not entry.startswith("."))


@pytest.fixture
def case_insensitive_faces_dir(stage, monkeypatch):
    """Make lookups under the card-face directory ignore case like NTFS does."""
    faces = os.path.normcase(os.fspath(stage.faces))
    real_stat = os.stat
    real_open = Path.open

    def variant(path):
        try:
            raw = os.fspath(path)
        except TypeError:
            return path
        if isinstance(raw, bytes) or os.path.normcase(os.path.dirname(raw)) != faces:
            return path
        try:
            real_stat(raw, follow_symlinks=False)
            return path
        except OSError:
            pass
        wanted = os.path.basename(raw).lower()
        for entry in os.listdir(faces):
            if entry.lower() == wanted:
                return os.path.join(os.path.dirname(raw), entry)
        return path

    def fake_stat(path, *args, **kwargs):
        return real_stat(variant(path), *args, **kwargs)

    def fake_lstat(path, *args, **kwargs):
        return real_stat(variant(path), *args, follow_symlinks=False, **kwargs)

    def fake_open(self, *args, **kwargs):
        return real_open(Path(variant(self)), *args, **kwargs)

    real_builtin_open = builtins.open

    def fake_builtin_open(file, *args, **kwargs):
        return real_builtin_open(variant(file), *args, **kwargs)

    real_rename = os.rename
    real_replace = os.replace

    # Renaming addresses the existing entry by any casing; the new name is kept as given.
    def fake_rename(src, dst, *args, **kwargs):
        return real_rename(variant(src), dst, *args, **kwargs)

    def fake_replace(src, dst, *args, **kwargs):
        # Verified on Windows 11 NTFS: replacing a differently-cased existing
        # entry leaves the entry under the new name, so only drop that entry.
        existing = variant(dst)
        if os.fspath(existing) != os.fspath(dst) and os.fspath(existing) != os.fspath(variant(src)):
            os.unlink(existing)
        return real_replace(variant(src), dst, *args, **kwargs)

    monkeypatch.setattr(os, "stat", fake_stat)
    monkeypatch.setattr(os, "lstat", fake_lstat)
    monkeypatch.setattr(Path, "open", fake_open)
    monkeypatch.setattr(builtins, "open", fake_builtin_open)
    monkeypatch.setattr(os, "rename", fake_rename)
    monkeypatch.setattr(os, "replace", fake_replace)
    return stage


@pytest.mark.unit
def test_simulation_preserves_existing_case_on_overwrite(case_insensitive_faces_dir):
    faces = case_insensitive_faces_dir.faces
    (faces / "YUI.png").write_bytes(b"old")
    assert (faces / "Yui.png").exists()
    (faces / "Yui.png").write_bytes(b"new")
    assert _files(faces) == ["YUI.png"]
    assert (faces / "yui.png").read_bytes() == b"new"


@pytest.mark.unit
@pytest.mark.parametrize("case_insensitive", [False, True], ids=["linux", "ntfs-simulated"])
def test_save_face_over_case_variant_renames_files_and_lists_character(stage, request, case_insensitive, caplog):
    if case_insensitive:
        request.getfixturevalue("case_insensitive_faces_dir")
    cm, cards, faces = stage.cm, stage.cards, stage.faces
    _only_characters(cm, "Yui")
    (faces / "YUI.png").write_bytes(b"old-face")
    (faces / "YUI.json").write_text(json.dumps({"author": "someone", "origin": "self"}), encoding="utf-8")

    response = asyncio.run(cards.put_card_face("Yui", _png_upload()))
    assert response.status_code == 200 and _body(response)["success"] is True

    assert _files(faces) == ["Yui.json", "Yui.png"]
    assert (faces / "Yui.png").read_bytes().startswith(b"\x89PNG")
    assert json.loads((faces / "Yui.json").read_text(encoding="utf-8"))["author"] == "someone"

    with caplog.at_level(logging.INFO):
        listed = asyncio.run(cards.list_card_faces())
    assert _body(listed)["names"] == ["Yui"]
    assert "孤儿卡面文件" not in caplog.text
    metas = _body(asyncio.run(cards.list_card_metas()))["metas"]
    assert metas["Yui"]["author"] == "someone"


@pytest.mark.unit
def test_unsaved_case_variant_is_listed_and_served_under_character_name(stage, caplog):
    cm, cards, faces = stage.cm, stage.cards, stage.faces
    _only_characters(cm, "Yui")
    (faces / "YUI.png").write_bytes(b"old-face")
    (faces / "YUI.json").write_text(json.dumps({"author": "someone", "origin": "self"}), encoding="utf-8")
    (faces / "Ghost.png").write_bytes(b"ghost")

    with caplog.at_level(logging.INFO):
        listed = _body(asyncio.run(cards.list_card_faces()))
    assert listed["names"] == ["Yui"]
    assert "['Ghost']" in caplog.text and "'YUI'" not in caplog.text

    metas = _body(asyncio.run(cards.list_card_metas()))["metas"]
    assert metas["Yui"]["author"] == "someone"
    meta = _body(asyncio.run(cards.get_card_meta("Yui")))["meta"]
    assert meta["author"] == "someone"

    face = asyncio.run(cards.get_card_face("Yui"))
    assert face.status_code == 200 and face.body == b"old-face"
    # Reading does not rename anything.
    assert _files(faces) == ["Ghost.png", "YUI.json", "YUI.png"]


@pytest.mark.unit
@case_sensitive_only
@pytest.mark.parametrize("kind", ["symlink", "directory"])
def test_only_regular_files_are_adopted_as_case_variants(stage, kind):
    cm, cards, faces = stage.cm, stage.cards, stage.faces
    _only_characters(cm, "Yui", "Mio")
    (faces / "Mio.png").write_bytes(b"mio")
    (faces / "Mio.json").write_text(json.dumps({"origin": "self", "author": "mio"}), encoding="utf-8")
    for suffix in (".png", ".json"):
        if kind == "symlink":
            os.symlink(faces / f"Mio{suffix}", faces / f"YUI{suffix}")
        else:
            (faces / f"YUI{suffix}").mkdir()

    # The list and the single reads must agree that Yui has nothing.
    assert _body(asyncio.run(cards.list_card_faces()))["names"] == ["Mio"]
    assert _body(asyncio.run(cards.list_card_metas()))["metas"]["Yui"]["author"] != "mio"
    assert _status(asyncio.run(cards.get_card_face("Yui"))) == 404
    assert _body(asyncio.run(cards.get_card_meta("Yui")))["meta"]["author"] != "mio"

    response = asyncio.run(cards.put_card_face("Yui", image=_png_upload()))
    assert _status(response) == 200 and "partial_success" not in _body(response), _body(response)
    assert (faces / "Yui.png").read_bytes().startswith(b"\x89PNG")
    assert (faces / "Mio.png").read_bytes() == b"mio"
    assert json.loads((faces / "Mio.json").read_text(encoding="utf-8"))["author"] == "mio"
    assert {"YUI.png", "YUI.json"} <= set(os.listdir(faces))


@pytest.mark.unit
@case_sensitive_only
def test_symlink_under_the_exact_name_keeps_working(stage):
    cm, cards, faces = stage.cm, stage.cards, stage.faces
    _only_characters(cm, "Yui", "Mio")
    (faces / "Mio.png").write_bytes(b"mio")
    os.symlink(faces / "Mio.png", faces / "Yui.png")
    assert _body(asyncio.run(cards.list_card_faces()))["names"] == ["Yui", "Mio"]
    assert _status(asyncio.run(cards.get_card_face("Yui"))) == 200


@pytest.mark.unit
def test_put_card_meta_normalizes_case_variant_sidecar(stage):
    cm, cards, faces = stage.cm, stage.cards, stage.faces
    _only_characters(cm, "Yui")
    (faces / "YUI.json").write_text(json.dumps({"author": "", "origin": "self"}), encoding="utf-8")

    class _Req:
        async def json(self):
            return {"author": "me"}

    response = asyncio.run(cards.put_card_meta("Yui", _Req()))
    assert response.status_code == 200
    assert _files(faces) == ["Yui.json"]
    assert json.loads((faces / "Yui.json").read_text(encoding="utf-8"))["author"] == "me"


@pytest.mark.unit
@case_sensitive_only
def test_characters_differing_only_in_case_keep_separate_faces(stage, caplog):
    """Case-sensitive filesystems: each character keeps its own file, nothing crosses over."""
    cm, cards, faces = stage.cm, stage.cards, stage.faces
    _only_characters(cm, "YUI", "Yui")
    (faces / "YUI.png").write_bytes(b"upper")
    (faces / "YUI.json").write_text(json.dumps({"author": "upper", "origin": "self"}), encoding="utf-8")

    # Only YUI has files: Yui must not borrow them.
    assert sorted(_body(asyncio.run(cards.list_card_faces()))["names"]) == ["YUI"]
    assert asyncio.run(cards.get_card_face("Yui")).status_code == 404
    metas = _body(asyncio.run(cards.list_card_metas()))["metas"]
    assert metas["YUI"]["author"] == "upper" and metas["Yui"]["author"] == ""

    # Saving Yui's face creates its own file and leaves YUI's untouched.
    response = asyncio.run(cards.put_card_face("Yui", _png_upload()))
    assert response.status_code == 200
    assert _files(faces) == ["YUI.json", "YUI.png", "Yui.json", "Yui.png"]
    assert (faces / "YUI.png").read_bytes() == b"upper"
    assert json.loads((faces / "YUI.json").read_text(encoding="utf-8"))["author"] == "upper"

    with caplog.at_level(logging.INFO):
        listed = _body(asyncio.run(cards.list_card_faces()))
    assert sorted(listed["names"]) == ["YUI", "Yui"]
    assert "孤儿卡面文件" not in caplog.text
    assert asyncio.run(cards.get_card_face("YUI")).body == b"upper"


async def _rename(crud, old: str, new: str):
    class _Req:
        async def json(self):
            return {"new_name": new}

    response = await crud.rename_catgirl(old, _Req())
    return _status(response), _body(response)


@pytest.mark.unit
def test_case_only_rename_moves_face_without_conflict_backup(stage):
    cm, crud, faces = stage.cm, stage.crud, stage.faces
    _only_characters(cm, "YUI")
    (faces / "YUI.png").write_bytes(b"face")
    (faces / "YUI.json").write_text(json.dumps({"author": "a"}), encoding="utf-8")

    status, body = asyncio.run(_rename(crud, "YUI", "Yui"))
    assert status == 200 and body["success"] is True, body

    assert _files(faces) == ["Yui.json", "Yui.png"]
    assert (faces / "Yui.png").read_bytes() == b"face"
    assert json.loads((faces / "Yui.json").read_text(encoding="utf-8")) == {"author": "a"}


@pytest.mark.unit
@pytest.mark.parametrize(
    ("character", "new_name"),
    [("YUI", "Yui"), ("Yui", "YUI"), ("Yui", "yui")],
    ids=["file-matches-old", "file-already-new-case", "file-third-case"],
)
def test_case_only_card_migration_on_case_insensitive_fs(case_insensitive_faces_dir, character, new_name):
    """The card-file step of a case-only rename: one entry answers to both names."""
    from services.character_operation_journal import migrate_renamed_card_file
    from utils.card_face_files import card_face_path

    faces = case_insensitive_faces_dir.faces
    (faces / "YUI.png").write_bytes(b"face")

    old = card_face_path(case_insensitive_faces_dir.cm, character, [character])
    outcome = migrate_renamed_card_file(old, faces / f"{new_name}.png", faces / f"{new_name}.png.conflict-x.bak")

    assert outcome in ("samefile", "none")
    assert _files(faces) == [f"{new_name}.png"]
    assert (faces / f"{new_name}.png").read_bytes() == b"face"


@pytest.mark.unit
def test_rename_carries_case_variant_face_of_the_source(stage):
    """Yui's face stored as YUI.png follows the character to its new name."""
    cm, crud, faces = stage.cm, stage.crud, stage.faces
    _only_characters(cm, "Yui")
    (faces / "YUI.png").write_bytes(b"face")
    (faces / "YUI.json").write_text(json.dumps({"author": "a"}), encoding="utf-8")

    status, body = asyncio.run(_rename(crud, "Yui", "Mio"))
    assert status == 200 and body["success"] is True, body

    assert _files(faces) == ["Mio.json", "Mio.png"]
    assert (faces / "Mio.png").read_bytes() == b"face"


@pytest.mark.unit
@case_sensitive_only
def test_rename_leaves_face_of_character_differing_only_in_case(stage):
    cm, crud, faces = stage.cm, stage.crud, stage.faces
    _only_characters(cm, "YUI", "Yui")
    (faces / "YUI.png").write_bytes(b"upper")

    status, body = asyncio.run(_rename(crud, "Yui", "Mio"))
    assert status == 200 and body["success"] is True, body
    assert _files(faces) == ["YUI.png"]


@pytest.mark.unit
def test_delete_removes_case_variant_face_but_not_another_characters(stage):
    cm, crud, faces = stage.cm, stage.crud, stage.faces
    _only_characters(cm, "Keep", "Yui")
    (faces / "YUI.png").write_bytes(b"face")
    (faces / "YUI.json").write_text("{}", encoding="utf-8")

    response = asyncio.run(crud.delete_catgirl("Yui"))
    assert _status(response) == 200, _body(response)
    assert _files(faces) == []

    _only_characters(cm, "YUI", "Yui")
    (faces / "YUI.png").write_bytes(b"upper")
    response = asyncio.run(crud.delete_catgirl("Yui"))
    assert _status(response) == 200, _body(response)
    assert _files(faces) == ["YUI.png"]


@pytest.mark.unit
@pytest.mark.parametrize("entry", ["by-uid", "synced"])
@pytest.mark.parametrize(
    ("others", "left"), [(["Keep"], []), (["YUI"], ["YUI.json", "YUI.png"])], ids=["sole", "shared-key"],
)
def test_identity_checked_deletes_follow_the_same_case_rules(stage, entry, others, left):
    from utils.config_manager import assign_new_character_uid

    cm, crud, faces = stage.cm, stage.crud, stage.faces
    _only_characters(cm, *others, "Yui")
    characters = cm.load_characters()
    uid = assign_new_character_uid(characters["猫娘"]["Yui"])
    cm.save_characters(characters, bypass_write_fence=True)
    (faces / "YUI.png").write_bytes(b"face")
    (faces / "YUI.json").write_text("{}", encoding="utf-8")

    if entry == "by-uid":
        response = asyncio.run(crud.delete_catgirl("Yui", expected_character_uid=uid))
        assert _status(response) == 200, _body(response)
    else:
        assert asyncio.run(crud._delete_synced_character(uid, AsyncMock())) is True
    assert "Yui" not in cm.load_characters()["猫娘"]
    assert _files(faces) == left


class _ProcessKilled(BaseException):
    """Stands for the process dying: no rollback handler catches it."""


@pytest.mark.unit
def test_rename_finished_at_launch_carries_case_variant_face(stage):
    from services.character_operation_journal import recover_pending_character_operations

    cm, crud, faces = stage.cm, stage.crud, stage.faces
    _only_characters(cm, "Yui")
    (faces / "YUI.png").write_bytes(b"face")
    (faces / "YUI.json").write_text(json.dumps({"author": "a"}), encoding="utf-8")

    with (
        patch.object(crud, "update_numeric_v2_character_bindings", AsyncMock(side_effect=_ProcessKilled())),
        pytest.raises(_ProcessKilled),
    ):
        asyncio.run(_rename(crud, "Yui", "Mio"))
    assert _files(faces) == ["YUI.json", "YUI.png"]

    reports = recover_pending_character_operations(cm)

    assert [report["outcome"] for report in reports] == ["completed"]
    assert _files(faces) == ["Mio.json", "Mio.png"]
    assert (faces / "Mio.png").read_bytes() == b"face"


class _WorkshopConfigManager:
    def __init__(self, root: Path, names):
        self.card_faces_dir = root / "card_faces"
        self._names = list(names)

    def ensure_card_faces_directory(self) -> bool:
        self.card_faces_dir.mkdir(parents=True, exist_ok=True)
        return True

    def card_face_meta_path(self, chara_name: str) -> Path:
        return self.card_faces_dir / f"{chara_name}.json"

    def load_characters(self):
        return {"猫娘": {name: {} for name in self._names}}


@pytest.mark.unit
def test_workshop_preview_refresh_renames_case_variant_face(tmp_path):
    from PIL import Image

    from main_routers import workshop_router

    config_mgr = _WorkshopConfigManager(tmp_path, ["Yui"])
    faces = config_mgr.card_faces_dir
    faces.mkdir(parents=True)
    Image.new("RGBA", (900, 900), (1, 2, 3, 255)).save(faces / "YUI.png")
    (faces / "YUI.json").write_text(json.dumps({"origin": "steam"}), encoding="utf-8")
    preview = tmp_path / "preview.png"
    Image.new("RGBA", (1024, 1024), (4, 5, 6, 255)).save(preview)

    assert workshop_router._ensure_workshop_card_face_from_preview(config_mgr, "Yui", str(preview), {}) is True
    # The sidecar is not written, so it keeps its name and is still found.
    assert _files(faces) == ["YUI.json", "Yui.png"]
    assert workshop_router._has_workshop_card_face_marker(faces / "Yui.png")
    # The next scan sees a finished Workshop face and does not render it again.
    assert workshop_router._ensure_workshop_card_face_from_preview(config_mgr, "Yui", str(preview), {}) is False


@pytest.mark.unit
@case_sensitive_only
@pytest.mark.parametrize(("face", "sidecar"), [("Yui", "YUI"), ("YUI", "Yui")], ids=["stale-sidecar", "stray-face"])
def test_workshop_refresh_ignores_a_sidecar_spelled_unlike_the_face(tmp_path, face, sidecar):
    from PIL import Image

    from main_routers import workshop_router

    config_mgr = _WorkshopConfigManager(tmp_path, ["Yui"])
    faces = config_mgr.card_faces_dir
    faces.mkdir(parents=True)
    Image.new("RGBA", (900, 900), (1, 2, 3, 255)).save(faces / f"{face}.png")
    custom = (faces / f"{face}.png").read_bytes()
    (faces / f"{sidecar}.json").write_text(json.dumps({"origin": "steam"}), encoding="utf-8")
    preview = tmp_path / "preview.png"
    Image.new("RGBA", (1024, 1024), (4, 5, 6, 255)).save(preview)

    assert workshop_router._ensure_workshop_card_face_from_preview(config_mgr, "Yui", str(preview), {}) is False
    assert (faces / f"{face}.png").read_bytes() == custom


@pytest.mark.unit
@case_sensitive_only
@pytest.mark.parametrize("origin", ["self", "imported", "molili"])
def test_workshop_refresh_respects_the_characters_own_sidecar(tmp_path, origin):
    from PIL import Image

    from main_routers import workshop_router

    config_mgr = _WorkshopConfigManager(tmp_path, ["Yui"])
    faces = config_mgr.card_faces_dir
    faces.mkdir(parents=True)
    Image.new("RGBA", (900, 900), (1, 2, 3, 255)).save(faces / "YUI.png")
    custom = (faces / "YUI.png").read_bytes()
    # The stale sidecar is spelled like the picture, but the character uses Yui.json.
    (faces / "YUI.json").write_text(json.dumps({"origin": "steam"}), encoding="utf-8")
    (faces / "Yui.json").write_text(json.dumps({"origin": origin}), encoding="utf-8")
    preview = tmp_path / "preview.png"
    Image.new("RGBA", (1024, 1024), (4, 5, 6, 255)).save(preview)

    assert workshop_router._ensure_workshop_card_face_from_preview(config_mgr, "Yui", str(preview), {}) is False
    assert (faces / "YUI.png").read_bytes() == custom
    assert _files(faces) == ["YUI.json", "YUI.png", "Yui.json"]


@pytest.mark.unit
def test_workshop_refresh_recovers_after_a_broken_preview(tmp_path):
    from PIL import Image

    from main_routers import workshop_router

    config_mgr = _WorkshopConfigManager(tmp_path, ["Yui"])
    faces = config_mgr.card_faces_dir
    faces.mkdir(parents=True)
    Image.new("RGBA", (900, 900), (1, 2, 3, 255)).save(faces / "YUI.png")
    (faces / "YUI.json").write_text(json.dumps({"origin": "steam"}), encoding="utf-8")
    preview = tmp_path / "preview.png"
    preview.write_bytes(b"not an image")

    with pytest.raises(OSError):
        workshop_router._ensure_workshop_card_face_from_preview(config_mgr, "Yui", str(preview), {})
    assert _files(faces) == ["YUI.json", "YUI.png"]
    Image.new("RGBA", (1024, 1024), (4, 5, 6, 255)).save(preview)
    assert workshop_router._ensure_workshop_card_face_from_preview(config_mgr, "Yui", str(preview), {}) is True
    assert _files(faces) == ["YUI.json", "Yui.png"]


@pytest.mark.unit
def test_workshop_missing_face_does_not_move_an_existing_sidecar(tmp_path):
    from PIL import Image

    from main_routers import workshop_router

    config_mgr = _WorkshopConfigManager(tmp_path, ["Yui"])
    faces = config_mgr.card_faces_dir
    faces.mkdir(parents=True)
    imported = json.dumps({"origin": "imported", "author": "a"})
    (faces / "YUI.json").write_text(imported, encoding="utf-8")
    preview = tmp_path / "preview.png"
    Image.new("RGBA", (1024, 1024), (4, 5, 6, 255)).save(preview)

    assert workshop_router._ensure_workshop_card_face_from_preview(config_mgr, "Yui", str(preview), {"author": "b"}) is True
    assert _files(faces) == ["YUI.json", "Yui.png"]
    assert (faces / "YUI.json").read_text(encoding="utf-8") == imported


class _FakeUpload:
    def __init__(self, filename: str, payload: bytes):
        self.filename = filename
        self._buf = payload
        self._pos = 0

    async def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            size = len(self._buf) - self._pos
        chunk = self._buf[self._pos:self._pos + size]
        self._pos += len(chunk)
        return chunk


def _nekocfg(name: str) -> bytes:
    key = b"NEKOCHARA2024"
    data = json.dumps({"档案名": name, "昵称": name}, ensure_ascii=False).encode("utf-8")
    return bytes(data[i] ^ key[i % len(key)] for i in range(len(data)))


@pytest.mark.unit
@pytest.mark.parametrize("own_face", [False, True], ids=["case-variant-only", "exact-face-present"])
def test_import_backs_up_case_variant_and_keeps_exact_face(stage, own_face):
    from PIL import Image

    cm, cards, faces = stage.cm, stage.cards, stage.faces
    if own_face and _fs_ignores_case(faces):
        pytest.skip("needs a case-sensitive filesystem")
    _only_characters(cm, "Keep")
    (faces / "YUI.png").write_bytes(b"stale")
    (faces / "YUI.json").write_text(json.dumps({"author": "stale"}), encoding="utf-8")
    if own_face:
        (faces / "Yui.png").write_bytes(b"own")
    carrier = io.BytesIO()
    Image.new("RGB", (8, 8), color="blue").save(carrier, format="PNG")

    with (
        patch.object(cards, "get_initialize_character_data", return_value=None),
        patch.object(cards, "_mark_new_character_greeting_pending_safe", new=AsyncMock(return_value=(True, None))),
        patch.object(cards, "notify_memory_server_reload", new=AsyncMock(return_value=True)),
    ):
        response = asyncio.run(cards.import_character_card(
            zip_file=_FakeUpload("card.nekocfg", _nekocfg("Yui")),
            card_image=_FakeUpload("Yui.png", carrier.getvalue()),
        ))
    assert _status(response) == 200 and _body(response)["success"] is True, _body(response)

    assert json.loads((faces / "Yui.json").read_text(encoding="utf-8"))["origin"] == "imported"
    if own_face:
        assert (faces / "Yui.png").read_bytes() == b"own"
        # The case variant is not Yui's file while Yui has its own; it stays untouched.
        assert (faces / "YUI.png").read_bytes() == b"stale"
        assert not list(faces.glob("*.png.conflict-*"))
    else:
        assert (faces / "Yui.png").read_bytes().startswith(b"\x89PNG")
        if not _fs_ignores_case(faces):
            assert "YUI.png" not in os.listdir(faces)
        [face_backup] = faces.glob("YUI.png.conflict-*.bak")
        assert face_backup.read_bytes() == b"stale"
    [meta_backup] = faces.glob("YUI.json.conflict-*.bak")
    assert json.loads(meta_backup.read_text(encoding="utf-8")) == {"author": "stale"}


@pytest.mark.unit
def test_workshop_meta_check_does_not_rename_when_nothing_is_written(tmp_path):
    from main_routers import workshop_router

    config_mgr = _WorkshopConfigManager(tmp_path, ["Yui"])
    faces = config_mgr.card_faces_dir
    faces.mkdir(parents=True)
    (faces / "YUI.png").write_bytes(b"not-a-workshop-face")

    assert workshop_router._ensure_workshop_card_face_meta(config_mgr, "Yui", {}) is False
    assert _files(faces) == ["YUI.png"]


@pytest.mark.unit
def test_hidden_temporary_files_are_not_listed_as_orphans(stage, caplog):
    cm, cards, faces = stage.cm, stage.cards, stage.faces
    _only_characters(cm, "Yui")
    (faces / "Yui.png").write_bytes(b"face")
    (faces / ".neko_rename_0123_YUI.png").write_bytes(b"tmp")

    with caplog.at_level(logging.INFO):
        listed = _body(asyncio.run(cards.list_card_faces()))
    assert listed["names"] == ["Yui"]
    assert "孤儿卡面文件" not in caplog.text


@pytest.mark.unit
def test_dot_prefixed_legacy_character_keeps_its_face_and_meta(stage, caplog):
    """Legacy names may start with a dot; their files must still be listed (glob('*.png') listed them)."""
    cm, cards, faces = stage.cm, stage.cards, stage.faces
    _only_characters(cm, ".Carol")
    (faces / ".Carol.png").write_bytes(b"face")
    (faces / ".Carol.json").write_text(json.dumps({"author": "carol", "origin": "self"}), encoding="utf-8")

    with caplog.at_level(logging.INFO):
        listed = _body(asyncio.run(cards.list_card_faces()))
    assert listed["names"] == [".Carol"]
    assert "孤儿卡面文件" not in caplog.text
    metas = _body(asyncio.run(cards.list_card_metas()))["metas"]
    assert metas[".Carol"]["author"] == "carol"


@pytest.mark.unit
@case_sensitive_only
def test_rename_recovery_moves_the_files_the_rename_resolved(stage):
    """Recovery must not re-resolve the source: once Yui.png moved, the orphan YUI.png is not Yui's."""
    from services.character_operation_journal import recover_pending_character_operations

    cm, crud, faces = stage.cm, stage.crud, stage.faces
    _only_characters(cm, "Yui")
    (faces / "Yui.png").write_bytes(b"own")
    (faces / "Yui.json").write_text(json.dumps({"author": "own"}), encoding="utf-8")
    (faces / "YUI.png").write_bytes(b"orphan")

    real_migrate = crud._migrate_renamed_card_file_sync
    calls = []

    def migrate_then_die(old, new, backup):
        calls.append(old)
        result = real_migrate(old, new, backup)
        if len(calls) == 1:
            raise _ProcessKilled
        return result

    with (
        patch.object(crud, "_migrate_renamed_card_file_sync", migrate_then_die),
        pytest.raises(_ProcessKilled),
    ):
        asyncio.run(_rename(crud, "Yui", "Mio"))
    assert (faces / "Mio.png").read_bytes() == b"own"

    reports = recover_pending_character_operations(cm)

    assert [report["outcome"] for report in reports] == ["completed"]
    assert _files(faces) == ["Mio.json", "Mio.png", "YUI.png"]
    assert (faces / "Mio.png").read_bytes() == b"own"
    assert (faces / "YUI.png").read_bytes() == b"orphan"


class _JsonRequest:
    def __init__(self, payload):
        self._payload = payload

    async def json(self):
        return self._payload


@pytest.mark.unit
@pytest.mark.parametrize("endpoint", ["card-meta", "card-face"])
def test_card_writers_wait_for_the_character_mutation_lock(stage, endpoint):
    from utils.character_memory import character_config_mutation_lock

    cm, cards, faces = stage.cm, stage.cards, stage.faces
    _only_characters(cm, "Yui")
    (faces / "YUI.json").write_text(json.dumps({"author": "", "origin": "self"}), encoding="utf-8")

    async def scenario():
        async with character_config_mutation_lock:
            if endpoint == "card-meta":
                task = asyncio.ensure_future(cards.put_card_meta("Yui", _JsonRequest({"author": "me"})))
            else:
                task = asyncio.ensure_future(cards.put_card_face("Yui", _png_upload()))
            for _ in range(50):
                await asyncio.sleep(0.01)
            assert not task.done()
            assert _files(faces) == ["YUI.json"]
        return await task

    response = asyncio.run(scenario())
    assert response.status_code == 200
    assert "Yui.json" in _files(faces)


@pytest.mark.unit
@pytest.mark.parametrize("endpoint", ["card-meta", "card-face"])
def test_cancelled_card_writer_keeps_the_lock_until_the_rename_finishes(stage, endpoint, monkeypatch):
    """A cancelled request must not release the lock while its worker thread is still renaming files."""
    from utils.character_memory import character_config_mutation_lock

    cm, cards, faces = stage.cm, stage.cards, stage.faces
    _only_characters(cm, "Yui")
    (faces / "YUI.json").write_text(json.dumps({"author": "", "origin": "self"}), encoding="utf-8")
    entered, release = threading.Event(), threading.Event()
    attr = "normalize_card_asset_path" if endpoint == "card-meta" else "normalize_card_face_files"
    original = getattr(cards, attr)

    def blocking_normalize(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return original(*args, **kwargs)

    monkeypatch.setattr(cards, attr, blocking_normalize)

    async def scenario():
        if endpoint == "card-meta":
            task = asyncio.ensure_future(cards.put_card_meta("Yui", _JsonRequest({"author": "me"})))
        else:
            task = asyncio.ensure_future(cards.put_card_face("Yui", _png_upload()))
        for _ in range(500):
            if entered.is_set():
                break
            await asyncio.sleep(0.01)
        assert entered.is_set()
        task.cancel()
        await asyncio.sleep(0.05)
        held_while_renaming = character_config_mutation_lock.locked()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        return held_while_renaming

    try:
        assert asyncio.run(scenario()) is True
    finally:
        release.set()
    assert not character_config_mutation_lock.locked()


@pytest.mark.unit
@pytest.mark.parametrize("existing", [False, True], ids=["new-character", "existing-character"])
@pytest.mark.parametrize("blocked", ["face", "meta"])
def test_cancelled_workshop_sync_keeps_the_lock_until_card_workers_finish(stage, monkeypatch, tmp_path, existing, blocked):
    """Workshop sync must hold the character lock until its card-face / meta workers finish, even when cancelled."""
    from utils.character_memory import character_config_mutation_lock

    sync_cards = importlib.reload(importlib.import_module("main_routers.workshop_router.sync_cards"))
    unsubscribe = importlib.import_module("main_routers.workshop_router.unsubscribe")
    cm = stage.cm
    name = "工坊角色"
    if existing:
        characters = cm.load_characters()
        characters.setdefault("猫娘", {})[name] = {
            "昵称": "已存在",
            "_reserved": {"character_origin": {"source": "steam_workshop", "source_id": "123456"}},
        }
        cm.save_characters(characters, bypass_write_fence=True)
    folder = tmp_path / "workshop_item"
    folder.mkdir()
    (folder / "角色卡.chara.json").write_text(
        json.dumps({"档案名": name, "昵称": "来自工坊"}, ensure_ascii=False), encoding="utf-8",
    )
    entered, release = threading.Event(), threading.Event()

    def blocking(*_args, **_kwargs):
        entered.set()
        assert release.wait(10)
        return False

    monkeypatch.setattr(
        sync_cards, "get_subscribed_workshop_items",
        AsyncMock(return_value={"success": True, "items": [{"publishedFileId": "123456", "installedFolder": str(folder)}]}),
    )
    if blocked == "face":
        monkeypatch.setattr(sync_cards, "_ensure_workshop_card_face_from_preview", blocking)
    else:
        monkeypatch.setattr(sync_cards, "_ensure_workshop_card_face_from_preview", lambda *_a: False)
        monkeypatch.setattr(sync_cards, "_ensure_workshop_card_face_meta", blocking)

    async def scenario():
        task = asyncio.ensure_future(sync_cards.sync_workshop_character_cards())
        for _ in range(500):
            if entered.is_set():
                break
            await asyncio.sleep(0.01)
        assert entered.is_set()
        task.cancel()
        await asyncio.sleep(0.05)
        held_while_working = character_config_mutation_lock.locked()
        release.set()
        # The sync was cancelled on purpose; whether it re-raises or returns is not under test.
        with contextlib.suppress(asyncio.CancelledError):
            await task
        # A cancelled sync schedules a background publication retry. Left alone it
        # would take the character lock in the middle of a later test.
        retries = list(unsubscribe._released_derived_task_resume_tasks.values())
        for retry in retries:
            retry.cancel()
        await asyncio.gather(*retries, return_exceptions=True)
        return held_while_working

    try:
        assert asyncio.run(scenario()) is True
    finally:
        release.set()
    assert not character_config_mutation_lock.locked()


@pytest.mark.unit
@pytest.mark.parametrize(
    "meanwhile", ["kept", "deleted-meanwhile", "dated-meanwhile"],
)
def test_export_writes_sidecar_back_under_the_character_lock(stage, meanwhile):
    from utils.character_memory import character_config_mutation_lock

    cm, cards, faces = stage.cm, stage.cards, stage.faces
    _only_characters(cm, "Yui", "Mio")
    (faces / "YUI.json").write_text(json.dumps({"author": "a", "origin": "self"}), encoding="utf-8")

    async def scenario():
        async with character_config_mutation_lock:
            task = asyncio.ensure_future(cards.export_catgirl_card("Yui"))
            for _ in range(50):
                await asyncio.sleep(0.01)
            assert not task.done()
            assert "created_at" not in json.loads((faces / "YUI.json").read_text(encoding="utf-8"))
            if meanwhile == "deleted-meanwhile":
                characters = cm.load_characters()
                characters["猫娘"].pop("Yui")
                characters["当前猫娘"] = "Mio"
                cm.save_characters(characters, bypass_write_fence=True)
            elif meanwhile == "dated-meanwhile":
                dated = {"author": "a", "origin": "self", "created_at": "2026-01-01T00:00:00"}
                (faces / "YUI.json").write_text(json.dumps(dated), encoding="utf-8")
        return await task

    response = asyncio.run(scenario())
    assert response.status_code == 200
    assert _files(faces) == ["YUI.json"]  # export never renames card files
    written = json.loads((faces / "YUI.json").read_text(encoding="utf-8"))
    if meanwhile == "dated-meanwhile":
        assert written["created_at"] == "2026-01-01T00:00:00"
        assert "updated_at" not in written
    else:
        assert ("created_at" in written) is (meanwhile == "kept")


@pytest.mark.unit
def test_export_with_complete_sidecar_does_not_wait_for_the_character_lock(stage):
    from utils.character_memory import character_config_mutation_lock

    cm, cards, faces = stage.cm, stage.cards, stage.faces
    _only_characters(cm, "Yui")
    sidecar = {"author": "a", "origin": "self", "created_at": "2026-01-01T00:00:00"}
    (faces / "YUI.json").write_text(json.dumps(sidecar), encoding="utf-8")

    async def scenario():
        # A long import or Workshop sync holding the lock must not block a
        # read-only export.
        async with character_config_mutation_lock:
            return await asyncio.wait_for(cards.export_catgirl_card("Yui"), timeout=30)

    response = asyncio.run(scenario())
    assert response.status_code == 200
    assert _files(faces) == ["YUI.json"]
    assert json.loads((faces / "YUI.json").read_text(encoding="utf-8")) == sidecar


@pytest.mark.unit
def test_interrupted_rename_leftovers_are_reported_apart_from_orphans(stage, caplog):
    cm, cards, faces = stage.cm, stage.cards, stage.faces
    _only_characters(cm, "Yui")
    (faces / "Yui.png").write_bytes(b"face")
    (faces / ".neko_rename_0123_MIO.png").write_bytes(b"tmp")
    (faces / ".neko_rename_0123_MIO.json").write_text("{}", encoding="utf-8")
    (faces / ".Carol.png").write_bytes(b"unowned")

    with caplog.at_level(logging.INFO):
        assert _body(asyncio.run(cards.list_card_faces()))["names"] == ["Yui"]
        asyncio.run(cards.list_card_metas())
    orphan_lines = [r.getMessage() for r in caplog.records if "孤儿卡面文件" in r.getMessage()]
    assert orphan_lines == ["[list_card_faces] 孤儿卡面文件（无对应角色）: ['.Carol']"]
    leftovers = [r for r in caplog.records if "改名临时文件" in r.getMessage()]
    assert [r.levelno for r in leftovers] == [logging.WARNING, logging.WARNING]
    assert ".neko_rename_0123_MIO.png" in leftovers[0].getMessage()
    assert ".neko_rename_0123_MIO.json" in leftovers[1].getMessage()


@pytest.mark.unit
def test_rename_leftover_prefix_matches_two_step_rename(tmp_path, monkeypatch):
    from utils import character_memory
    from utils.card_face_files import is_card_rename_leftover

    temp_names: list[str] = []
    real_replace = os.replace

    def recording_replace(src, dst):
        temp_names.append(os.path.basename(str(dst)))
        return real_replace(src, dst)

    monkeypatch.setattr(character_memory.os, "replace", recording_replace)
    (tmp_path / "YUI.png").write_bytes(b"face")
    character_memory.two_step_samefile_rename(tmp_path / "YUI.png", tmp_path / "Yui.png")
    assert is_card_rename_leftover(temp_names[0])
    assert not is_card_rename_leftover("Yui.png") and not is_card_rename_leftover(".Carol.png")


@pytest.mark.unit
def test_refused_card_meta_update_does_not_rename_files(stage):
    cm, cards, faces = stage.cm, stage.cards, stage.faces
    _only_characters(cm, "Yui")
    (faces / "YUI.json").write_text(json.dumps({"author": "", "origin": "steam"}), encoding="utf-8")

    response = asyncio.run(cards.put_card_meta("Yui", _JsonRequest({"author": "me"})))
    assert response.status_code == 403
    assert _files(faces) == ["YUI.json"]
