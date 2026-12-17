import asyncio
import json
import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from main_logic.watch_together import library as library_module
from main_logic.watch_together import maintenance
from main_logic.watch_together.library import Library

JOB_A, JOB_B, JOB_C = "a" * 32, "b" * 32, "c" * 32
DAY, HOUR = 24 * 3600, 3600
NOW = datetime.now(timezone.utc)


@pytest.fixture(autouse=True)
def valid_media_probe(monkeypatch):
    # Fixture media are placeholder bytes; probing has its own tests.
    monkeypatch.setattr(library_module, "_probe_media", lambda *args: True)
    monkeypatch.setattr(library_module, "_prewarm_probes", lambda keys: None)


def staged(source: Path, job: str, tag: str, *, timeline=True, video_bytes=8) -> Path:
    folder = source / job
    (folder / "frames").mkdir(parents=True)
    (folder / "video.mp4").write_bytes(tag.encode() * video_bytes)
    (folder / "comment-0.wav").write_bytes(f"audio-{tag}".encode())
    (folder / "cover.jpg").write_bytes(f"cover-{tag}".encode())
    (folder / "frames" / "0001.jpg").write_bytes(f"frame-{tag}".encode())
    (folder / "evidence.json").write_text(json.dumps({"title": tag}))
    if timeline:
        (folder / "timeline.json").write_text(json.dumps({
            "status": "ready", "title": f"Title {tag}", "duration": 30,
            "video": f"/media/{job}/video.mp4", "cover": f"/media/{job}/cover.jpg",
            "events": [{"at": 1, "duration": 1, "audio": f"/media/{job}/comment-0.wav", "text": "x"}]}))
    return folder


def age(path: Path, seconds: float) -> None:
    stamp = time.time() - seconds
    for item in [*path.rglob("*"), path] if path.is_dir() else [path]:
        os.utime(item, (stamp, stamp))


def versions(library):
    with library.connect() as db:
        return {(row["job"], row["version"]): json.loads(row["manifest"])
                for row in db.execute("SELECT job, version, manifest FROM versions")}


def add(library, tmp_path, job, tag, *, imported, played=None, video_bytes=8):
    """Import one ready video and set when it was imported and last played."""
    source = tmp_path / f"source-{tag}"
    staged(source, job, tag, video_bytes=video_bytes)
    before = set(versions(library))
    library.import_sources([source], write_report=False)
    [key] = set(versions(library)) - before
    with library.connect() as db:
        db.execute("UPDATE versions SET imported_at=? WHERE job=? AND version=?", (imported.isoformat(), *key))
    if played is not None:
        watch = library.start_watch(*key, "cat")
        library.record_watch(watch, 3.0, {"type": "play"})
        with library.connect() as db:
            db.execute("UPDATE watches SET last_watched=? WHERE id=?", (played.isoformat(), watch))
    return key


def objects_of(library, key):
    return {name: library.objects / entry["sha256"] for name, entry in versions(library)[key].items()}


# Staging


def test_imported_staging_copy_is_deleted_without_a_new_version(tmp_path):
    library = Library(tmp_path / "data")
    folder = staged(library.root / "preparations", JOB_A, "a")
    library.import_sources([library.root / "preparations"], only_job=JOB_A, write_report=False)
    before = versions(library)
    age(folder, 2 * HOUR)
    report = maintenance.sweep_staging(library, now=datetime.now(timezone.utc))
    assert report == {"removed": 1, "imported": 0, "kept": 0}
    assert not folder.exists()
    assert versions(library) == before
    assert all(path.is_file() for manifest in before.values() for path in
               (library.objects / entry["sha256"] for entry in manifest.values()))


def test_staging_copy_the_library_lacks_is_imported_before_deletion(tmp_path):
    library = Library(tmp_path / "data")
    folder = staged(library.root / "preparations", JOB_A, "a")
    age(folder, 2 * HOUR)
    report = maintenance.sweep_staging(library, now=datetime.now(timezone.utc))
    assert report == {"removed": 1, "imported": 1, "kept": 0}
    assert not folder.exists()
    [row] = library.history()
    assert row["job"] == JOB_A and row["status"] == "ready"


def test_missing_object_is_restored_from_staging_before_deletion(tmp_path):
    library = Library(tmp_path / "data")
    folder = staged(library.root / "preparations", JOB_A, "a")
    library.import_sources([library.root / "preparations"], only_job=JOB_A, write_report=False)
    [key] = versions(library)
    video = objects_of(library, key)["video.mp4"]
    video.unlink()
    age(folder, 2 * HOUR)
    maintenance.sweep_staging(library, now=datetime.now(timezone.utc))
    assert video.read_bytes() == b"a" * 8
    assert not folder.exists()


def test_damaged_object_is_repaired_from_staging_before_deletion(tmp_path):
    library = Library(tmp_path / "data")
    folder = staged(library.root / "preparations", JOB_A, "a")
    library.import_sources([library.root / "preparations"], only_job=JOB_A, write_report=False)
    [key] = versions(library)
    video = objects_of(library, key)["video.mp4"]
    video.write_bytes(b"x" * 8)  # Same length, different content.
    age(folder, 2 * HOUR)
    maintenance.sweep_staging(library, now=datetime.now(timezone.utc))
    assert video.read_bytes() == b"a" * 8
    assert not folder.exists()
    assert library.verify()["verified"]


def test_running_or_fresh_preparations_are_left_alone(tmp_path):
    library = Library(tmp_path / "data")
    fresh = staged(library.root / "preparations", JOB_A, "a")
    age(fresh, 10 * 60)
    running = staged(library.root / "preparations", JOB_B, "b", timeline=False)
    age(running, 3 * DAY)
    report = maintenance.sweep_staging(library, now=datetime.now(timezone.utc), active=frozenset({JOB_B}))
    assert report == {"removed": 0, "imported": 0, "kept": 0}
    assert fresh.exists() and running.exists()
    assert versions(library) == {}


def test_interrupted_preparation_is_deleted_after_a_day_without_importing(tmp_path):
    library = Library(tmp_path / "data")
    folder = staged(library.root / "preparations", JOB_A, "a", timeline=False)
    age(folder, 2 * HOUR)
    maintenance.sweep_staging(library, now=datetime.now(timezone.utc))
    assert folder.exists()
    age(folder, 2 * DAY)
    assert maintenance.sweep_staging(library, now=datetime.now(timezone.utc))["removed"] == 1
    assert not folder.exists()
    assert versions(library) == {}


def test_audio_repair_runs_are_cleaned_like_preparations(tmp_path):
    library = Library(tmp_path / "data")
    run = library.root / "audio-repairs" / ("d" * 32)
    folder = staged(run, JOB_A, "a")
    library.import_sources([run], only_job=JOB_A, write_report=False)
    age(run, 2 * DAY)
    maintenance.sweep_staging(library, now=datetime.now(timezone.utc))
    assert not run.exists() and not folder.exists()
    assert len(versions(library)) == 1


def test_folder_that_cannot_be_moved_aside_stays_whole(tmp_path, monkeypatch):
    library = Library(tmp_path / "data")
    folder = staged(library.root / "preparations", JOB_A, "a")
    library.import_sources([library.root / "preparations"], only_job=JOB_A, write_report=False)
    age(folder, 2 * HOUR)
    names = sorted(path.relative_to(folder) for path in folder.rglob("*"))

    def locked(self, target):
        raise PermissionError("in use")

    monkeypatch.setattr(Path, "rename", locked)
    report = maintenance.sweep_staging(library, now=datetime.now(timezone.utc))
    assert report == {"removed": 0, "imported": 0, "kept": 1}
    assert sorted(path.relative_to(folder) for path in folder.rglob("*")) == names


def test_leftover_discard_folders_are_removed(tmp_path):
    library = Library(tmp_path / "data")
    leftover = library.root / "preparations" / f".discard-{JOB_A}-12345678"
    (leftover / "frames").mkdir(parents=True)
    (leftover / "video.mp4").write_bytes(b"partial")
    maintenance.sweep_staging(library, now=datetime.now(timezone.utc))
    assert not leftover.exists()


# Library eviction


def test_unused_videos_are_evicted_but_keep_their_titles_and_viewing_history(tmp_path):
    library = Library(tmp_path / "data")
    old = add(library, tmp_path, JOB_A, "a", imported=NOW - timedelta(days=8), played=NOW - timedelta(days=10))
    kept = add(library, tmp_path, JOB_B, "b", imported=NOW - timedelta(days=30), played=NOW - timedelta(days=2))
    old_files, kept_files = objects_of(library, old), objects_of(library, kept)
    report = library.maintain(NOW, retention=timedelta(days=7), capacity=10 ** 9, recent=timedelta(hours=1))
    assert report["evicted"] == 1 and report["evicted_for_capacity"] == 0
    assert [row["job"] for row in library.history()] == [JOB_B]
    assert not old_files["video.mp4"].exists() and not old_files["comment-0.wav"].exists()
    assert all(old_files[name].exists() for name in ("timeline.json", "cover.jpg", "evidence.json"))
    assert library.timeline(*kept)["status"] == "ready"
    assert {row["title"] for row in library.watch_page()["watches"]} == {"Title a", "Title b"}
    # Frames go for every version, kept or not.
    assert not old_files["frames/0001.jpg"].exists() and not kept_files["frames/0001.jpg"].exists()
    verified = library.verify()
    assert verified["verified"] and verified["evicted_versions"] == 1


def test_capacity_evicts_least_recently_used_first(tmp_path):
    library = Library(tmp_path / "data")
    oldest = add(library, tmp_path, JOB_A, "a", imported=NOW - timedelta(days=3), video_bytes=10_000)
    middle = add(library, tmp_path, JOB_B, "b", imported=NOW - timedelta(days=5), played=NOW - timedelta(days=2),
                 video_bytes=10_000)
    newest = add(library, tmp_path, JOB_C, "c", imported=NOW - timedelta(days=1), video_bytes=10_000)
    report = library.maintain(NOW, retention=timedelta(days=7), capacity=15_000, recent=timedelta(hours=1))
    assert report["evicted"] == 0 and report["evicted_for_capacity"] == 2
    assert [row["job"] for row in library.history()] == [JOB_C]
    assert report["media_bytes"] <= 15_000
    assert objects_of(library, newest)["video.mp4"].exists()
    assert not objects_of(library, oldest)["video.mp4"].exists()
    assert not objects_of(library, middle)["video.mp4"].exists()


def test_recent_and_opened_videos_survive_capacity_pressure(tmp_path):
    library = Library(tmp_path / "data")
    add(library, tmp_path, JOB_A, "a", imported=NOW - timedelta(days=3))
    opened = add(library, tmp_path, JOB_B, "b", imported=NOW - timedelta(days=10))
    add(library, tmp_path, JOB_C, "c", imported=NOW - timedelta(days=2), played=NOW - timedelta(minutes=10))
    library.mark_opened(*opened)
    report = library.maintain(NOW, retention=timedelta(days=7), capacity=0, recent=timedelta(hours=1),
                              opened_within=timedelta(hours=6))
    assert report["evicted_for_capacity"] == 1 and report["evicted"] == 0
    assert sorted(row["job"] for row in library.history()) == [JOB_B, JOB_C]
    assert report["library_bytes"] > 0


def test_media_shared_with_a_kept_version_survives_eviction(tmp_path):
    library = Library(tmp_path / "data")
    old = add(library, tmp_path, JOB_A, "a", imported=NOW - timedelta(days=10))
    # A repaired version of the same video: same video file, new audio and timeline.
    repaired = tmp_path / "repaired"
    staged(repaired, JOB_A, "a")
    (repaired / JOB_A / "comment-0.wav").write_bytes(b"repaired audio")
    library.import_sources([repaired], write_report=False)
    [new] = set(versions(library)) - {old}
    library.maintain(NOW, retention=timedelta(days=7), capacity=10 ** 9, recent=timedelta(hours=1))
    assert [row["version"] for row in library.history()] == [new[1]]
    assert objects_of(library, new)["video.mp4"].exists()
    assert not objects_of(library, old)["comment-0.wav"].exists()


def test_orphans_go_only_once_old_and_audio_assets_stay(tmp_path):
    library = Library(tmp_path / "data")
    add(library, tmp_path, JOB_A, "a", imported=NOW)
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "laugh.mp3").write_bytes(b"laugh asset")
    [asset] = library.import_audio_assets(assets)
    fresh, stale, temporary = (library.objects / name for name in ("f" * 64, "e" * 64, "import-x1"))
    for path in (fresh, stale, temporary):
        path.write_bytes(b"orphan")
    age(stale, 2 * DAY)
    age(temporary, 2 * DAY)
    report = library.maintain(NOW, retention=timedelta(days=7), capacity=10 ** 9, recent=timedelta(hours=1))
    assert fresh.exists() and not stale.exists() and not temporary.exists()
    assert (library.objects / asset["sha256"]).exists()
    assert report["evicted"] == 0


def test_legacy_versions_without_import_time_use_their_timeline_age(tmp_path):
    root = tmp_path / "data"
    root.mkdir()
    old_schema = sqlite3.connect(root / "library.sqlite3")
    old_schema.execute("CREATE TABLE versions (job TEXT NOT NULL, version TEXT NOT NULL, source TEXT NOT NULL, "
                       "manifest TEXT NOT NULL, PRIMARY KEY(job, version))")
    old_schema.commit()
    old_schema.close()
    library = Library(root)
    with library.connect() as db:
        assert "imported_at" in {row["name"] for row in db.execute("PRAGMA table_info(versions)")}
    legacy = add(library, tmp_path, JOB_A, "a", imported=NOW)
    recent = add(library, tmp_path, JOB_B, "b", imported=NOW)
    with library.connect() as db:
        db.execute("UPDATE versions SET imported_at=NULL")
    age(objects_of(library, legacy)["timeline.json"], 10 * DAY)
    library.maintain(datetime.now(timezone.utc), retention=timedelta(days=7), capacity=10 ** 9,
                     recent=timedelta(hours=1))
    assert [row["job"] for row in library.history()] == [recent[0]]


def test_maintenance_waits_for_an_import_in_another_process(tmp_path):
    from filelock import FileLock
    library = Library(tmp_path / "data")
    key = add(library, tmp_path, JOB_A, "a", imported=NOW - timedelta(days=8))
    # What scripts/migrate_watch_together.py holds while it imports.
    with FileLock(library.root / "library.lock", thread_local=False):
        report = library.maintain(NOW, retention=timedelta(days=7), capacity=10 ** 9,
                                  recent=timedelta(hours=1), wait=0.2)
    assert report == {"skipped": "busy"}
    assert objects_of(library, key)["video.mp4"].exists()
    assert [row["job"] for row in library.history()] == [JOB_A]
    report = library.maintain(NOW, retention=timedelta(days=7), capacity=10 ** 9, recent=timedelta(hours=1))
    assert report["evicted"] == 1 and not objects_of(library, key)["video.mp4"].exists()


def test_video_opened_while_staging_is_swept_is_protected(tmp_path, monkeypatch):
    library = Library(tmp_path / "data")
    key = add(library, tmp_path, JOB_A, "a", imported=NOW - timedelta(days=8))

    def sweep(*_args, **_kwargs):
        # The first sweep can take a while; the scene loads this video meanwhile.
        library.mark_opened(*key)
        return {}

    monkeypatch.setattr(maintenance, "sweep_staging", sweep)
    report = maintenance.run_once(library)
    assert report["library"]["evicted"] == 0
    assert [row["job"] for row in library.history()] == [JOB_A]


def test_importing_an_evicted_version_again_brings_it_back(tmp_path):
    library = Library(tmp_path / "data")
    key = add(library, tmp_path, JOB_A, "a", imported=NOW - timedelta(days=8))
    library.maintain(NOW, retention=timedelta(days=7), capacity=10 ** 9, recent=timedelta(hours=1))
    assert library.history() == []
    library.import_sources([tmp_path / "source-a"], write_report=False)
    library.maintain(datetime.now(timezone.utc), retention=timedelta(days=7), capacity=10 ** 9,
                     recent=timedelta(hours=1))
    assert [row["status"] for row in library.history()] == ["ready"]
    assert objects_of(library, key)["video.mp4"].exists()
    assert library.verify()["evicted_versions"] == 0


def test_staging_copy_of_an_evicted_video_does_not_bring_its_media_back(tmp_path):
    library = Library(tmp_path / "data")
    folder = staged(library.root / "preparations", JOB_A, "a")
    library.import_sources([library.root / "preparations"], only_job=JOB_A, write_report=False)
    [key] = versions(library)
    with library.connect() as db:
        db.execute("UPDATE versions SET imported_at=?", ((NOW - timedelta(days=8)).isoformat(),))
    library.maintain(NOW, retention=timedelta(days=7), capacity=10 ** 9, recent=timedelta(hours=1))
    age(folder, 2 * HOUR)
    maintenance.sweep_staging(library, now=datetime.now(timezone.utc))
    assert not folder.exists()
    assert not objects_of(library, key)["video.mp4"].exists()
    assert library.history() == []


# Scheduling


def test_opened_videos_stay_protected_across_a_restart_for_six_hours(tmp_path):
    library = Library(tmp_path / "data")
    key = add(library, tmp_path, JOB_A, "a", imported=NOW - timedelta(days=8))
    library.mark_opened(*key)
    library.mark_opened(JOB_B, "unknown")  # Not in the library: nothing recorded.
    restarted = Library(library.root)
    rule = dict(retention=timedelta(days=7), capacity=10 ** 9, recent=timedelta(hours=1),
                opened_within=maintenance.OPENED_PROTECTION)
    assert restarted.maintain(datetime.now(timezone.utc) + timedelta(hours=5), **rule)["evicted"] == 0
    assert restarted.maintain(datetime.now(timezone.utc) + timedelta(hours=7), **rule)["evicted"] == 1
    with restarted.connect() as db:
        assert list(db.execute("SELECT * FROM opened")) == []


def test_marking_opened_waits_for_a_maintenance_decision_in_progress(tmp_path):
    library = Library(tmp_path / "data")
    key = add(library, tmp_path, JOB_A, "a", imported=NOW)
    done = threading.Event()
    with library_module._open_lock:
        worker = threading.Thread(target=lambda: (library.mark_opened(*key), done.set()))
        worker.start()
        assert not done.wait(0.3)
    assert done.wait(5)
    worker.join()


def test_run_once_sweeps_staging_then_maintains_the_library(tmp_path):
    library = Library(tmp_path / "data")
    folder = staged(library.root / "preparations", JOB_A, "a")
    age(folder, 2 * HOUR)
    report = maintenance.run_once(library)
    assert report["staging"]["removed"] == 1
    assert report["library"]["evicted"] == 0 and report["library"]["objects_removed"] == 1  # the frame
    assert [row["job"] for row in library.history()] == [JOB_A]


@pytest.mark.asyncio
async def test_schedule_runs_on_its_own_thread_and_stop_ends_it(monkeypatch):
    calls = []
    monkeypatch.setattr(maintenance, "INITIAL_DELAY_SECONDS", 0)
    monkeypatch.setattr(maintenance, "run_once",
                        lambda **kwargs: calls.append((threading.current_thread().name, kwargs)) or {})
    maintenance.schedule()
    first = maintenance._task
    maintenance.schedule()
    assert maintenance._task is first
    try:
        for _ in range(200):
            if calls:
                break
            await asyncio.sleep(0.01)
        [(thread, kwargs)] = calls
        assert thread.startswith("watch-together-maintenance")
        assert set(kwargs) == {"active", "stop"}
    finally:
        await maintenance.stop()
    assert maintenance._task is None and first.done()
    assert maintenance._stop.is_set()


@pytest.mark.asyncio
async def test_loading_a_video_records_the_open_before_reading_it(monkeypatch):
    from types import SimpleNamespace
    from main_routers import watch_together_router as router
    calls = []
    fake = SimpleNamespace(mark_opened=lambda job, version: calls.append(("mark", job, version)),
                           timeline=lambda job, version: calls.append(("read", job, version)) or {"status": "ready"})
    monkeypatch.setattr(router, "application_library", lambda: fake)
    assert await router.timeline(JOB_A, "v1") == {"status": "ready"}
    assert calls == [("mark", JOB_A, "v1"), ("read", JOB_A, "v1")]


def test_run_once_applies_the_six_hour_opened_window(tmp_path):
    library = Library(tmp_path / "data")
    key = add(library, tmp_path, JOB_A, "a", imported=NOW - timedelta(days=8))
    library.mark_opened(*key)
    later = datetime.now(timezone.utc) + timedelta(hours=5)
    assert maintenance.run_once(library, now=later)["library"]["evicted"] == 0
    assert [row["job"] for row in library.history()] == [JOB_A]


def test_a_run_gives_up_while_another_process_holds_the_library(tmp_path, monkeypatch):
    from filelock import FileLock
    library = Library(tmp_path / "data")
    first = staged(library.root / "preparations", JOB_A, "a")
    second = staged(library.root / "preparations", JOB_B, "b")
    age(first, 2 * HOUR)
    age(second, 2 * HOUR)
    checks = []
    real = library.holds_staged_copy
    monkeypatch.setattr(library, "holds_staged_copy", lambda *args, **kwargs: checks.append(args) or real(*args, **kwargs))
    monkeypatch.setattr(maintenance, "MAINTENANCE_WAIT_SECONDS", 0.2)
    reports = []
    with FileLock(library.root / "library.lock", thread_local=False):
        # In a thread: a run that waits for good fails here instead of hanging the suite.
        worker = threading.Thread(target=lambda: reports.append(maintenance.run_once(library)))
        worker.start()
        worker.join(10)
        assert not worker.is_alive()
    [report] = reports
    assert report["staging"]["skipped"] == "busy" and report["library"] == {"skipped": "busy"}
    # One wait, then the run stops instead of waiting again for every folder.
    assert len(checks) == 1
    assert first.exists() and second.exists() and versions(library) == {}


def test_stop_ends_a_wait_for_the_library(tmp_path):
    from filelock import FileLock
    library = Library(tmp_path / "data")
    stop, result = threading.Event(), []
    with FileLock(library.root / "library.lock", thread_local=False):
        worker = threading.Thread(target=lambda: result.append(library.maintain(
            NOW, retention=timedelta(days=7), capacity=10 ** 9, recent=timedelta(hours=1), wait=60, stop=stop)))
        worker.start()
        time.sleep(0.3)
        stop.set()
        worker.join(5)
        assert not worker.is_alive()
    assert result == [{"skipped": "stopped"}]


def test_unfreeable_files_do_not_count_toward_the_cap(tmp_path):
    library = Library(tmp_path / "data")
    add(library, tmp_path, JOB_A, "a", imported=NOW - timedelta(days=2), video_bytes=10_000)
    assets = tmp_path / "big-assets"
    assets.mkdir()
    (assets / "laugh.mp3").write_bytes(b"x" * 20_000)  # Audio assets are never evicted.
    library.import_audio_assets(assets)
    report = library.maintain(NOW, retention=timedelta(days=7), capacity=15_000, recent=timedelta(hours=1))
    assert report["evicted_for_capacity"] == 0
    assert report["media_bytes"] <= 15_000 < report["library_bytes"]
    assert [row["job"] for row in library.history()] == [JOB_A]


@pytest.mark.asyncio
async def test_a_failed_open_record_still_loads_the_video(monkeypatch, capsys):
    from types import SimpleNamespace
    from main_routers import watch_together_router as router

    def locked(job, version):
        raise sqlite3.OperationalError("database is locked")

    fake = SimpleNamespace(mark_opened=locked, timeline=lambda job, version: {"status": "ready"})
    monkeypatch.setattr(router, "application_library", lambda: fake)
    assert await router.timeline(JOB_A, "v1") == {"status": "ready"}
    assert "Watch open record failed: OperationalError" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_media_of_an_evicted_video_is_not_found(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from fastapi import HTTPException
    from main_routers import watch_together_router as router
    library = Library(tmp_path / "data")
    key = add(library, tmp_path, JOB_A, "a", imported=NOW - timedelta(days=8))
    library.maintain(NOW, retention=timedelta(days=7), capacity=10 ** 9, recent=timedelta(hours=1))
    monkeypatch.setattr(router, "application_library", lambda: SimpleNamespace(resource=library.resource))
    with pytest.raises(HTTPException) as missing:
        await router.media(*key, "video.mp4")
    assert missing.value.status_code == 404
    response = await router.media(*key, "cover.jpg")  # Kept after eviction.
    assert response.media_type == "image/jpeg"


def test_a_sweep_ended_by_shutdown_is_reported_as_stopped(tmp_path):
    from filelock import FileLock
    library = Library(tmp_path / "data")
    folder = staged(library.root / "preparations", JOB_A, "a")
    age(folder, 2 * HOUR)
    stop = threading.Event()
    with FileLock(library.root / "library.lock", thread_local=False):
        threading.Timer(0.3, stop.set).start()  # A shutdown while the sweep waits for the library.
        report = maintenance.sweep_staging(library, now=datetime.now(timezone.utc), stop=stop, wait=30)
    assert report["skipped"] == "stopped" and folder.exists()


def test_a_brief_in_process_hold_does_not_drop_a_run(tmp_path):
    library = Library(tmp_path / "data")
    held, release = threading.Event(), threading.Event()

    def hold():
        with library_module._store_lock:
            held.set()
            release.wait(5)

    holder = threading.Thread(target=hold)
    holder.start()
    assert held.wait(5)
    threading.Timer(0.3, release.set).start()
    # The deadline is already spent once the file lock is held; the in-process lock still gets a moment.
    report = library.maintain(NOW, retention=timedelta(days=7), capacity=10 ** 9, recent=timedelta(hours=1), wait=0)
    holder.join(5)
    assert "skipped" not in report


def test_nested_library_lock_fails_instead_of_hanging(tmp_path):
    library = Library(tmp_path / "data")
    with library_module._exclusive(library.root):
        with pytest.raises(RuntimeError):
            with library_module._exclusive(library.root, timeout=0):
                pass
    # Released properly: the next holder gets it.
    with library_module._exclusive(library.root, timeout=1):
        pass


def test_stop_ends_a_wait_for_the_in_process_lock(tmp_path):
    library = Library(tmp_path / "data")
    stop, release, result = threading.Event(), threading.Event(), []
    held = threading.Event()

    def hold():
        # As an import in this process does while it hashes and copies a large video.
        with library_module._store_lock:
            held.set()
            release.wait(30)

    holder = threading.Thread(target=hold)
    holder.start()
    assert held.wait(5)
    try:
        worker = threading.Thread(target=lambda: result.append(library.maintain(
            NOW, retention=timedelta(days=7), capacity=10 ** 9, recent=timedelta(hours=1), wait=60, stop=stop)))
        worker.start()
        time.sleep(0.3)
        stop.set()
        worker.join(5)
        assert not worker.is_alive()
    finally:
        release.set()
        holder.join(5)
    assert result == [{"skipped": "stopped"}]


def test_a_run_stopped_before_the_locks_does_no_work(tmp_path):
    library = Library(tmp_path / "data")
    key = add(library, tmp_path, JOB_A, "a", imported=NOW - timedelta(days=8))
    stop = threading.Event()
    stop.set()
    report = library.maintain(NOW, retention=timedelta(days=7), capacity=10 ** 9, recent=timedelta(hours=1), stop=stop)
    assert report == {"skipped": "stopped"}
    assert objects_of(library, key)["video.mp4"].exists()


def test_marking_opened_does_not_wait_for_an_import(tmp_path):
    library = Library(tmp_path / "data")
    key = add(library, tmp_path, JOB_A, "a", imported=NOW)
    done = threading.Event()
    with library_module._store_lock:  # Held by an import in this process.
        worker = threading.Thread(target=lambda: (library.mark_opened(*key), done.set()))
        worker.start()
        assert done.wait(5)
    worker.join()
    with library.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM opened").fetchone()[0] == 1


def test_the_eviction_decision_holds_the_opened_record_lock(tmp_path):
    library = Library(tmp_path / "data")
    add(library, tmp_path, JOB_A, "a", imported=NOW - timedelta(days=8))
    result = []
    with library_module._open_lock:
        worker = threading.Thread(target=lambda: result.append(library.maintain(
            NOW, retention=timedelta(days=7), capacity=10 ** 9, recent=timedelta(hours=1))))
        worker.start()
        worker.join(0.5)
        assert worker.is_alive() and result == []  # Waits to read the opened records.
    worker.join(5)
    assert result and result[0]["evicted"] == 1


_HOLD_LIBRARY_LOCK = """
import sys
from filelock import FileLock
with FileLock(sys.argv[1], thread_local=False):
    print("locked", flush=True)
    sys.stdin.read()  # Held until the test closes stdin.
"""


def test_a_run_gives_up_while_a_separate_process_holds_the_library(tmp_path, monkeypatch):
    import subprocess
    import sys
    library = Library(tmp_path / "data")
    folder = staged(library.root / "preparations", JOB_A, "a")
    age(folder, 2 * HOUR)
    key = add(library, tmp_path, JOB_B, "b", imported=NOW - timedelta(days=8))
    monkeypatch.setattr(maintenance, "MAINTENANCE_WAIT_SECONDS", 0.5)
    holder = subprocess.Popen([sys.executable, "-I", "-c", _HOLD_LIBRARY_LOCK, str(library.root / "library.lock")],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        import queue
        ready = queue.Queue()
        threading.Thread(target=lambda: ready.put(holder.stdout.readline()), daemon=True).start()
        # Bounded: a child that never gets the lock fails here instead of hanging the suite.
        assert ready.get(timeout=15).strip() == "locked"
        reports = []
        worker = threading.Thread(target=lambda: reports.append(maintenance.run_once(library)))
        worker.start()
        worker.join(15)
        assert not worker.is_alive()
    finally:
        holder.stdin.close()
        try:
            holder.wait(10)
        except subprocess.TimeoutExpired:
            holder.kill()
            holder.wait(10)
    [report] = reports
    assert report["staging"]["skipped"] == "busy" and report["library"] == {"skipped": "busy"}
    assert folder.exists() and objects_of(library, key)["video.mp4"].exists()


def test_a_shared_object_is_repaired_from_an_evicted_versions_staging_copy(tmp_path):
    library = Library(tmp_path / "data")
    folder = staged(library.root / "preparations", JOB_A, "a")
    library.import_sources([library.root / "preparations"], only_job=JOB_A, write_report=False)
    [old] = versions(library)
    # Another live video with the same video file but its own timeline.
    other = tmp_path / "other"
    staged(other, JOB_B, "a")
    (other / JOB_B / "evidence.json").write_text("{}")
    library.import_sources([other], write_report=False)
    with library.connect() as db:
        db.execute("UPDATE versions SET imported_at=? WHERE job=?", ((NOW - timedelta(days=8)).isoformat(), JOB_A))
    library.maintain(NOW, retention=timedelta(days=7), capacity=10 ** 9, recent=timedelta(hours=1))
    video = objects_of(library, old)["video.mp4"]
    assert video.exists()  # Still needed by the other video.
    video.write_bytes(b"x" * 8)
    age(folder, 2 * HOUR)
    maintenance.sweep_staging(library, now=datetime.now(timezone.utc))
    assert video.read_bytes() == b"a" * 8 and not folder.exists()


def test_a_stop_while_deciding_records_no_eviction(tmp_path, monkeypatch):
    library = Library(tmp_path / "data")
    add(library, tmp_path, JOB_A, "a", imported=NOW - timedelta(days=8))
    stop = threading.Event()

    class StopsOnEntry:
        # The opened-record lock, released by a scene load just as a shutdown arrives.
        def __enter__(self):
            stop.set()

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(library_module, "_open_lock", StopsOnEntry())
    report = library.maintain(NOW, retention=timedelta(days=7), capacity=10 ** 9, recent=timedelta(hours=1), stop=stop)
    assert report == {"skipped": "stopped"}
    assert [row["job"] for row in library.history()] == [JOB_A]


def test_a_cover_in_a_subfolder_survives_eviction(tmp_path):
    library = Library(tmp_path / "data")
    source = tmp_path / "nested"
    folder = staged(source, JOB_A, "a")
    (folder / "covers").mkdir()
    (folder / "cover.jpg").rename(folder / "covers" / "cover.jpg")
    timeline = json.loads((folder / "timeline.json").read_text())
    (folder / "timeline.json").write_text(json.dumps({**timeline, "cover": f"/media/{JOB_A}/covers/cover.jpg"}))
    library.import_sources([source], write_report=False)
    [key] = versions(library)
    with library.connect() as db:
        db.execute("UPDATE versions SET imported_at=?", ((NOW - timedelta(days=8)).isoformat(),))
    library.maintain(NOW, retention=timedelta(days=7), capacity=10 ** 9, recent=timedelta(hours=1))
    assert not objects_of(library, key)["video.mp4"].exists()
    assert library.timeline(*key)["cover"] is not None


def test_a_missing_shared_object_is_restored_from_an_evicted_versions_staging_copy(tmp_path):
    library = Library(tmp_path / "data")
    folder = staged(library.root / "preparations", JOB_A, "a")
    library.import_sources([library.root / "preparations"], only_job=JOB_A, write_report=False)
    [old] = versions(library)
    other = tmp_path / "other"
    staged(other, JOB_B, "a")  # Same video file as the evicted one.
    (other / JOB_B / "evidence.json").write_text("{}")
    (other / JOB_B / "comment-0.wav").write_bytes(b"audio-b")  # Its own reaction audio.
    library.import_sources([other], write_report=False)
    with library.connect() as db:
        db.execute("UPDATE versions SET imported_at=? WHERE job=?", ((NOW - timedelta(days=8)).isoformat(), JOB_A))
    library.maintain(NOW, retention=timedelta(days=7), capacity=10 ** 9, recent=timedelta(hours=1))
    video = objects_of(library, old)["video.mp4"]
    audio = objects_of(library, old)["comment-0.wav"]
    video.unlink()  # Lost, while the other video still needs it.
    assert not audio.exists()  # Only the evicted version named this one.
    age(folder, 2 * HOUR)
    maintenance.sweep_staging(library, now=datetime.now(timezone.utc))
    assert video.read_bytes() == b"a" * 8 and not audio.exists() and not folder.exists()


def test_a_missing_object_kept_for_another_evicted_version_is_restored(tmp_path):
    library = Library(tmp_path / "data")
    folder = staged(library.root / "preparations", JOB_A, "a")
    (folder / "source.bin").write_bytes(b"cover-b")  # Same bytes as the other video's cover.
    library.import_sources([library.root / "preparations"], only_job=JOB_A, write_report=False)
    [first] = versions(library)
    second = add(library, tmp_path, JOB_B, "b", imported=NOW - timedelta(days=8))
    with library.connect() as db:
        db.execute("UPDATE versions SET imported_at=? WHERE job=?", ((NOW - timedelta(days=8)).isoformat(), JOB_A))
    library.maintain(NOW, retention=timedelta(days=7), capacity=10 ** 9, recent=timedelta(hours=1))
    shared = objects_of(library, first)["source.bin"]
    assert shared == objects_of(library, second)["cover.jpg"] and shared.exists()  # Kept as the cover.
    shared.unlink()
    age(folder, 2 * HOUR)
    maintenance.sweep_staging(library, now=datetime.now(timezone.utc))
    assert shared.read_bytes() == b"cover-b" and not folder.exists()
    assert not objects_of(library, first)["video.mp4"].exists()  # Its own media stays evicted.
