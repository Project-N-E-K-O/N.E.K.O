"""Small real-package fixtures and publication fault injection for YUI builds."""
import base64
import hashlib
import json
import os
from pathlib import Path

import pytest

from scripts import pack_yui_chibi as pack
from services.pngtuber import publish
from services.pngtuber import packages as unpack


PNG_PLATE = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")

def body_bytes(label):
    import io
    from PIL import Image
    output = io.BytesIO()
    color = tuple(hashlib.sha256(label.encode()).digest()[:3])
    Image.new("RGB", (2, 2), color).save(output, format="PNG")
    return output.getvalue()


def source(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    (root / "body.png").write_bytes(body_bytes("body"))
    (root / "plate.png").write_bytes(PNG_PLATE)
    frame = {"time_ms": 0, "duration_ms": 100, "image": "body.png", "x": 1, "y": 2,
             "mouth_patch": {"image": "plate.png"}}
    track = {"duration_ms": 100, "playback": "loop", "mouth_crop": [0, 0, 2, 2], "frames": [frame]}
    metadata = {"state_count": 1, "state_catalog": [{"state_index": 0, "name": "idle"}],
                "reviewed_actions": {"version": 1, "groups": {"idle": [0]}},
                "tracked_animations": {"0": track}, "layers": [{"image": "body.png"}]}
    (root / "metadata.actions.json").write_text(json.dumps(metadata))
    (root / "model.json").write_text(json.dumps({"model_type": "pngtuber", "pngtuber": {}}))
    return root


def packs(tmp_path):
    root = tmp_path / "packs"
    root.mkdir()
    (root / "manifest.json").write_text(json.dumps({"version": 1, "models": [{"folder": "other", "untouched": True}]}))
    return root


def snapshot(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file() and ".neko-pngtuber-locks" not in p.parts}


def test_build_and_unpack_roundtrip_keeps_images_and_other_models(tmp_path):
    src, dest = source(tmp_path), packs(tmp_path)
    before = snapshot(src)
    entry = pack.build(src, dest)
    target = unpack.unpack_model(entry, dest, tmp_path / "runtime")
    assert (target / "clips/idle/frames/0000.png").read_bytes() == body_bytes("body")
    assert (target / "clips/idle/mouths/0000.png").read_bytes() == PNG_PLATE
    assert json.loads((dest / "manifest.json").read_text())["models"][0] == {"folder": "other", "untouched": True}
    assert snapshot(src) == before
    again = pack.build(src, dest)
    assert again == entry


@pytest.mark.parametrize("limit", ["MAX_COMBINED_FILES", "MAX_COMBINED_SIZE"])
def test_over_limit_build_does_not_publish_any_files(tmp_path, monkeypatch, limit):
    src, dest = source(tmp_path), packs(tmp_path)
    before = snapshot(dest)
    monkeypatch.setattr(pack, limit, 1)
    with pytest.raises(ValueError, match="combined archive limits"):
        pack.build(src, dest)
    assert snapshot(dest) == before


@pytest.mark.parametrize("failure", ["zip", "manifest.json", "model.json", "reviewed-resource-manifest.json"])
def test_publication_failure_restores_all_old_files(tmp_path, monkeypatch, failure):
    src, dest = source(tmp_path), packs(tmp_path)
    pack.build(src, dest)
    before = snapshot(dest)
    (src / "body.png").write_bytes(body_bytes("new pixels"))
    original = publish.os.replace
    fired = False

    def fail_once(a, b):
        nonlocal fired
        matches = str(b).endswith(".zip") if failure == "zip" else Path(b).name == failure
        if not fired and matches and "new" in Path(a).parts:
            fired = True
            raise OSError("injected publication failure")
        return original(a, b)

    monkeypatch.setattr(publish.os, "replace", fail_once)
    with pytest.raises(OSError, match="injected"):
        pack.build(src, dest)
    assert fired
    assert snapshot(dest) == before


def test_smaller_generation_removes_old_parts_after_success(tmp_path, monkeypatch):
    src, dest = source(tmp_path), packs(tmp_path)
    monkeypatch.setattr(pack, "PART_FILES", 1)
    old = pack.build(src, dest)
    assert len(old["archives"]) > 1
    monkeypatch.setattr(pack, "PART_FILES", 600)
    new = pack.build(src, dest)
    assert {p.name for p in dest.glob("yui-chibi-*.zip")} == {row["archive"] for row in new["archives"]}


def test_interrupted_publication_journal_is_recovered_idempotently(tmp_path):
    root = packs(tmp_path)
    before = (root / "manifest.json").read_bytes()
    tx = root / ".yui-chibi-publish"
    (tx / "old").mkdir(parents=True)
    (tx / "old/manifest.json").write_bytes(before)
    (tx / "journal.json").write_text(json.dumps([{"path": "manifest.json", "existed": True}, {"path": "yui-chibi-001.zip", "existed": False}]))
    (root / "manifest.json").write_text("partial")
    (root / "yui-chibi-001.zip").write_bytes(b"partial")
    publish.recover_publication(root)
    publish.recover_publication(root)
    assert (root / "manifest.json").read_bytes() == before
    assert not (root / "yui-chibi-001.zip").exists()


def test_simultaneous_publish_is_rejected_without_deleting_a_live_transaction(tmp_path):
    root = packs(tmp_path)
    with publish.publication_lock(root, "publish"):
        with pytest.raises(OSError):
            with publish.publication_lock(root, "publish"):
                pytest.fail("second lock acquired")


def test_source_output_overlap_rejected(tmp_path):
    src = source(tmp_path)
    with pytest.raises(ValueError, match="overlap"):
        pack.build(src, src / "packages")


@pytest.mark.parametrize("mutation", ["group", "catalog", "duration", "position", "missing"])
def test_invalid_reviewed_metadata_never_publishes(tmp_path, mutation):
    src, dest = source(tmp_path), packs(tmp_path)
    path = src / "metadata.actions.json"
    metadata = json.loads(path.read_text())
    if mutation == "group": metadata["reviewed_actions"]["groups"]["happy"] = [99]
    if mutation == "catalog": metadata["state_count"] = 2
    if mutation == "duration": metadata["tracked_animations"]["0"]["duration_ms"] = 101
    if mutation == "position": metadata["tracked_animations"]["0"]["frames"][0]["x"] = "bad"
    if mutation == "missing": metadata["tracked_animations"]["0"]["frames"][0]["image"] = "missing.png"
    path.write_text(json.dumps(metadata))
    before = snapshot(dest)
    with pytest.raises((ValueError, KeyError)):
        pack.build(src, dest)
    assert snapshot(dest) == before


def test_backup_cleanup_failure_does_not_fail_a_successful_install(tmp_path, monkeypatch, caplog):
    src, dest = source(tmp_path), packs(tmp_path)
    old = pack.build(src, dest)
    runtime = tmp_path / "runtime"
    unpack.unpack_model(old, dest, runtime)
    (src / "body.png").write_bytes(body_bytes("updated"))
    new = pack.build(src, dest)
    original = unpack.shutil.rmtree
    def occupied(path, *args, **kwargs):
        if str(path).endswith(".backup"): raise PermissionError("occupied")
        return original(path, *args, **kwargs)
    monkeypatch.setattr(unpack.shutil, "rmtree", occupied)
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        target = unpack.unpack_model(new, dest, runtime)
    assert (target / "clips/idle/frames/0000.png").read_bytes() == body_bytes("updated")


def test_only_old_owned_temp_directories_are_cleaned(tmp_path):
    src, dest = source(tmp_path), packs(tmp_path)
    entry = pack.build(src, dest)
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    stale = runtime / (".yui-chibi." + "a" * 32 + ".tmp")
    recent = runtime / (".yui-chibi." + "b" * 32 + ".tmp")
    foreign = runtime / ".yui-chibi.user.tmp"
    for p in (stale, recent, foreign): p.mkdir()
    os.utime(stale, (1, 1))
    unpack.unpack_model(entry, dest, runtime)
    assert not stale.exists()
    assert recent.exists() and foreign.exists()


def test_optional_catalog_keeps_reviewed_hashes_but_default_distribution_does_not_include_model():
    root = Path(__file__).resolve().parents[2]
    builtin = json.loads((root / "frontend/pngtuber-packs/manifest.json").read_text(encoding="utf-8"))
    assert "yui-chibi" not in {row["folder"] for row in builtin["models"]}
    catalog = json.loads((root / "static/pngtuber-catalog.json").read_text(encoding="utf-8"))
    entry = catalog["models"][0]["package"]
    assert len(entry["archives"]) == 7
    assert entry["archive_sha256"] == "946399bda0e868b35dc960e9966e31d8d3a0219a242de6e25c4d1bc98dfca9ae"
    assert sum(p["archive_size"] for p in entry["archives"]) == 280745880
    assert not list((root / "frontend/pngtuber-packs").glob("yui-chibi-*.zip"))
    from scripts import check_nuitka_dist
    assert not any(rel == "static/pngtuber/yui-chibi" for rel, _ in check_nuitka_dist._REQUIRED_ASSETS)
    shell = (root / "scripts/verify_frontend_build.sh").read_text()
    assert "for model in yui-lolita yui-origin yui-sister;" in shell


def test_installer_recovers_interrupted_publication_before_reading_parts(tmp_path):
    src, dest = source(tmp_path), packs(tmp_path)
    entry = pack.build(src, dest)
    name = entry["archive"]
    archive = dest / name
    original = archive.read_bytes()
    tx = dest / ".yui-chibi-publish"
    (tx / "old").mkdir(parents=True)
    (tx / "old" / name).write_bytes(original)
    (tx / "journal.json").write_text(json.dumps([{"path": name, "existed": True}]))
    archive.write_bytes(b"interrupted")
    target = unpack.unpack_model(entry, dest, tmp_path / "runtime")
    assert (target / "clips/idle/frames/0000.png").read_bytes() == body_bytes("body")
    assert archive.read_bytes() == original


def interrupted_generation(tmp_path):
    src, dest = source(tmp_path), packs(tmp_path)
    (dest / "manifest.json").write_text(json.dumps({"version": 1, "models": []}))
    old = pack.build(src, dest)
    original = snapshot(dest)
    (src / "body.png").write_bytes(body_bytes("new-generation"))
    new = pack.build(src, dest)
    tx = dest / ".yui-chibi-publish"
    entries = []
    for name, data in original.items():
        backup = tx / "old" / name
        backup.parent.mkdir(parents=True, exist_ok=True)
        backup.write_bytes(data)
        entries.append({"path": name, "existed": True})
    (tx / "journal.json").write_text(json.dumps(entries))
    return dest, old, new


def test_main_recovers_then_reads_and_consumes_manifest_under_one_lock(tmp_path, monkeypatch):
    dest, old, new = interrupted_generation(tmp_path)
    assert old["archive_sha256"] != new["archive_sha256"]
    monkeypatch.setattr(unpack, "PACKS_ROOT", dest)
    monkeypatch.setattr(unpack, "MANIFEST_PATH", dest / "manifest.json")
    runtime = tmp_path / "runtime"
    monkeypatch.setattr(unpack, "OUTPUT_ROOT", runtime)
    original_read = unpack._read_json
    checked = []
    def read_locked(path):
        if path == dest / "manifest.json":
            with pytest.raises(OSError):
                with publish.publication_lock(dest, "publish"):
                    pytest.fail("manifest read outside lock")
            assert not (dest / ".yui-chibi-publish/journal.json").exists()
            checked.append(True)
        return original_read(path)
    monkeypatch.setattr(unpack, "_read_json", read_locked)
    unpack.main()
    assert checked
    target = runtime / "yui-chibi"
    assert (target / "clips/idle/frames/0000.png").read_bytes() == body_bytes("body")
    assert (target / unpack.READY_MARKER).read_text() == old["archive_sha256"]


def test_public_installer_rejects_stale_entry_after_manifest_rollback(tmp_path):
    dest, old, stale = interrupted_generation(tmp_path)
    with pytest.raises(ValueError, match="does not match current"):
        unpack.unpack_model(stale, dest, tmp_path / "runtime")
    assert not (tmp_path / "runtime/yui-chibi").exists()
    target = unpack.unpack_model(old, dest, tmp_path / "runtime")
    assert (target / unpack.READY_MARKER).read_text() == old["archive_sha256"]
    assert (target / "clips/idle/frames/0000.png").read_bytes() == body_bytes("body")


def test_recovery_cleanup_interruption_does_not_replay_deleted_backups(tmp_path, monkeypatch):
    dest, old, _ = interrupted_generation(tmp_path)
    original = publish.shutil.rmtree
    def interrupted(path, *args, **kwargs):
        path = Path(path)
        if path.name == ".yui-chibi-publish":
            assert not (path / "journal.json").exists()
            original(path / "old")
            raise OSError("interrupted cleanup")
        return original(path, *args, **kwargs)
    monkeypatch.setattr(publish.shutil, "rmtree", interrupted)
    publish.recover_publication(dest)
    monkeypatch.setattr(publish.shutil, "rmtree", original)
    publish.recover_publication(dest)
    model = json.loads((dest / "manifest.json").read_text())["models"][0]
    assert model == old


def test_journal_publication_failure_never_changes_published_outputs(tmp_path, monkeypatch):
    src, dest = source(tmp_path), packs(tmp_path)
    pack.build(src, dest)
    before = snapshot(dest)
    (src / "body.png").write_bytes(body_bytes("new"))
    original = publish.os.replace
    def fail_journal(a, b):
        if Path(b).name == "journal.json":
            assert json.loads(Path(a).read_text())
            raise OSError("journal publication failed")
        return original(a, b)
    monkeypatch.setattr(publish.os, "replace", fail_journal)
    with pytest.raises(OSError, match="journal publication"):
        pack.build(src, dest)
    assert snapshot(dest) == before


def test_partial_unpublished_journal_is_discarded_without_touching_targets(tmp_path):
    dest = packs(tmp_path)
    before = (dest / "manifest.json").read_bytes()
    tx = dest / ".yui-chibi-publish"
    tx.mkdir()
    (tx / "journal.tmp").write_text('[{"path":')
    publish.recover_publication(dest)
    assert (dest / "manifest.json").read_bytes() == before
    assert not tx.exists()


def test_corrupt_installed_null_track_is_rebuilt_from_valid_archive(tmp_path):
    src, dest = source(tmp_path), packs(tmp_path)
    entry = pack.build(src, dest)
    target = unpack.unpack_model(entry, dest, tmp_path / "runtime")
    path = target / "metadata.actions.json"
    metadata = json.loads(path.read_text())
    metadata["tracked_animations"]["0"] = None
    path.write_text(json.dumps(metadata))
    unpack.unpack_model(entry, dest, tmp_path / "runtime")
    assert json.loads(path.read_text())["tracked_animations"]["0"]["playback"] == "loop"


def test_build_removes_authoring_notes_without_modifying_the_mother_source(tmp_path):
    src, dest = source(tmp_path), packs(tmp_path)
    path = src / "model.json"
    model = json.loads(path.read_text())
    model["_authoring"] = {"notes": "historical production log"}
    path.write_text(json.dumps(model))
    entry = pack.build(src, dest)
    target = unpack.unpack_model(entry, dest, tmp_path / "runtime")
    assert "_authoring" not in json.loads((target / "model.json").read_text())
    assert "_authoring" not in json.loads((dest / "yui-chibi-source/model.json").read_text())
    assert json.loads(path.read_text())["_authoring"] == model["_authoring"]


@pytest.mark.parametrize("extension", ["webp", "jpg", "gif"])
def test_non_png_mouth_patch_rejected_before_publication(tmp_path, extension):
    src, dest = source(tmp_path), packs(tmp_path)
    metadata_path = src / "metadata.actions.json"
    metadata = json.loads(metadata_path.read_text())
    metadata["tracked_animations"]["0"]["frames"][0]["mouth_patch"]["image"] = f"plate.{extension}"
    (src / f"plate.{extension}").write_bytes(b"not png")
    metadata_path.write_text(json.dumps(metadata))
    before = snapshot(dest)
    with pytest.raises(ValueError, match="mouth patch must be PNG"):
        pack.build(src, dest)
    assert snapshot(dest) == before


def test_disguised_non_png_patch_rejected_without_publishing(tmp_path):
    src, dest = source(tmp_path), packs(tmp_path)
    (src / "plate.png").write_bytes(b"RIFF webp data")
    before = snapshot(dest)
    with pytest.raises(ValueError, match="must contain PNG data"):
        pack.build(src, dest)
    assert snapshot(dest) == before


def test_publication_lock_waits_for_release_and_times_out_without_entering(tmp_path):
    import threading
    acquired, release = threading.Event(), threading.Event()
    errors = []
    def holder():
        try:
            with publish.publication_lock(tmp_path, "concurrent"):
                acquired.set()
                release.wait(3)
        except Exception as error:
            errors.append(error)
            acquired.set()
    thread = threading.Thread(target=holder)
    thread.start()
    assert acquired.wait(2)
    try:
        with pytest.raises(TimeoutError):
            with publish.publication_lock(tmp_path, "concurrent", timeout=.1):
                pytest.fail("entered held lock")
        timer = threading.Timer(.1, release.set)
        timer.start()
        try:
            with publish.publication_lock(tmp_path, "concurrent", timeout=2):
                assert release.is_set()
        finally:
            timer.join()
    finally:
        release.set()
        thread.join()
    assert not errors


def test_publication_lock_file_does_not_grow_or_require_writable_resource_root(tmp_path, monkeypatch):
    monkeypatch.setattr(publish.Path, "home", lambda: tmp_path)
    lock_root = tmp_path / ".cache/neko-pngtuber-locks"
    resource_root = tmp_path / "absent-resources"
    for _ in range(3):
        with publish.publication_lock(resource_root, "publish", immutable=True):
            pass
    assert not resource_root.exists()
    assert [path.stat().st_size for path in lock_root.iterdir()] == [1]


@pytest.mark.parametrize("name", ["idle", "happy"])
def test_duplicate_action_names_rejected_before_overwriting_or_publication(tmp_path, name):
    import copy
    src, dest = source(tmp_path), packs(tmp_path)
    path = src / "metadata.actions.json"
    metadata = json.loads(path.read_text())
    metadata["state_count"] = 2
    metadata["state_catalog"] = [{"state_index": 0, "name": name}, {"state_index": 1, "name": name}]
    metadata["tracked_animations"]["1"] = copy.deepcopy(metadata["tracked_animations"]["0"])
    metadata["reviewed_actions"]["groups"]["idle"] = [0, 1]
    path.write_text(json.dumps(metadata))
    before, source_before = snapshot(dest), snapshot(src)
    with pytest.raises(ValueError, match="Duplicate reviewed action name"):
        pack.build(src, dest)
    assert snapshot(dest) == before
    assert snapshot(src) == source_before


def test_optional_pack_can_be_built_in_an_empty_external_release_directory(tmp_path):
    src = source(tmp_path)
    dest = tmp_path / "release"
    pack.build(src, dest)
    manifest = json.loads((dest / "manifest.json").read_text())
    assert [row["folder"] for row in manifest["models"]] == ["yui-chibi"]
    assert list(dest.glob("yui-chibi-*.zip"))


def test_optional_pack_cannot_repopulate_the_builtin_pack_directory(tmp_path):
    with pytest.raises(ValueError, match="outside the source repository"):
        pack.build(tmp_path / "source", Path(pack.__file__).resolve().parents[1] / "frontend/pngtuber-packs")


@pytest.mark.parametrize("version", ["1", True, None, 2])
def test_yui_build_requires_integer_reviewed_version_before_publication(tmp_path, version):
    src, dest = source(tmp_path), packs(tmp_path)
    file = src / "metadata.actions.json"
    metadata = json.loads(file.read_text())
    metadata["reviewed_actions"] = {"version": version, "groups": {"idle": [99]}}
    file.write_text(json.dumps(metadata))
    before = snapshot(dest)
    with pytest.raises(ValueError, match="integer 1"):
        pack.build(src, dest)
    assert snapshot(dest) == before


def test_additional_layer_image_is_preserved_through_build_and_install(tmp_path):
    src, dest = source(tmp_path), packs(tmp_path)
    (src / "overlay.png").write_bytes(body_bytes("overlay"))
    file = src / "metadata.actions.json"
    metadata = json.loads(file.read_text())
    metadata["layers"].append({"image": "overlay.png", "opacity": 0.7})
    file.write_text(json.dumps(metadata))
    entry = pack.build(src, dest)
    target = unpack.unpack_model(entry, dest, tmp_path / "runtime")
    layer = json.loads((target / "metadata.actions.json").read_text())["layers"][1]
    assert (target / layer["image"]).read_bytes() == body_bytes("overlay")
    assert layer["opacity"] == 0.7


def test_overflowing_installed_track_is_rebuilt_from_valid_archive(tmp_path):
    src, dest = source(tmp_path), packs(tmp_path)
    entry = pack.build(src, dest)
    target = unpack.unpack_model(entry, dest, tmp_path / "runtime")
    file = target / "metadata.actions.json"
    metadata = json.loads(file.read_text())
    metadata["tracked_animations"]["0"]["frames"][0]["x"] = 10**400
    file.write_text(json.dumps(metadata))
    unpack.unpack_model(entry, dest, tmp_path / "runtime")
    restored = json.loads(file.read_text())
    assert restored["tracked_animations"]["0"]["frames"][0]["x"] == 1


def test_recovery_does_not_overwrite_unrelated_restore_file(tmp_path):
    dest, old, _ = interrupted_generation(tmp_path)
    sentinel = dest / "manifest.json.restore"
    sentinel.write_bytes(b"keep unrelated file")
    publish.recover_publication(dest)
    assert sentinel.read_bytes() == b"keep unrelated file"
    assert json.loads((dest / "manifest.json").read_text())["models"][0] == old
    assert list(dest.glob("manifest.json.restore-*")) == []


def test_completed_publication_residue_allows_reads_but_blocks_new_write(tmp_path, monkeypatch, caplog):
    src, dest = source(tmp_path), packs(tmp_path)
    entry = pack.build(src, dest)
    residue = dest / ".yui-chibi-publish"
    residue.mkdir()
    (residue / "old").mkdir()
    original = publish.shutil.rmtree
    def busy(path, *args, **kwargs):
        if Path(path) == residue:
            raise PermissionError("occupied completed backup")
        return original(path, *args, **kwargs)
    monkeypatch.setattr(publish.shutil, "rmtree", busy)
    target = unpack.unpack_model(entry, dest, tmp_path / "runtime")
    assert (target / "model.json").is_file()
    assert "cleanup deferred" in caplog.text
    before = (dest / "manifest.json").read_bytes()
    with pytest.raises(PermissionError, match="occupied"):
        pack.build(src, dest)
    assert (dest / "manifest.json").read_bytes() == before


def test_lock_location_is_independent_of_process_temp_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(publish.Path, "home", lambda: tmp_path / "home")
    root = tmp_path / "readonly-resource"
    with publish.publication_lock(root, "publish", immutable=True):
        files = list((tmp_path / "home/.cache/neko-pngtuber-locks").glob("*.lock"))
    assert len(files) == 1
    monkeypatch.setattr(publish.tempfile, "gettempdir", lambda: str(tmp_path / "different-temp"))
    with publish.publication_lock(root, "publish", immutable=True):
        assert list((tmp_path / "home/.cache/neko-pngtuber-locks").glob("*.lock")) == files
    assert not root.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows path aliases")
def test_case_aliases_for_one_install_target_share_the_lock(tmp_path):
    with publish.publication_lock(tmp_path / "yui-test", "install"):
        with pytest.raises(OSError):
            with publish.publication_lock(tmp_path / "YUI-TEST", "install", timeout=0):
                pytest.fail("case alias escaped the held lock")


@pytest.mark.parametrize("bad_time", [None, -1e-7, 0.3001])
def test_reviewed_fractional_timeline_tolerates_roundoff_but_not_gaps_or_negatives(bad_time):
    track = {"playback": "once", "lipsync": False, "duration_ms": 0.4, "frames": [
        {"time_ms": time, "duration_ms": duration, "x": 0, "y": 0}
        for time, duration in [(0, .1), (.1, .2), (.3, .1)]]}
    unpack._validate_reviewed_track(track)
    if bad_time is not None:
        track["frames"][2]["time_ms"] = bad_time
        with pytest.raises(ValueError, match="timeline"):
            unpack._validate_reviewed_track(track)
    else:
        track["duration_ms"] = .4001
        with pytest.raises(ValueError, match="duration"):
            unpack._validate_reviewed_track(track)


def test_writable_publication_lock_is_shared_across_different_home_settings(tmp_path, monkeypatch):
    import threading
    root = packs(tmp_path)
    monkeypatch.setattr(publish.Path, "home", lambda: tmp_path / "home-one")
    outcomes = []
    with publish.publication_lock(root, "publish"):
        monkeypatch.setattr(publish.Path, "home", lambda: tmp_path / "home-two")
        def contend():
            try:
                with publish.publication_lock(root, "publish", timeout=.05):
                    outcomes.append("entered")
            except TimeoutError:
                outcomes.append("blocked")
        thread = threading.Thread(target=contend);thread.start();thread.join(2)
        assert not thread.is_alive()
    assert outcomes == ["blocked"]


def test_publication_refuses_obsolete_part_directory_before_committing_journal(tmp_path):
    src, dest = source(tmp_path), packs(tmp_path)
    entry = pack.build(src, dest)
    collision = dest / "yui-chibi-002.zip"
    collision.mkdir();(collision / "keep.txt").write_text("preserve")
    before = (dest / "manifest.json").read_bytes()
    with pytest.raises(ValueError, match="not a regular file"):
        pack.build(src, dest)
    assert (dest / "manifest.json").read_bytes() == before
    assert (collision / "keep.txt").read_text() == "preserve"
    assert not (dest / ".yui-chibi-publish/journal.json").exists()
    unpack.unpack_model(entry, dest, tmp_path / "runtime")


@pytest.mark.parametrize("extension", ["png", "webp"])
def test_yui_build_refuses_undecodable_body_without_publishing(tmp_path, extension):
    src, dest = source(tmp_path), packs(tmp_path)
    bad = src / ("bad." + extension);bad.write_bytes(b"not image data")
    path = src / "metadata.actions.json";metadata = json.loads(path.read_text())
    metadata["tracked_animations"]["0"]["frames"][0]["image"] = bad.name
    path.write_text(json.dumps(metadata));before = snapshot(dest)
    with pytest.raises((ValueError, OSError)):
        pack.build(src, dest)
    assert snapshot(dest) == before


def test_readonly_package_lock_falls_back_without_changing_mutating_lock_identity(tmp_path, monkeypatch):
    import errno
    root = packs(tmp_path)
    real_os = publish.os
    class ScopedOS:
        def __getattr__(self, name): return getattr(real_os, name)
        def open(self, path, *args, **kwargs):
            if Path(path).is_relative_to(root):
                raise PermissionError(errno.EACCES, "read-only installed packs")
            return real_os.open(path, *args, **kwargs)
    monkeypatch.setattr(publish, "os", ScopedOS())
    monkeypatch.setattr(publish.Path, "home", lambda: tmp_path / "home")
    with publish.publication_lock(root, "publish", immutable=True):
        pass
    assert len(list((tmp_path / "home/.cache/neko-pngtuber-locks").glob("*.lock"))) == 1
    with pytest.raises(PermissionError):
        with publish.publication_lock(root, "optional-download"):
            pytest.fail("a mutating lock must not fall back to a different HOME")


def test_denied_lock_cache_in_writable_root_never_falls_back_to_home(tmp_path, monkeypatch):
    import errno
    root = packs(tmp_path);real_os = publish.os;probes = []
    class ScopedOS:
        def __getattr__(self, name): return getattr(real_os, name)
        def open(self, path, *args, **kwargs):
            if Path(path).parent == root / ".neko-pngtuber-locks":
                raise PermissionError(errno.EACCES, "lock cache denied")
            if Path(path).name.startswith(".neko-lock-probe-"):
                probes.append(Path(path))
            return real_os.open(path, *args, **kwargs)
    monkeypatch.setattr(publish, "os", ScopedOS());monkeypatch.setattr(publish.Path, "home", lambda: tmp_path / "home")
    with pytest.raises(PermissionError, match="lock cache denied"):
        with publish.publication_lock(root, "publish", immutable=True):
            pytest.fail("writable shared resource must not use a private lock")
    assert not (tmp_path / "home/.cache/neko-pngtuber-locks").exists()
    assert not list(root.glob(".neko-lock-probe-*"))
    assert len(probes) == 1


def test_unreadable_utf8_marker_is_rebuilt_from_valid_archives(tmp_path):
    src, dest = source(tmp_path), packs(tmp_path);entry = pack.build(src, dest)
    target = unpack.unpack_model(entry, dest, tmp_path / "runtime")
    (target / unpack.READY_MARKER).write_bytes(b"\xff")
    unpack.unpack_model(entry, dest, tmp_path / "runtime")
    assert (target / unpack.READY_MARKER).read_text() == entry["archive_sha256"]


def test_signature_only_mouth_png_is_rejected_before_publication(tmp_path):
    src, dest = source(tmp_path), packs(tmp_path);before = snapshot(dest)
    (src / "plate.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    with pytest.raises((ValueError, OSError)):
        pack.build(src, dest)
    assert snapshot(dest) == before


def test_recovery_restores_existing_backups_without_copying_whole_archives(tmp_path, monkeypatch):
    import errno
    dest, old, _ = interrupted_generation(tmp_path)
    def no_copy(*args, **kwargs): raise OSError(errno.ENOSPC, "no space for another volume")
    monkeypatch.setattr(publish.shutil, "copyfileobj", no_copy)
    publish.recover_publication(dest)
    assert json.loads((dest / "manifest.json").read_text())["models"][0] == old


def test_recovery_replays_after_atomic_move_before_progress_is_saved(tmp_path, monkeypatch):
    dest, old, _ = interrupted_generation(tmp_path);original = publish.os.replace;fired = False
    def interrupt(source, target):
        nonlocal fired
        original(source, target)
        if not fired and "old" in Path(source).parts:
            fired = True;raise OSError("interrupted after atomic restore")
    monkeypatch.setattr(publish.os, "replace", interrupt)
    with pytest.raises(OSError, match="after atomic restore"):
        publish.recover_publication(dest)
    publish.recover_publication(dest)
    assert json.loads((dest / "manifest.json").read_text())["models"][0] == old


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_rollback_restores_original_shared_read_permissions(tmp_path, monkeypatch):
    import stat
    src, dest = source(tmp_path), packs(tmp_path);entry = pack.build(src, dest)
    archive = dest / entry["archive"];archive.chmod(0o644)
    (src / "body.png").write_bytes(body_bytes("changed"));original = publish.os.replace;fired = False
    def fail_once(source, target):
        nonlocal fired
        if not fired and "new" in Path(source).parts and Path(target).name == "manifest.json":
            fired = True;raise OSError("publication interrupted")
        return original(source, target)
    monkeypatch.setattr(publish.os, "replace", fail_once)
    with pytest.raises(OSError): pack.build(src, dest)
    assert stat.S_IMODE(archive.stat().st_mode) == 0o644


@pytest.mark.parametrize("key", ["publish", "install", "optional-download"])
def test_writable_resource_lock_does_not_resolve_home(tmp_path, monkeypatch, key):
    def no_home(): raise RuntimeError("no HOME or passwd entry")
    monkeypatch.setattr(publish.Path, "home", no_home)
    root = tmp_path / "packs" if key != "install" else tmp_path / "installed/model"
    if key == "publish": root.mkdir()
    with publish.publication_lock(root, key): pass


@pytest.mark.parametrize("relative", [".", "static", "another/nested"])
def test_optional_staging_is_rejected_anywhere_in_source_repository(tmp_path, monkeypatch, relative):
    src = source(tmp_path);project = tmp_path / "project";project.mkdir()
    monkeypatch.setattr(pack, "__file__", str(project / "scripts/pack_yui_chibi.py"))
    with pytest.raises(ValueError, match="outside the source repository"):
        pack.build(src, project / relative)
    assert list(project.iterdir()) == []


@pytest.mark.parametrize("notes", [False, True])
def test_remaining_first_layer_preserves_distinct_source_and_nonpart_zip(tmp_path, notes):
    src, dest = source(tmp_path), packs(tmp_path)
    (src / "pose.png").write_bytes(body_bytes("pose"))
    path = src / "metadata.actions.json"
    metadata = json.loads(path.read_text());metadata["layers"][0]["image"] = "pose.png"
    path.write_text(json.dumps(metadata))
    if notes:(dest / "yui-chibi-notes.zip").write_bytes(b"notes")
    entry = pack.build(src, dest);target = unpack.unpack_model(entry, dest, tmp_path / "runtime")
    layer = json.loads((target / "metadata.actions.json").read_text())["layers"][0]
    assert (target / layer["image"]).read_bytes() == body_bytes("pose")
    if notes:assert (dest / "yui-chibi-notes.zip").read_bytes() == b"notes"

def test_remaining_corrupt_static_layer_does_not_publish(tmp_path):
    src, dest = source(tmp_path), packs(tmp_path);before = snapshot(dest)
    path = src / "metadata.actions.json";metadata = json.loads(path.read_text())
    metadata["layers"].append({"image":"overlay.png"});path.write_text(json.dumps(metadata))
    (src / "overlay.png").write_bytes(b"not a png")
    with pytest.raises(ValueError, match="image"):
        pack.build(src, dest)
    assert snapshot(dest) == before

def test_remaining_shared_readonly_reader_never_enters_recovery_under_home_lock(tmp_path, monkeypatch):
    import errno
    root = packs(tmp_path);real_os = publish.os;entered = []
    class DeniedOS:
        def __getattr__(self,name): return getattr(real_os,name)
        def open(self,path,*args,**kwargs):
            if Path(path).is_relative_to(root):raise PermissionError(errno.EACCES,"reader denied")
            return real_os.open(path,*args,**kwargs)
    monkeypatch.setattr(publish,"os",DeniedOS());monkeypatch.setattr(publish.Path,"home",lambda:tmp_path/"reader-home")
    monkeypatch.setattr(unpack,"recover_publication",lambda root:entered.append(root))
    with pytest.raises(PermissionError):unpack.unpack_model({"folder":"test"},root,tmp_path/"out")
    assert entered == []
    assert not (tmp_path/"reader-home/.cache/neko-pngtuber-locks").exists()


def incompatible_png(kind):
    if kind == "truncated":
        return PNG_PLATE[:24]
    import io
    from PIL import Image
    output = io.BytesIO()
    Image.new("RGB", (2, 2), "red").save(output, format="JPEG")
    return output.getvalue()


@pytest.mark.parametrize("relative", ["idle.png", "assets/idle-first.png"])
@pytest.mark.parametrize("kind", ["truncated", "jpeg"])
def test_review_compatibility_png_is_validated_before_publication(tmp_path, relative, kind):
    src, dest = source(tmp_path), packs(tmp_path)
    compatibility = tmp_path / "compatibility"
    (compatibility / "assets").mkdir(parents=True)
    for name in ("idle.png", "assets/idle-first.png"):
        (compatibility / name).write_bytes(PNG_PLATE)
    (compatibility / relative).write_bytes(incompatible_png(kind))
    before = snapshot(dest)
    with pytest.raises(ValueError, match="image|PNG"):
        pack.build(src, dest, compatibility)
    assert snapshot(dest) == before


def test_review_valid_compatibility_png_bytes_are_not_reencoded(tmp_path):
    src, dest = source(tmp_path), packs(tmp_path)
    compatibility = tmp_path / "compatibility"
    (compatibility / "assets").mkdir(parents=True)
    expected = {name: body_bytes(name) for name in ("idle.png", "assets/idle-first.png")}
    for name, content in expected.items():
        (compatibility / name).write_bytes(content)
    entry = pack.build(src, dest, compatibility)
    target = unpack.unpack_model(entry, dest, tmp_path / "runtime")
    assert {name: (target / name).read_bytes() for name in expected} == expected


@pytest.mark.parametrize("relative", ["idle.png", "assets/idle-first.png"])
@pytest.mark.parametrize("damage", ["missing-same-count", "truncated", "jpeg"])
@pytest.mark.parametrize("versioned", [False, True])
@pytest.mark.parametrize("spelling", ["lower", "upper", "mixed"])
def test_review_ready_installation_repairs_compatibility_png(tmp_path, relative, damage, versioned, spelling):
    src, dest = source(tmp_path), packs(tmp_path)
    entry = pack.build(src, dest)
    if versioned:
        entry = {**entry, "folder": "yui-chibi-" + entry["archive_sha256"][:16]}
    if spelling != "lower":
        entry = {**entry, "folder": entry["folder"].upper() if spelling == "upper" else entry["folder"].replace("yui-chibi", "Yui-Chibi")}
        (dest / "manifest.json").write_text(json.dumps({"version": 1, "models": [entry]}), encoding="utf-8")
    install = unpack.unpack_private_model if versioned else unpack.unpack_model
    target = install(entry, dest, tmp_path / "runtime")
    expected = (target / relative).read_bytes()
    if damage == "missing-same-count":
        (target / relative).unlink()
        (target / "notes.txt").write_text("not a compatibility image")
    else:
        (target / relative).write_bytes(incompatible_png(damage))
    repaired = install(entry, dest, tmp_path / "runtime")
    assert (repaired / relative).read_bytes() == expected
    assert not (repaired / "notes.txt").exists()
