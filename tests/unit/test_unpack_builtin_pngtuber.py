import base64
import hashlib
import json
import os
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import unpack_builtin_pngtuber


PROJECT_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("winerror", [5, 32, 33, None])
def test_directory_replacement_has_bounded_permission_retries(tmp_path, monkeypatch, winerror):
    from services.pngtuber import packages
    source = tmp_path / "source"
    source.mkdir()
    target = tmp_path / "target"
    attempts = []
    sleeps = []
    clock = [0.0]

    def sleep(delay):
        sleeps.append(delay)
        assert len(sleeps) < 100, "retry loop did not respect its deadline"
        clock[0] += delay

    def denied(path, destination):
        attempts.append(path)
        error = PermissionError("permanent permission denial")
        if winerror is not None:
            error.winerror = winerror
        raise error

    monkeypatch.setattr(Path, "rename", denied)
    monkeypatch.setattr(packages, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep))
    with pytest.raises(PermissionError, match="permanent"):
        packages._rename_installed_directory(source, target, timeout=0.05)
    if winerror is None:
        assert attempts == [source] and sleeps == []
    else:
        assert len(attempts) > 1
        assert len(attempts) == len(sleeps) + 1
        assert all(0 < delay <= 0.05 for delay in sleeps)
        assert clock[0] == pytest.approx(0.05)
    assert source.is_dir() and not target.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows directory sharing semantics")
@pytest.mark.parametrize("persistent", [False, True])
def test_directory_replacement_retries_real_windows_reader_handle(tmp_path, monkeypatch, persistent):
    from services.pngtuber import packages

    source, target = tmp_path / "source", tmp_path / "target"
    source.mkdir()
    (source / "marker").write_text("verified", encoding="utf-8")
    reader = (source / "marker").open("rb")
    denied_codes, sleeps, clock = [], [], [0.0]
    rename = Path.rename

    def observed_rename(path, destination):
        try:
            if path == source and persistent and reader.closed:
                error = PermissionError("continued directory denial")
                error.winerror = 5
                raise error
            return rename(path, destination)
        except PermissionError as error:
            if path == source:
                denied_codes.append(getattr(error, "winerror", None))
            raise

    def release_reader(delay):
        sleeps.append(delay)
        assert len(sleeps) < 100, "reader-handle retry did not respect its deadline"
        clock[0] += delay
        reader.close()

    monkeypatch.setattr(Path, "rename", observed_rename)
    # Release at the retry boundary, independent of CI thread scheduling speed.
    monkeypatch.setattr(packages, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=release_reader))
    try:
        if persistent:
            with pytest.raises(PermissionError, match="continued directory denial"):
                packages._rename_installed_directory(source, target)
        else:
            packages._rename_installed_directory(source, target)
    finally:
        reader.close()
    assert denied_codes[0] in {5, 32, 33}
    if persistent:
        assert 1 < len(denied_codes) < 100
        assert len(denied_codes) == len(sleeps) + 1
        assert clock[0] == pytest.approx(1.0)
        assert source.is_dir() and not target.exists()
    else:
        assert len(denied_codes) == len(sleeps) == 1
        assert not source.exists()
        assert (target / "marker").read_text(encoding="utf-8") == "verified"


def _write_valid_pack(packs_root: Path, folder: str = "yui-test") -> dict:
    packs_root.mkdir(parents=True, exist_ok=True)
    members = {
        "idle.png": base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="),
        "layers/layer.png": base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="),
        "metadata.pngtube-remix.json": json.dumps(
            {"layers": [{"image": "layers/layer.png"}]}
        ).encode(),
        "model.json": json.dumps(
            {
                "model_type": "pngtuber",
                "pngtuber": {
                    "idle_image": "idle.png",
                    "talking_image": "idle.png",
                    "layered_metadata": "metadata.pngtube-remix.json",
                },
            }
        ).encode(),
    }
    archive_path = packs_root / f"{folder}.zip"
    with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return {
        "folder": folder,
        "archive": archive_path.name,
        "archive_sha256": hashlib.sha256(archive_path.read_bytes()).hexdigest(),
        "file_count": len(members),
        "unpacked_size": sum(len(data) for data in members.values()),
    }


def test_production_pngtuber_packs_unpack_for_static_serving(tmp_path):
    manifest = json.loads(
        (PROJECT_ROOT / "frontend" / "pngtuber-packs" / "manifest.json").read_text(
            encoding="utf-8"
        )
    )
    output_root = tmp_path / "static" / "pngtuber"

    for model in manifest["models"]:
        target = unpack_builtin_pngtuber.unpack_model(
            model,
            PROJECT_ROOT / "frontend" / "pngtuber-packs",
            output_root,
        )
        assert (target / "model.json").is_file()
        config = json.loads((target / "model.json").read_text(encoding="utf-8"))[
            "pngtuber"
        ]
        assert (target / config["layered_metadata"]).is_file()
        assert (target / unpack_builtin_pngtuber.READY_MARKER).read_text(
            encoding="utf-8"
        ) == model["archive_sha256"]

    assert sorted(path.name for path in output_root.iterdir() if path.name != ".neko-pngtuber-locks") == [
        "yui-lolita",
        "yui-origin",
        "yui-sister",
    ]


def test_unpack_builtin_pngtuber_rejects_path_traversal(tmp_path):
    packs_root = tmp_path / "packs"
    packs_root.mkdir()
    archive_path = packs_root / "unsafe.zip"
    with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("../escape.png", b"escape")
    digest = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    model = {
        "folder": "unsafe",
        "archive": archive_path.name,
        "archive_sha256": digest,
        "file_count": 1,
        "unpacked_size": len(b"escape"),
    }

    with pytest.raises(ValueError, match="unsafe archive path"):
        unpack_builtin_pngtuber.unpack_model(
            model,
            packs_root,
            tmp_path / "static" / "pngtuber",
        )

    assert not (tmp_path / "static" / "escape.png").exists()


@pytest.mark.parametrize("folder", ["bad\\outside", "bad\\", "bad/"])
def test_unpack_builtin_pngtuber_rejects_non_posix_folder(folder, tmp_path):
    model = {
        "folder": folder,
        "archive": "missing.zip",
        "archive_sha256": "0" * 64,
    }

    with pytest.raises(ValueError, match="invalid built-in PNGTuber folder"):
        unpack_builtin_pngtuber.unpack_model(
            model,
            tmp_path / "packs",
            tmp_path / "static" / "pngtuber",
        )


def test_publish_failure_restores_previous_pngtuber_model(monkeypatch, tmp_path):
    packs_root = tmp_path / "packs"
    output_root = tmp_path / "static" / "pngtuber"
    model = _write_valid_pack(packs_root)
    target_dir = output_root / model["folder"]
    target_dir.mkdir(parents=True)
    (target_dir / "previous.txt").write_text("previous", encoding="utf-8")

    original_rename = Path.rename

    def fail_new_model_publish(path: Path, target: Path):
        if path.name.endswith(".tmp") and Path(target) == target_dir:
            raise OSError("injected publish failure")
        return original_rename(path, target)

    monkeypatch.setattr(Path, "rename", fail_new_model_publish)

    with pytest.raises(OSError, match="injected publish failure"):
        unpack_builtin_pngtuber.unpack_model(model, packs_root, output_root)

    assert (target_dir / "previous.txt").read_text(encoding="utf-8") == "previous"
    assert not (output_root / ".yui-test.backup").exists()
    assert not list(output_root.glob(".yui-test.*.tmp"))


def test_next_build_restores_leftover_pngtuber_backup(tmp_path):
    packs_root = tmp_path / "packs"
    packs_root.mkdir()
    output_root = tmp_path / "static" / "pngtuber"
    backup_dir = output_root / ".yui-test.backup"
    backup_dir.mkdir(parents=True)
    (backup_dir / "previous.txt").write_text("previous", encoding="utf-8")
    model = {
        "folder": "yui-test",
        "archive": "missing.zip",
        "archive_sha256": "0" * 64,
        "file_count": 1,
        "unpacked_size": 1,
    }

    with pytest.raises(ValueError, match="archive missing"):
        unpack_builtin_pngtuber.unpack_model(model, packs_root, output_root)

    target_dir = output_root / "yui-test"
    assert (target_dir / "previous.txt").read_text(encoding="utf-8") == "previous"
    assert not backup_dir.exists()


def test_frontend_build_scripts_unpack_builtin_pngtuber_models():
    shell_build = (PROJECT_ROOT / "build_frontend.sh").read_text(encoding="utf-8")
    batch_build = (PROJECT_ROOT / "build_frontend.bat").read_text(encoding="utf-8")

    assert "scripts/unpack_builtin_pngtuber.py" in shell_build
    assert "scripts\\unpack_builtin_pngtuber.py" in batch_build


def _multipart(packs, *, duplicate=False):
    model = _write_valid_pack(packs)
    with zipfile.ZipFile(packs / model["archive"]) as archive:
        members = [(info.filename, archive.read(info)) for info in archive.infolist()]
    groups = [members[:2], members[2:]]
    if duplicate:
        groups[1].append(members[0])
    parts = []
    for index, group in enumerate(groups):
        name = f"part-{index}.zip"
        path = packs / name
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            for key, value in group:
                archive.writestr(key, value)
        parts.append(
            {
                "archive": name,
                "archive_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "archive_size": path.stat().st_size,
                "file_count": len(group),
                "unpacked_size": sum(len(value) for _, value in group),
            }
        )
    model.update(
        archive=parts[0]["archive"],
        archives=parts,
        archive_sha256=unpack_builtin_pngtuber.parts_fingerprint(parts),
        file_count=sum(p["file_count"] for p in parts),
        unpacked_size=sum(p["unpacked_size"] for p in parts),
    )
    return model


def test_multipart_unpack_is_complete_and_idempotent(tmp_path, capsys):
    packs, output = tmp_path / "packs", tmp_path / "out"
    model = _multipart(packs)
    target = unpack_builtin_pngtuber.unpack_model(model, packs, output)
    before = (target / "model.json").stat().st_mtime_ns
    unpack_builtin_pngtuber.unpack_model(model, packs, output)
    assert (target / "layers/layer.png").read_bytes() == base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
    assert (target / "model.json").stat().st_mtime_ns == before
    assert "up to date, skip" in capsys.readouterr().out


@pytest.mark.parametrize(
    "failure",
    ["missing", "checksum", "fingerprint", "duplicate", "part-path", "limit", "total"],
)
def test_multipart_rejection_keeps_existing_model(tmp_path, monkeypatch, failure):
    packs, output = tmp_path / "packs", tmp_path / "out"
    model = _multipart(packs, duplicate=failure == "duplicate")
    target = output / model["folder"]
    target.mkdir(parents=True)
    (target / "previous.txt").write_text("previous")
    if failure == "missing":
        (packs / model["archives"][1]["archive"]).unlink()
    elif failure == "checksum":
        (packs / model["archives"][1]["archive"]).write_bytes(b"damaged")
    elif failure == "fingerprint":
        model["archives"][1]["archive_sha256"] = "0" * 64
    elif failure == "part-path":
        model["archives"][1]["archive"] = "../outside.zip"
        model["archive_sha256"] = unpack_builtin_pngtuber.parts_fingerprint(
            model["archives"]
        )
    elif failure == "limit":
        monkeypatch.setattr(unpack_builtin_pngtuber, "MAX_ARCHIVE_FILES", 1)
    elif failure == "total":
        monkeypatch.setattr(unpack_builtin_pngtuber, "MAX_COMBINED_SIZE", 1)
    with pytest.raises(ValueError):
        unpack_builtin_pngtuber.unpack_model(model, packs, output)
    assert (target / "previous.txt").read_text() == "previous"
    assert not list(output.glob("*.tmp"))


def test_tracked_frames_and_mouth_plates_must_exist(tmp_path):
    model = _write_valid_pack(tmp_path / "packs")
    target = unpack_builtin_pngtuber.unpack_model(
        model, tmp_path / "packs", tmp_path / "out"
    )
    metadata = target / "metadata.pngtube-remix.json"
    value = json.loads(metadata.read_text())
    value["tracked_animations"] = {
        "0": {
            "frames": [{"image": "idle.png", "mouth_patch": {"image": "missing.png"}}]
        }
    }
    metadata.write_text(json.dumps(value))
    with pytest.raises(ValueError, match="missing tracked image"):
        unpack_builtin_pngtuber._validate_package(target)


def test_multipart_publish_failure_rolls_back(monkeypatch, tmp_path):
    model = _multipart(tmp_path / "packs")
    target = tmp_path / "out" / model["folder"]
    target.mkdir(parents=True)
    (target / "previous.txt").write_text("previous")
    rename = Path.rename

    def fail_publish(path, destination):
        if path.name.endswith(".tmp"):
            raise OSError("publish failed")
        return rename(path, destination)

    monkeypatch.setattr(Path, "rename", fail_publish)
    with pytest.raises(OSError, match="publish failed"):
        unpack_builtin_pngtuber.unpack_model(
            model, tmp_path / "packs", tmp_path / "out"
        )
    assert (target / "previous.txt").read_text() == "previous"


@pytest.mark.parametrize("with_manifest", [False, True])
def test_legacy_single_archive_accepts_uppercase_hash_without_mutating_manifest(tmp_path, with_manifest):
    packs_root = tmp_path / "packs"
    entry = _write_valid_pack(packs_root)
    entry["archive_sha256"] = entry["archive_sha256"].upper()
    before = dict(entry)
    if with_manifest:
        (packs_root / "manifest.json").write_text(json.dumps({"version": 1, "models": [entry]}))
    target = unpack_builtin_pngtuber.unpack_model(entry, packs_root, tmp_path / "runtime")
    assert (target / unpack_builtin_pngtuber.READY_MARKER).read_text() == entry["archive_sha256"].lower()
    assert entry == before
    assert unpack_builtin_pngtuber.unpack_model(entry, packs_root, tmp_path / "runtime") == target


@pytest.mark.parametrize("name", ["clips/COM\u00b9.webp", "clips/LPT\u00b2.png", "clips/body.png:meta", "clips/CON.png", "NUL", "clips/com1.webp", "clips/LPT9.txt", "clips/aux .png", "clips/CONIN$", "clips/frame.png.", "clips/frame.png ", "clips/bad?.png", "clips/bad\x00.png"])
def test_nonportable_windows_member_path_is_rejected(name):
    assert unpack_builtin_pngtuber._safe_relative_path(name) is None


@pytest.mark.parametrize("name", ["clips/cone.png", "clips/com10.webp", "clips/frame-1.png", "clips/a.b.png"])
def test_portable_names_resembling_devices_remain_accepted(name):
    assert str(unpack_builtin_pngtuber._safe_relative_path(name)) == name


def test_nonportable_archive_member_is_rejected_before_install_and_keeps_old_model(tmp_path):
    packs_root = tmp_path / "packs"
    old = _write_valid_pack(packs_root)
    output = tmp_path / "runtime"
    target = unpack_builtin_pngtuber.unpack_model(old, packs_root, output)
    previous = (target / "model.json").read_bytes()
    archive_path = packs_root / old["archive"]
    with zipfile.ZipFile(archive_path, "a") as archive:
        archive.writestr("clips/frame.png:meta", b"bad")
    candidate = {**old, "archive_sha256": hashlib.sha256(archive_path.read_bytes()).hexdigest(), "file_count": old["file_count"] + 1, "unpacked_size": old["unpacked_size"] + 3}
    with pytest.raises(ValueError, match="unsafe archive path"):
        unpack_builtin_pngtuber.unpack_model(candidate, packs_root, output)
    assert (target / "model.json").read_bytes() == previous
    assert not (output / ".yui-test.backup").exists()


@pytest.mark.parametrize("rehash", [False, True])
def test_multipart_uppercase_hashes_are_accepted_without_mutating_manifest(tmp_path, rehash):
    import copy
    packs, output = tmp_path / "packs", tmp_path / "out"
    model = _multipart(packs)
    for part in model["archives"]:
        part["archive_sha256"] = part["archive_sha256"].upper()
    if rehash:
        model["archive_sha256"] = unpack_builtin_pngtuber.parts_fingerprint(model["archives"])
    model["archive_sha256"] = model["archive_sha256"].upper()
    before = copy.deepcopy(model)
    target = unpack_builtin_pngtuber.unpack_model(model, packs, output)
    unpack_builtin_pngtuber.unpack_model(model, packs, output)
    assert model == before
    assert (target / "layers/layer.png").read_bytes() == base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")


@pytest.mark.parametrize("installer_marker", [False, True])
def test_frontend_unpack_preserves_local_optional_resources_and_stops_before_install(
    tmp_path, monkeypatch, installer_marker
):
    packs = tmp_path / "packs"
    package = _write_valid_pack(packs)
    manifest = packs / "manifest.json"
    manifest.write_text(json.dumps({"version": 1, "models": [package]}))
    static = tmp_path / "static"
    output = static / "pngtuber"
    stale = output / "yui-chibi"
    stale.mkdir(parents=True)
    (stale / "old.webp").write_bytes(b"old build")
    if installer_marker:
        (stale / unpack_builtin_pngtuber.READY_MARKER).write_text("old version")
    before = {p.name: p.read_bytes() for p in stale.iterdir()}
    keep = output / "custom-model"
    keep.mkdir()
    catalog = static / "pngtuber-catalog.json"
    catalog.write_text(json.dumps({"version": 1, "models": [{"package": {"folder": "yui-chibi"}}]}))
    monkeypatch.setattr(unpack_builtin_pngtuber, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(unpack_builtin_pngtuber, "PACKS_ROOT", packs)
    monkeypatch.setattr(unpack_builtin_pngtuber, "MANIFEST_PATH", manifest)
    monkeypatch.setattr(unpack_builtin_pngtuber, "OUTPUT_ROOT", output)
    with pytest.raises(ValueError, match="source resources preserved") as error:
        unpack_builtin_pngtuber.main()
    assert "update any character references before rebuilding" in str(error.value)
    assert {p.name: p.read_bytes() for p in stale.iterdir()} == before
    assert keep.is_dir()
    assert not (output / package["folder"]).exists()
    moved = tmp_path / "user-models" / "yui-chibi"
    moved.parent.mkdir()
    stale.rename(moved)  # Explicit migration by the developer, never by the build.
    unpack_builtin_pngtuber.main()
    assert (output / package["folder"] / "model.json").is_file()
    unpack_builtin_pngtuber.main()
    assert {p.name: p.read_bytes() for p in moved.iterdir()} == before
    assert keep.is_dir()


@pytest.mark.parametrize("folder", ["../outside", "builtin", "BUILTIN", "BuiltIn"])
@pytest.mark.parametrize("builtin_folder", ["builtin", "BUILTIN"])
def test_optional_build_check_rejects_unsafe_or_case_equivalent_builtin_folders(
    tmp_path, folder, builtin_folder
):
    output = tmp_path / "pngtuber"
    keep = output / "builtin"
    keep.mkdir(parents=True)
    (keep / "local-edit.webp").write_bytes(b"keep this model")
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({"version": 1, "models": [{"package": {"folder": folder}}]}))
    with pytest.raises(ValueError):
        unpack_builtin_pngtuber.check_optional_build_outputs(catalog, output, [{"folder": builtin_folder}])
    assert keep.is_dir()
    assert (keep / "local-edit.webp").read_bytes() == b"keep this model"


def test_legacy_safe_single_directory_name_with_dot_still_installs(tmp_path):
    packs = tmp_path / "packs"
    entry = _write_valid_pack(packs, "yui.test")
    target = unpack_builtin_pngtuber.unpack_model(entry, packs, tmp_path / "runtime")
    assert target.name == "yui.test"
    assert (target / "model.json").is_file()


def test_optional_interrupted_install_backup_is_rejected_without_deletion(tmp_path):
    root = tmp_path / "pngtuber"
    backup = root / ".yui-chibi.backup"
    backup.mkdir(parents=True)
    sentinel = backup / "local.webp"
    sentinel.write_bytes(b"preserve")
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({"version": 1, "models": [{"package": {"folder": "yui-chibi"}}]}))
    with pytest.raises(ValueError, match="preserved"):
        unpack_builtin_pngtuber.check_optional_build_outputs(catalog, root, [])
    assert sentinel.read_bytes() == b"preserve"


def test_dist_verification_rejects_optional_backup_directory(tmp_path, monkeypatch, capsys):
    from scripts import check_nuitka_dist as check
    (tmp_path / "static/pngtuber/.yui-chibi.backup").mkdir(parents=True)
    monkeypatch.setattr(check, "_REQUIRED_ASSETS", [])
    monkeypatch.setattr(check, "_check_plugin_tomls", lambda root: [])
    assert check.main([str(tmp_path)]) == 1
    assert "optional YUI Chibi assets must not be bundled" in capsys.readouterr().err


def test_optional_recent_install_stage_is_rejected_without_deleting_it(tmp_path, monkeypatch, capsys):
    from scripts import check_nuitka_dist as check
    output = tmp_path / "static/pngtuber";stage = output / (".yui-chibi." + "a"*32 + ".tmp")
    stage.mkdir(parents=True);(stage / "body.png").write_bytes(b"preserve")
    catalog = tmp_path / "catalog.json";catalog.write_text(json.dumps({"version":1,"models":[{"package":{"folder":"yui-chibi"}}]}))
    with pytest.raises(ValueError, match="preserved"):
        unpack_builtin_pngtuber.check_optional_build_outputs(catalog, output, [])
    monkeypatch.setattr(check, "_REQUIRED_ASSETS", []);monkeypatch.setattr(check, "_check_plugin_tomls", lambda root: [])
    assert check.main([str(tmp_path)]) == 1;assert (stage / "body.png").read_bytes() == b"preserve"


@pytest.mark.parametrize("frames", [2, 3])
def test_reviewed_cumulative_integer_overflow_is_a_validation_error(frames):
    big = 10**308
    track = {"playback":"loop", "duration_ms":big, "lipsync":False,
             "frames":[{"time_ms":0 if i == 0 else big,"duration_ms":big,"x":0,"y":0} for i in range(frames)]}
    with pytest.raises(ValueError, match="cumulative"):
        unpack_builtin_pngtuber._validate_reviewed_track(track)


def test_corrupt_overflowing_installation_rebuilds_from_the_valid_archive(tmp_path):
    packs = tmp_path / "packs"; model = _write_valid_pack(packs)
    target = unpack_builtin_pngtuber.unpack_model(model, packs, tmp_path / "output")
    metadata = target / "metadata.pngtube-remix.json"; original = metadata.read_bytes(); big = 10**308
    track = {"playback":"loop", "duration_ms":big, "lipsync":False,
             "frames":[{"time_ms":i*big,"duration_ms":big,"x":0,"y":0,"image":"layers/layer.png"} for i in range(2)]}
    metadata.write_text(json.dumps({"layers":[{"image":"layers/layer.png"}],"state_count":1,"state_catalog":[{"state_index":0}],
        "reviewed_actions":{"version":1,"groups":{"idle":[0]}},"tracked_animations":{"0":track}}))
    unpack_builtin_pngtuber.unpack_model(model, packs, tmp_path / "output")
    assert metadata.read_bytes() == original


def test_finite_large_cumulative_duration_keeps_normal_validation():
    big = 10**100
    unpack_builtin_pngtuber._validate_reviewed_track({"playback":"once","duration_ms":2*big,"lipsync":False,
        "frames":[{"time_ms":i*big,"duration_ms":big,"x":0,"y":0} for i in range(2)]})


@pytest.mark.parametrize("part_hash", [False, True])
def test_archive_parser_rejects_numeric_digest_at_both_manifest_boundaries(tmp_path, part_hash):
    model = _multipart(tmp_path / "packs") if part_hash else _write_valid_pack(tmp_path / "packs")
    if part_hash:
        model["archives"][0]["archive_sha256"] = 10**63
        model["archive_sha256"] = unpack_builtin_pngtuber.parts_fingerprint(model["archives"])
    else: model["archive_sha256"] = 10**63
    with pytest.raises(ValueError, match="archive hash"):
        unpack_builtin_pngtuber._archive_parts(model)


@pytest.mark.parametrize("kind",["config","layer"])
def test_remaining_corrupt_images_rejected(tmp_path,kind):
    model=_write_valid_pack(tmp_path/"packs")
    target=unpack_builtin_pngtuber.unpack_model(model,tmp_path/"packs",tmp_path/"out")
    image=target/("idle.png" if kind=="config" else "layers/layer.png");image.write_bytes(b"broken")
    with pytest.raises(ValueError,match="image"):unpack_builtin_pngtuber._validate_package(target)


@pytest.mark.parametrize("name", [
    "yui-chibi-" + "a" * 16,
    ".yui-chibi-" + "a" * 16 + ".backup",
    ".yui-chibi-" + "a" * 16 + "." + "b" * 32 + ".tmp",
    "YUI-CHIBI-" + "A" * 16,
    ".YUI-CHIBI-" + "A" * 16 + ".backup",
])
def test_review_build_rejects_versioned_optional_artifacts_without_deleting(tmp_path, name):
    output = tmp_path / "static/pngtuber"
    target = output / name
    target.mkdir(parents=True)
    (target / "keep.txt").write_text("preserve")
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({"version": 1, "models": [{"package": {"folder": "yui-chibi"}}]}))
    with pytest.raises(ValueError, match="preserved"):
        unpack_builtin_pngtuber.check_optional_build_outputs(catalog, output, [])
    assert (target / "keep.txt").read_text() == "preserve"


@pytest.mark.parametrize("name", ["yui-chibi-notes", "yui-chibi-" + "a" * 15, "yui-chibi-" + "a" * 17])
def test_review_build_keeps_unrelated_optional_lookalike_directories(tmp_path, name):
    output = tmp_path / "static/pngtuber"
    target = output / name
    target.mkdir(parents=True)
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({"version": 1, "models": [{"package": {"folder": "yui-chibi"}}]}))
    unpack_builtin_pngtuber.check_optional_build_outputs(catalog, output, [])
    assert target.is_dir()

def test_remaining_fragment_layer_path_is_rejected(tmp_path):
    model=_write_valid_pack(tmp_path/"packs")
    target=unpack_builtin_pngtuber.unpack_model(model,tmp_path/"packs",tmp_path/"out")
    metadata=target/"metadata.pngtube-remix.json";value=json.loads(metadata.read_text())
    (target/"layers/eye#closed.png").write_bytes((target/"layers/layer.png").read_bytes())
    value["layers"][0]["image"]="layers/eye#closed.png";metadata.write_text(json.dumps(value))
    with pytest.raises(ValueError,match="image path"):unpack_builtin_pngtuber._validate_package(target)


def test_remaining_repeated_validation_reuses_decode_but_detects_image_changes(tmp_path,monkeypatch):
    from PIL import Image
    model=_write_valid_pack(tmp_path/"packs");target=unpack_builtin_pngtuber.unpack_model(model,tmp_path/"packs",tmp_path/"out")
    unpack_builtin_pngtuber._decode_image.cache_clear();original=Image.open;calls=[]
    def opened(*args,**kwargs):calls.append(args[0]);return original(*args,**kwargs)
    monkeypatch.setattr(Image,"open",opened)
    unpack_builtin_pngtuber._validate_package(target);assert calls
    calls.clear();unpack_builtin_pngtuber._validate_package(target);assert calls==[]
    (target/"idle.png").write_bytes(b"")
    with pytest.raises(ValueError,match="image"):unpack_builtin_pngtuber._validate_package(target)
