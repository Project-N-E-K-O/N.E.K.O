"""Lossless, resumable legacy import and separate actual viewing records.

Original files are immutable content-addressed objects. Each source snapshot is
retained as a version of its original job, including incomplete preparations.
No timestamps are inferred as watching activity. ``Library.maintain`` evicts
versions left unused and drops analysis frames; viewing records are never removed.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, unquote
from collections import Counter, OrderedDict
from functools import lru_cache
from threading import Lock, local

from filelock import FileLock, Timeout

JOB_ID = re.compile(r"[a-f0-9]{32}")
# Playback preload budget for distinct reaction audio files; the preparation
# engine enforces the same limits before it marks a job ready.
MAX_REACTION_AUDIO_FILES = 256
MAX_REACTION_AUDIO_BYTES = 64 * 1024 * 1024
_PLAYABLE_ROLES = {'.mp4': 'video', '.webm': 'video',
                   '.wav': 'audio', '.mp3': 'audio', '.ogg': 'audio', '.m4a': 'audio'}
# Objects probed per batch worker; a failed batch falls back to one worker per object.
_PROBE_BATCH = 128
_PROBE_CACHE_SIZE = 4096
# Objects prewarmed before their rows are validated. A history page can name more objects
# than the cache holds (every ready job may carry MAX_REACTION_AUDIO_FILES reaction files),
# so pages are prewarmed and validated a chunk at a time, well inside the cache.
_PREWARM_CHUNK = 1024
# Images and JSON outside frames/ (timeline, evidence, planning, cover) are what
# an evicted version keeps, so viewing history keeps its title.
_KEPT_AFTER_EVICTION = {'.json', '.jpg', '.jpeg', '.png', '.webp', '.gif', '.avif'}
# Objects no manifest names may belong to an import in another process that
# has not committed its version yet; they are deleted only once this old.
_ORPHAN_GRACE = timedelta(days=1)
_PLAYED = frozenset({"play", "progress", "ended", "audio-started"})


class WatchEvent(dict):
    """The server stamps one observation before dispatching its blocking write."""

    def __init__(self, kind: str, cue: str):
        from utils.shared_experience_client import ExperienceWriteOrder

        super().__init__(type=kind, cue=cue)
        self.order = ExperienceWriteOrder()
        self.received_at = datetime.now(timezone.utc).isoformat()


def is_disposable(name: str) -> bool:
    """Analysis frames: read once during preparation, never kept by the library."""
    return name.startswith("frames/")


def _kept_after_eviction(name: str) -> bool:
    # At any depth (a timeline may name covers/cover.jpg), analysis frames excepted.
    return not is_disposable(name) and Path(name).suffix.lower() in _KEPT_AFTER_EVICTION


def _utc(value):
    """A stored ISO timestamp as an aware UTC datetime; None if unreadable."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


_library_lock = Lock()
# See _exclusive.
_store_lock = Lock()
# Library.mark_opened against the eviction decision in maintenance (see _maintain):
# a scene load waits for that short step, never for imports or deletions.
_open_lock = Lock()
# Whether this thread holds the library: a nested _exclusive would wait on itself.
_holder = local()
# Once the file lock is held, the in-process lock gets at least this long, so a
# deadline that ran out meanwhile does not drop a run over a millisecond hold.
_STORE_LOCK_MIN_WAIT = 1.0
# How long maintenance waits for an import before skipping its run.
MAINTENANCE_WAIT_SECONDS = 60.0


@contextmanager
def _exclusive(root: Path, timeout: float = -1, stop=None):
    """Hold while storing objects and committing the version naming them, or while
    maintenance decides which objects nothing needs and deletes them.

    Covers other processes too (scripts/migrate_watch_together.py importing
    while the server runs). ``timeout`` < 0 waits for good. Raises
    ``filelock.Timeout`` when not acquired in time or within a second of ``stop``
    being set, and RuntimeError when this thread already holds the library.
    """
    if getattr(_holder, "held", False):
        raise RuntimeError("the watch-together library lock is not reentrant")
    lock = FileLock(root / "library.lock", thread_local=False)
    deadline = None if timeout < 0 else time.monotonic() + timeout
    while True:
        # Short attempts, so a stop request ends the wait within a second.
        step = 1.0 if deadline is None else max(0.0, min(1.0, deadline - time.monotonic()))
        try:
            lock.acquire(timeout=step)
            break
        except Timeout:
            if (stop is not None and stop.is_set()) or (deadline is not None and time.monotonic() >= deadline):
                raise
    try:
        store_deadline = None if deadline is None else max(deadline, time.monotonic() + _STORE_LOCK_MIN_WAIT)
        while True:
            # Same short attempts: mark_opened may hold this lock while SQLite waits.
            step = 1.0 if store_deadline is None else max(0.0, min(1.0, store_deadline - time.monotonic()))
            if _store_lock.acquire(timeout=step):
                break
            if (stop is not None and stop.is_set()) or (
                    store_deadline is not None and time.monotonic() >= store_deadline):
                raise Timeout(str(root / "library.lock"))
        try:
            if stop is not None and stop.is_set():
                # Stopped while waiting: hand the locks back without starting the work.
                raise Timeout(str(root / "library.lock"))
            _holder.held = True
            yield
        finally:
            _holder.held = False
            _store_lock.release()
    finally:
        lock.release()


# Probe results keyed by (path, size, mtime_ns, role): objects are immutable, stat
# changes invalidate damaged files, and failures to run a probe are never stored.
_probe_cache: OrderedDict = OrderedDict()
_probe_cache_lock = Lock()
# One batch prewarm at a time, so concurrent cold history requests share the work.
_prewarm_lock = Lock()
# Objects whose probe raised inside a batch. Prewarming skips them later (non-ready rows
# keep such files and would otherwise cost a worker on every listing); validation still
# probes them one by one, so a transient failure is retried there.
_prewarm_raised: OrderedDict = OrderedDict()


def _cached_probe(key):
    with _probe_cache_lock:
        if key not in _probe_cache:
            return None
        _probe_cache.move_to_end(key)
        return _probe_cache[key]


def _remember_probe(key, result):
    with _probe_cache_lock:
        _probe_cache[key] = result
        _probe_cache.move_to_end(key)
        while len(_probe_cache) > _PROBE_CACHE_SIZE:
            _probe_cache.popitem(last=False)


def _probe_media(path, size, modified, role):
    key = (path, size, modified, role)
    known = _cached_probe(key)
    if known is not None:
        return known
    from . import media
    try:
        result = media.run("probe", path, role, timeout=10)
    except (OSError, ValueError, RuntimeError, TimeoutError):
        # Transient worker failures must be retried even if the file is unchanged.
        return False
    _remember_probe(key, result)
    return result


def _prewarm_probes(keys):
    """Probe uncached objects in a few batch workers instead of one worker each.

    Results land in the same cache ``_probe_media`` reads. Objects whose probe
    raised, and every object of a batch whose worker failed, stay uncached and
    are probed individually afterwards, so one bad file cannot hide the others.
    """
    from . import media
    with _prewarm_lock:
        pending = list(dict.fromkeys(key for key in keys if _cached_probe(key) is None and key not in _prewarm_raised))
        for start in range(0, len(pending), _PROBE_BATCH):
            batch = pending[start:start + _PROBE_BATCH]
            try:
                results = media.run("probe_many", [(key[0], key[3]) for key in batch],
                                    timeout=10 + len(batch))
            except (OSError, ValueError, RuntimeError, TimeoutError):
                continue
            for key, result in zip(batch, results):
                if isinstance(result, bool):
                    _remember_probe(key, result)
                else:
                    _prewarm_raised[key] = True
                    while len(_prewarm_raised) > _PROBE_CACHE_SIZE:
                        _prewarm_raised.popitem(last=False)


@lru_cache(maxsize=8)
def _library_for_root(root):
    return Library(root)


def application_library() -> "Library":
    from utils.config_manager import get_config_manager
    root = (Path(get_config_manager().app_docs_dir) / "watch_together").resolve()
    with _library_lock:
        return _library_for_root(root)


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


class Library:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.objects = self.root / "objects"
        self.objects.mkdir(parents=True, exist_ok=True)
        # Versions are immutable, so a title read once stays valid; bounded like the probe cache.
        self._titles: OrderedDict = OrderedDict()
        self._titles_lock = Lock()
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS versions (
                    job TEXT NOT NULL, version TEXT NOT NULL, source TEXT NOT NULL,
                    manifest TEXT NOT NULL, PRIMARY KEY(job, version));
                CREATE TABLE IF NOT EXISTS watches (
                    id TEXT PRIMARY KEY, job TEXT NOT NULL, version TEXT NOT NULL,
                    character TEXT NOT NULL, progress REAL, last_watched TEXT,
                    completed INTEGER, events TEXT NOT NULL DEFAULT '[]');
                CREATE TABLE IF NOT EXISTS audio_assets (
                    name TEXT NOT NULL, sha256 TEXT NOT NULL, bytes INTEGER NOT NULL,
                    PRIMARY KEY(name, sha256));
                CREATE INDEX IF NOT EXISTS watches_recent ON watches(last_watched DESC, id DESC);
                CREATE TABLE IF NOT EXISTS evictions (
                    job TEXT NOT NULL, version TEXT NOT NULL, evicted_at TEXT NOT NULL,
                    reason TEXT NOT NULL, PRIMARY KEY(job, version));
                CREATE TABLE IF NOT EXISTS opened (
                    job TEXT NOT NULL, version TEXT NOT NULL, opened_at TEXT NOT NULL,
                    PRIMARY KEY(job, version));
            """)
            if "imported_at" not in {row["name"] for row in db.execute("PRAGMA table_info(versions)")}:
                try:
                    db.execute("ALTER TABLE versions ADD COLUMN imported_at TEXT")
                except sqlite3.OperationalError as error:
                    # Another process opening the same library may have added it first.
                    if "duplicate column" not in str(error).lower():
                        raise

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.root / "library.sqlite3", timeout=30)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def store(self, source: Path) -> dict:
        """Commit only a verified copy. Interrupted temporary copies are reusable garbage."""
        if source.is_symlink():
            raise ValueError("Symlink sources are not supported")
        before = digest(source)
        target = self.objects / before
        if not target.exists() or digest(target) != before:
            fd, temporary = tempfile.mkstemp(prefix="import-", dir=self.objects)
            try:
                with os.fdopen(fd, "wb") as output, source.open("rb") as incoming:
                    for block in iter(lambda: incoming.read(1024 * 1024), b""):
                        output.write(block)
                    output.flush()
                    os.fsync(output.fileno())
                if digest(Path(temporary)) != before or digest(source) != before:
                    raise ValueError(f"Source changed during import: {source.name}")
                os.replace(temporary, target)
            finally:
                Path(temporary).unlink(missing_ok=True)
        return {"sha256": before, "bytes": target.stat().st_size}

    def import_sources(self, sources: list[Path], *, only_job=None, write_report=True,
                       wait: float = -1, stop=None) -> dict:
        # Maintenance must not delete an object between its store and the commit naming it.
        # ``wait``/``stop`` bound the wait for the library (see _exclusive); imports wait for good.
        with _exclusive(self.root, timeout=wait, stop=stop):
            return self._import_sources(sources, only_job=only_job, write_report=write_report)

    def _import_sources(self, sources: list[Path], *, only_job, write_report) -> dict:
        report = {"sources": [], "jobs": 0, "versions": 0, "files": 0,
                  "bytes": 0, "differences": [], "verified": True}
        observed = {}
        jobs, versions = set(), set()
        for source in sources:
            source = source.resolve(strict=True)
            expected_path = source / "backup-manifest.json"
            expected = {}
            if expected_path.is_file():
                expected = {item["path"].replace("\\", "/"): item
                            for item in json.loads(expected_path.read_text(encoding="utf-8-sig"))}
                for name in expected:
                    parts = name.split('/')
                    if len(parts) < 2 or not JOB_ID.fullmatch(parts[0]) or any(p in {'', '.', '..'} for p in parts):
                        raise ValueError("Invalid archive manifest path")
                if only_job is not None:
                    expected = {name: item for name, item in expected.items() if name.split('/')[0] == only_job}
                for name in expected:
                    if not (source / name).is_file():
                        raise ValueError("Archive is missing files recorded by backup-manifest.json")
            encountered = set()
            count = 0
            for folder in sorted(source.iterdir()):
                if only_job is not None and folder.name != only_job:
                    continue
                if not folder.is_dir() or not JOB_ID.fullmatch(folder.name):
                    continue
                if folder.is_symlink():
                    raise ValueError("Symlink job directories are not supported")
                manifest = {}
                for file in sorted(folder.rglob("*")):
                    if file.is_symlink():
                        raise ValueError("Symlink resources are not supported")
                    if not file.is_file():
                        continue
                    relative = file.relative_to(folder).as_posix()
                    entry = self.store(file)
                    key = f"{folder.name}/{relative}"
                    encountered.add(key)
                    if key in expected:
                        check = expected[key]
                        if (entry["sha256"] != check["sha256"].lower()
                                or entry["bytes"] != check["bytes"]):
                            raise ValueError(f"Archive checksum mismatch: {key}")
                    prior = observed.get(key)
                    if prior and prior != entry["sha256"]:
                        report["differences"].append({"path": key, "before": prior,
                                                      "after": entry["sha256"]})
                    observed[key] = entry["sha256"]
                    manifest[relative] = entry
                    count += 1
                    report["files"] += 1
                    report["bytes"] += entry["bytes"]
                encoded = json.dumps(manifest, sort_keys=True, separators=(",", ":"))
                current_files = {file.relative_to(folder).as_posix() for file in folder.rglob('*') if file.is_file()}
                if current_files != set(manifest) or any(digest(folder / name) != item['sha256'] for name, item in manifest.items()):
                    raise ValueError(f"Source changed during import: {folder.name}; retry safely")
                version = hashlib.sha256(encoded.encode()).hexdigest()
                with self.connect() as db:
                    now = datetime.now(timezone.utc).isoformat()
                    db.execute("INSERT OR IGNORE INTO versions(job, version, source, manifest, imported_at) "
                               "VALUES (?, ?, ?, ?, ?)",
                               (folder.name, version, str(source), encoded, now))
                    # Importing a version again (a re-run migration) restored its objects
                    # above; it is back in the library and counts as just used.
                    db.execute("UPDATE versions SET imported_at=? WHERE job=? AND version=?",
                               (now, folder.name, version))
                    db.execute("DELETE FROM evictions WHERE job=? AND version=?", (folder.name, version))
                jobs.add(folder.name)
                versions.add((folder.name, version))
            if set(expected) - encountered:
                raise ValueError("Archive is missing files recorded by backup-manifest.json")
            report["sources"].append({"path": str(source), "files": count,
                                      "archive_checks": len(expected)})
        report.update(jobs=len(jobs), versions=len(versions), unique_files=len(observed))
        report_path = self.root / f"migration-{uuid.uuid4().hex}.json"
        if write_report:
            report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        return {**report, "report": str(report_path) if write_report else None}

    def import_audio_assets(self, source: Path) -> list[dict]:
        result = []
        for path in sorted(source.glob("*.mp3")):
            with _exclusive(self.root):
                entry = self.store(path)
                with self.connect() as db:
                    db.execute("INSERT OR IGNORE INTO audio_assets VALUES(?,?,?)",
                               (path.name, entry["sha256"], entry["bytes"]))
            result.append({"name": path.name, **entry})
        (self.root / "audio-assets-manifest.json").write_text(
            json.dumps(result, indent=2), encoding="utf-8")
        return result

    def manifest(self, job: str, version: str) -> dict:
        with self.connect() as db:
            row = db.execute("SELECT manifest FROM versions WHERE job=? AND version=?",
                             (job, version)).fetchone()
        if row is None:
            raise KeyError(job)
        return json.loads(row["manifest"])

    def resource(self, job: str, version: str, name: str) -> Path:
        entry = self.manifest(job, version).get(name)
        if entry is None:
            raise KeyError(name)
        return self.objects / entry["sha256"]

    def timeline(self, job: str, version: str) -> dict:
        path = self.resource(job, version, "timeline.json")
        if path.stat().st_size > 8 * 1024 * 1024:
            raise ValueError("Timeline exceeds load budget")
        invalid_constants = []
        try:
            def reject_constant(value):
                invalid_constants.append(value)
                return None
            data = json.loads(path.read_text(encoding="utf-8-sig"), parse_constant=reject_constant)
        except RecursionError as error:
            raise ValueError("Timeline nesting exceeds load budget") from error
        if not isinstance(data, dict):
            raise ValueError("Timeline must be an object")
        if isinstance(data.get('events'), list) and len(data['events']) > 1000:
            data = {**data, 'status': 'incomplete', 'events': []}
        prefix = f"/api/watch-together/media/{job}/{version}/"
        def clean_text(value):
            # JSON accepts escaped lone UTF-16 surrogates; UTF-8 responses do not.
            return re.sub(r'[\ud800-\udfff]', '\ufffd', value)

        def remap(value, depth=0):
            if depth > 32:
                raise ValueError("Timeline nesting exceeds load budget")
            if isinstance(value, float) and not math.isfinite(value):
                invalid_constants.append('non-finite number')
                return None
            if isinstance(value, str):
                value = clean_text(value)
                if value.startswith(f"/media/{job}/"):
                    return prefix + quote(value[len(f"/media/{job}/"):], safe='/')
                return value
            if isinstance(value, dict):
                normalized = {}
                for key, item in value.items():
                    key = clean_text(key)
                    if key in normalized:
                        raise ValueError("Timeline keys collide after Unicode normalization")
                    normalized[key] = remap(item, depth + 1)
                return normalized
            if isinstance(value, list):
                return [remap(v, depth + 1) for v in value]
            return value
        timeline = {**remap(data), "id": job, "version": version}
        bvid = timeline.get('bvid')
        timeline['bvid'] = bvid if isinstance(bvid, str) and re.fullmatch(r'BV[0-9A-Za-z]{10}', bvid) else None
        cover = timeline.get('cover')
        cover_name = unquote(cover[len(prefix):]) if isinstance(cover, str) and cover.startswith(prefix) else None
        cover_entry = self.manifest(job, version).get(cover_name)
        if (cover_entry is None or Path(cover_name).suffix.lower() not in {'.jpg', '.jpeg', '.png', '.webp', '.gif'}
                or not (self.objects / cover_entry['sha256']).is_file()):
            timeline['cover'] = None
        if invalid_constants:
            timeline['status'] = 'incomplete'
        title = timeline.get('title')
        timeline['title'] = title[:500] if isinstance(title, str) else job
        usage = timeline.get('usage')
        timeline['usage'] = usage if isinstance(usage, dict) and len(json.dumps(usage, ensure_ascii=True)) <= 32768 else None
        for key in ('warnings', 'warning_keys'):
            values = timeline.get(key)
            timeline[key] = [value[:500] for value in values[:32] if isinstance(value, str)] if isinstance(values, list) else []
        if timeline.get('status') == 'ready':
            events = timeline.get('events', [])
            if not isinstance(events, list) or any(not isinstance(cue, dict) for cue in events):
                timeline['status'] = 'incomplete'
                return timeline
            def valid_time(value):
                if type(value) not in (int, float):
                    return False
                try:
                    return math.isfinite(value) and value >= 0
                except OverflowError:
                    return False
            if any(not valid_time(cue.get('at')) or
                   (cue.get('audio') is not None and cue.get('audio') != '' and (not isinstance(cue['audio'], str) or
                                         not valid_time(cue.get('duration')) or cue['duration'] == 0))
                   for cue in events):
                timeline['status'] = 'incomplete'
                return timeline
            audio_until = -1
            def exceeds(end, boundary):
                return end > boundary and not math.isclose(end, boundary, rel_tol=0, abs_tol=1e-9)
            video_duration = timeline.get('duration')
            if video_duration is not None and (not valid_time(video_duration) or video_duration == 0):
                timeline['status'] = 'incomplete'
                return timeline
            for cue in sorted(events, key=lambda cue: cue['at']):
                if exceeds(audio_until, cue['at']) or (video_duration is not None and cue['at'] >= video_duration):
                    timeline['status'] = 'incomplete'
                    return timeline
                if cue.get('audio'):
                    audio_until = cue['at'] + cue['duration']
                    if not valid_time(audio_until) or (video_duration is not None and exceeds(audio_until, video_duration)):
                        timeline['status'] = 'incomplete'
                        return timeline
            manifest = self.manifest(job, version)
            audio_urls = {cue['audio'] for cue in events if cue.get('audio')}
            audio_bytes = 0
            for url in audio_urls:
                name = unquote(url[len(prefix):]) if url.startswith(prefix) else None
                audio_bytes += manifest.get(name, {}).get('bytes', 0)
            if len(audio_urls) > MAX_REACTION_AUDIO_FILES or audio_bytes > MAX_REACTION_AUDIO_BYTES:
                timeline['status'] = 'incomplete'
                return timeline
            references = [(timeline.get('video'), {'.mp4', '.webm'})]
            references.extend((cue.get('audio'), {'.wav', '.mp3', '.ogg', '.m4a'}) for cue in events if cue.get('audio'))
            for url, extensions in references:
                name = unquote(url[len(prefix):]) if isinstance(url, str) and url.startswith(prefix) else None
                entry = manifest.get(name)
                if entry is None or Path(name).suffix.lower() not in extensions or not (self.objects / entry['sha256']).is_file():
                    timeline['status'] = 'incomplete'
                    break
                path = self.objects / entry['sha256']
                stat = path.stat()
                role = 'video' if extensions == {'.mp4', '.webm'} else 'audio'
                if _probe_media(path, stat.st_size, stat.st_mtime_ns, role) is not True:
                    timeline['status'] = 'incomplete'
                    break
        return timeline

    def history(self) -> list[dict]:
        return self.history_page()['analyses']

    def _probe_targets(self, manifest) -> list:
        """Probe keys for every playable object a manifest names (a superset of a timeline's references)."""
        targets = []
        for name, entry in manifest.items() if isinstance(manifest, dict) else ():
            role = _PLAYABLE_ROLES.get(Path(str(name)).suffix.lower())
            if role is None or not isinstance(entry, dict):
                continue
            path = self.objects / str(entry.get("sha256", ""))
            try:
                stat = path.stat()
            except OSError:
                continue
            if path.is_file():
                targets.append((path, stat.st_size, stat.st_mtime_ns, role))
        return targets

    def _prewarmed_rows(self, rows):
        """Yield rows once their objects are prewarmed, a chunk at a time.

        A chunk gathers rows until their distinct uncached objects would exceed
        _PREWARM_CHUNK (a single larger row forms its own chunk). Prewarming a whole
        page up front could evict its first results before those rows are validated,
        costing one worker per evicted object on top of the batch.
        """
        chunk, pending = [], {}
        for row in rows:
            try:
                row_targets = self._probe_targets(json.loads(row["manifest"]))
            except ValueError:
                row_targets = []
            # Versions of one job share objects; only objects still to probe count toward the chunk.
            fresh = {key: None for key in row_targets if key not in pending and _cached_probe(key) is None}
            if chunk and len(pending) + len(fresh) > _PREWARM_CHUNK:
                _prewarm_probes(pending)
                yield from chunk
                chunk, pending = [], {}
            chunk.append(row)
            pending.update(fresh)
        if chunk:
            _prewarm_probes(pending)
            yield from chunk

    def history_page(self, limit=50, offset=0) -> dict:
        limit = max(1, min(100, int(limit)))
        offset = max(0, int(offset))
        with self.connect() as db:
            # Evicted versions no longer hold their media; only viewing history still names them.
            rows = db.execute("SELECT job, version, manifest FROM versions v WHERE NOT EXISTS ("
                              "SELECT 1 FROM evictions e WHERE e.job=v.job AND e.version=v.version) "
                              "ORDER BY v.rowid DESC LIMIT ? OFFSET ?",
                              (limit + 1, offset)).fetchall()
        result = []
        # Validation below still probes each reference; prewarming only makes those probes cache hits.
        for row in self._prewarmed_rows(rows[:limit]):
            try:
                timeline = self.timeline(row["job"], row["version"])
            except (KeyError, ValueError, OSError):
                timeline = {"status": "incomplete"}
            ready = timeline.get("status") == "ready"
            duration = timeline.get("duration")
            try:
                # Imported timelines may hold any JSON number; a huge integer overflows float().
                duration = float(duration) if type(duration) in (int, float) else None
            except OverflowError:
                duration = None
            result.append({"job": row["job"], "version": row["version"],
                           "title": timeline.get("title", row["job"]),
                           "status": timeline.get("status"), "usage": timeline.get("usage"),
                           "cover": timeline.get("cover"), "bvid": timeline.get("bvid"),
                           "duration": duration if duration is not None and math.isfinite(duration) and duration > 0 else None,
                           # Only the count: reaction text would spoil the video before it is watched.
                           "reactions": len(timeline["events"]) if ready and isinstance(timeline.get("events"), list) else None,
                           "progress": None, "last_watched": None, "completed": None})
        return {'analyses': result, 'next_offset': offset + limit if len(rows) > limit else None}

    def start_watch(self, job: str, version: str, character: str) -> str:
        self.manifest(job, version)
        identifier = uuid.uuid4().hex
        with self.connect() as db:
            db.execute("INSERT INTO watches(id,job,version,character) VALUES(?,?,?,?)",
                       (identifier, job, version, character))
        return identifier

    def record_watch(self, identifier: str, progress: float, event: dict) -> None:
        now = event.received_at if isinstance(event, WatchEvent) else datetime.now(timezone.utc).isoformat()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT events FROM watches WHERE id=?", (identifier,)).fetchone()
            if row is None:
                raise KeyError(identifier)
            events = json.loads(row["events"])
            entry = {**event, "position": progress, "recorded_at": now}
            entry.pop("_order", None)
            watched = event.get("type") in _PLAYED
            index = len(events)
            if isinstance(event, WatchEvent):
                # A fresh watch ID is issued for each start. Compare only
                # this watch's numbered suffix, leaving legacy history intact.
                entry["_order"] = event.order.sequence
                while index:
                    previous = events[index - 1]
                    sequence = previous.get("_order")
                    if type(sequence) is not int or sequence <= event.order.sequence:
                        break
                    if previous.get("type") in _PLAYED:
                        watched = False
                    index -= 1
            events.insert(index, entry)
            db.execute("""UPDATE watches SET progress=CASE WHEN ? THEN ? ELSE progress END,
                       last_watched=CASE WHEN ? THEN ? ELSE last_watched END,
                       completed=CASE WHEN ? THEN 1 ELSE completed END, events=? WHERE id=?""",
                       (index == len(events) - 1, progress, watched, now, any(item.get('type') == 'ended' for item in events),
                        json.dumps(events), identifier))

    def watch_brief(self, identifier: str):
        """What one viewing session amounts to, for the shared-experience card; None if unknown.

        ``played`` is whether the media host ever reported actual playback in
        this session. ``completed`` and the times cover every session of the
        same video and character, so a later partial rewatch does not undo
        "played through to the end". The completion card names the newest
        viewing that reached the end. Version and progress below still
        describe the requested viewing, even if it was only a partial replay.
        """
        with self.connect() as db:
            row = db.execute(
                "SELECT job,version,character,progress,events FROM watches WHERE id=?", (identifier,),
            ).fetchone()
            if row is None:
                return None
            # The creation order survives a delayed 'ended' from the older
            # viewing. Its last_watched timestamp could be the newest.
            siblings = list(db.execute(
                "SELECT version,completed,events FROM watches WHERE job=? AND character=? ORDER BY rowid",
                (row["job"], row["character"]),
            ))

        def events_of(raw):
            try:
                events = json.loads(raw or "[]")
            except ValueError:
                return []
            return [event for event in events if isinstance(event, dict)] if isinstance(events, list) else []

        stamps = []
        completed_version = None
        for sibling in siblings:
            if sibling["completed"]:
                completed_version = sibling["version"]
            for event in events_of(sibling["events"]):
                if event.get("type") in _PLAYED and event.get("recorded_at"):
                    stamps.append(str(event["recorded_at"]))
        progress = row["progress"]
        events = events_of(row["events"])
        # The tail and progress come from the same row read. A later seek or
        # progress report can supersede the pause that scheduled this card.
        tail = events[-1] if events else {}
        return {
            "job": row["job"], "version": row["version"], "character": row["character"],
            "progress": float(progress) if type(progress) in (int, float) and math.isfinite(progress) else None,
            "progress_sequence": tail.get("_order") if tail.get("position") == progress else None,
            "played": any(event.get("type") in _PLAYED for event in events),
            "completed": completed_version is not None, "completed_version": completed_version,
            "first_played": min(stamps) if stamps else None,
            "last_played": max(stamps) if stamps else None,
        }

    def duration(self, job: str, version: str):
        """Video length in seconds from the timeline JSON alone, without media probes; None if unknown."""
        try:
            path = self.resource(job, version, "timeline.json")
            if path.stat().st_size > 8 * 1024 * 1024:
                return None
            data = json.loads(path.read_text(encoding="utf-8-sig"), parse_constant=lambda value: None)
        except (KeyError, ValueError, OSError, RecursionError):
            return None
        value = data.get("duration") if isinstance(data, dict) else None
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            return None
        return float(value)

    def watches(self, limit=50, offset=0) -> list[dict]:
        return self.watch_page(limit, offset)['watches']

    def title(self, job: str, version: str):
        """Display title read from the timeline JSON alone, without media probes; None if unreadable."""
        key = (job, version)
        with self._titles_lock:
            if key in self._titles:
                self._titles.move_to_end(key)
                return self._titles[key]
        try:
            path = self.resource(job, version, "timeline.json")
            if path.stat().st_size > 8 * 1024 * 1024:
                return None
            data = json.loads(path.read_text(encoding="utf-8-sig"), parse_constant=lambda value: None)
        except (KeyError, ValueError, OSError, RecursionError):
            return None
        title = data.get("title") if isinstance(data, dict) else None
        title = re.sub(r'[\ud800-\udfff]', '�', title)[:500] if isinstance(title, str) else None
        with self._titles_lock:
            self._titles[key] = title
            while len(self._titles) > 1024:
                self._titles.popitem(last=False)
        return title

    def watch_page(self, limit=50, offset=0) -> dict:
        limit = max(1, min(100, int(limit)))
        offset = max(0, int(offset))
        with self.connect() as db:
            rows = [dict(row) for row in db.execute(
                "SELECT id,job,version,character,progress,last_watched,completed FROM watches "
                "ORDER BY last_watched DESC, id DESC LIMIT ? OFFSET ?", (limit + 1, offset))]
        for row in rows[:limit]:
            row["title"] = self.title(row["job"], row["version"])
        return {'watches': rows[:limit], 'next_offset': offset + limit if len(rows) > limit else None}

    def verify(self) -> dict:
        failures, checked = [], {}
        with self.connect() as db:
            versions = list(db.execute("SELECT job, version, manifest FROM versions"))
            assets = list(db.execute("SELECT * FROM audio_assets"))
            evicted = {(row['job'], row['version']) for row in db.execute("SELECT job, version FROM evictions")}
        file_count, logical_bytes = 0, 0
        for row in versions:
            gone = (row['job'], row['version']) in evicted
            for name, entry in json.loads(row['manifest']).items():
                key = entry['sha256']
                path = self.objects / key
                if key not in checked:
                    checked[key] = path.stat().st_size if path.is_file() and digest(path) == key else None
                # Maintenance deletes frames and the media of evicted versions on purpose.
                removed = is_disposable(name) or (gone and not _kept_after_eviction(name))
                if checked[key] != entry['bytes'] and not (removed and not path.exists()):
                    failures.append(f"{row['job']}/{row['version']}/{name}")
                file_count += 1
                logical_bytes += entry['bytes']
        for entry in assets:
            key = entry['sha256']
            path = self.objects / key
            if key not in checked:
                checked[key] = path.stat().st_size if path.is_file() and digest(path) == key else None
            if checked[key] != entry['bytes']:
                failures.append(entry['name'])
        return {'jobs':len({row['job'] for row in versions}), 'versions':len(versions),
                'evicted_versions':len(evicted),
                'files':file_count, 'logical_bytes':logical_bytes, 'audio_assets':len(assets),
                'unique_objects':len(checked), 'failures':failures, 'verified':not failures}

    def holds_staged_copy(self, job: str, folder: Path, *, wait: float = -1, stop=None) -> bool:
        """Whether a version of ``job`` names exactly ``folder``'s files, so the folder can go.

        Objects the matching version still needs are compared with the folder by
        content and restored from it when missing or damaged. ``wait``/``stop``
        bound the wait for the library (see _exclusive).
        """
        manifest = {}
        for file in sorted(folder.rglob("*")):
            if file.is_symlink():
                return False
            if file.is_file():
                manifest[file.relative_to(folder).as_posix()] = {"sha256": digest(file), "bytes": file.stat().st_size}
        version = hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        with _exclusive(self.root, timeout=wait, stop=stop):
            with self.connect() as db:
                if db.execute("SELECT 1 FROM versions WHERE job=? AND version=?", (job, version)).fetchone() is None:
                    return False
                gone = db.execute("SELECT 1 FROM evictions WHERE job=? AND version=?",
                                  (job, version)).fetchone() is not None
            for name, entry in manifest.items():
                if is_disposable(name):
                    continue
                target = self.objects / entry["sha256"]
                if (gone and not _kept_after_eviction(name) and not target.exists()
                        and not self._needed_elsewhere(entry["sha256"])):
                    # Evicted media stays deleted, unless a kept version or audio asset
                    # shares it; a copy still on disk is checked like any other below.
                    continue
                try:
                    # The folder may be the only good copy left: compare contents, not sizes.
                    intact = target.stat().st_size == entry["bytes"] and digest(target) == entry["sha256"]
                except OSError:
                    intact = False
                if not intact:
                    self.store(folder / name)
        return True

    def mark_opened(self, job: str, version: str) -> None:
        """Record that the scene loaded this version; maintenance spares it for a while.

        Stored, so a restart keeps it. Waits only for a maintenance run's eviction
        decision in this process: either that run sees this record, or it has
        already decided, and a version it did not evict keeps its media.
        """
        now = datetime.now(timezone.utc).isoformat()
        with _open_lock:
            with self.connect() as db:
                db.execute("INSERT INTO opened(job, version, opened_at) SELECT ?, ?, ? WHERE EXISTS ("
                           "SELECT 1 FROM versions WHERE job=? AND version=?) "
                           "ON CONFLICT(job, version) DO UPDATE SET opened_at=excluded.opened_at",
                           (job, version, now, job, version))

    def _needed_elsewhere(self, sha: str) -> bool:
        """Whether maintenance keeps this object for some version or asset (see _maintain).

        Kept: an audio asset, any file of a version that is not evicted (frames
        excepted), and the kept files (timeline, cover...) of evicted versions.
        """
        with self.connect() as db:
            if db.execute("SELECT 1 FROM audio_assets WHERE sha256=? LIMIT 1", (sha,)).fetchone():
                return True
            rows = list(db.execute(
                "SELECT v.manifest, EXISTS(SELECT 1 FROM evictions e WHERE e.job=v.job AND e.version=v.version) "
                "AS evicted FROM versions v WHERE instr(v.manifest, ?) > 0", (f'"{sha}"',)))
        for row in rows:
            try:
                manifest = json.loads(row["manifest"])
            except ValueError:
                continue
            for name, entry in manifest.items() if isinstance(manifest, dict) else ():
                if not isinstance(entry, dict) or entry.get("sha256") != sha or is_disposable(str(name)):
                    continue
                if not row["evicted"] or _kept_after_eviction(str(name)):
                    return True
        return False

    def _last_use(self, row, manifest):
        """Newest playback or import of a version; legacy rows without an import time use the timeline's object."""
        stamps = [_utc(row["played"]), _utc(row["imported_at"])]
        timeline = manifest.get("timeline.json")
        if row["imported_at"] is None and isinstance(timeline, dict):
            try:
                stamps.append(datetime.fromtimestamp(
                    (self.objects / str(timeline.get("sha256"))).stat().st_mtime, timezone.utc))
            except (OSError, ValueError, OverflowError):
                # No readable timeline object: the version counts as unused since ever.
                pass
        stamps = [stamp for stamp in stamps if stamp is not None]
        return max(stamps) if stamps else datetime.min.replace(tzinfo=timezone.utc)

    def maintain(self, now: datetime, *, retention: timedelta, capacity: int, recent: timedelta,
                 opened_within: timedelta = timedelta(0), stop=None,
                 wait: float = MAINTENANCE_WAIT_SECONDS) -> dict:
        """Evict versions unused for ``retention``, then the least recently used while the files
        eviction can free (video, reaction audio and anything else beyond kept files)
        exceed ``capacity`` bytes.

        A version's last use is its newest playback or its import, whichever is
        later. Versions used within ``recent`` are never evicted for capacity;
        versions the scene opened (``mark_opened``) within ``opened_within`` are
        never evicted. An evicted version keeps its timeline, evidence,
        planning and cover, so viewing history keeps its title, and leaves the
        analysis list; its video and reaction audio are deleted unless a kept
        version shares them. Analysis frames are always deleted, as are objects
        no manifest names and interrupted temporary copies older than a day.
        Skipped (``{"skipped": "busy"}``) when an import holds the library for ``wait``
        seconds, ``{"skipped": "stopped"}`` when ``stop`` ends the wait.
        """
        try:
            with _exclusive(self.root, timeout=wait, stop=stop):
                return self._maintain(now, retention=retention, capacity=capacity, recent=recent,
                                      opened_within=opened_within, stop=stop)
        except Timeout:
            return {"skipped": "stopped" if stop is not None and stop.is_set() else "busy"}

    def _maintain(self, now, *, retention, capacity, recent, opened_within, stop) -> dict:
        # Opened records must not change between being read here and the evictions
        # being committed; mark_opened waits for this step only, never for imports
        # or for the deletions below.
        with _open_lock:
            with self.connect() as db:
                db.execute("DELETE FROM opened WHERE opened_at < ?", ((now - opened_within).isoformat(),))
                protected = {(row["job"], row["version"]) for row in db.execute("SELECT job, version FROM opened")}
                rows = list(db.execute(
                    "SELECT v.rowid AS position, v.job, v.version, v.manifest, v.imported_at, "
                    "(SELECT MAX(w.last_watched) FROM watches w WHERE w.job=v.job AND w.version=v.version) AS played, "
                    "EXISTS(SELECT 1 FROM evictions e WHERE e.job=v.job AND e.version=v.version) AS evicted "
                    "FROM versions v"))
                kept = {row["sha256"] for row in db.execute("SELECT sha256 FROM audio_assets")}
            on_disk = {}
            with os.scandir(self.objects) as entries:
                for entry in entries:
                    try:
                        if entry.is_file(follow_symlinks=False):
                            stat = entry.stat(follow_symlinks=False)
                            on_disk[entry.name] = (stat.st_size, stat.st_mtime)
                    except OSError:
                        continue
            named = set(kept)
            references = Counter()
            live = []
            for row in rows:
                try:
                    manifest = json.loads(row["manifest"])
                except ValueError:
                    manifest = {}
                if not isinstance(manifest, dict):
                    manifest = {}
                media = []
                for name, entry in manifest.items():
                    sha = entry.get("sha256") if isinstance(entry, dict) else None
                    if not isinstance(sha, str):
                        continue
                    named.add(sha)
                    if is_disposable(str(name)):
                        continue
                    if _kept_after_eviction(str(name)):
                        kept.add(sha)
                    elif not row["evicted"]:
                        media.append(sha)
                if not row["evicted"]:
                    references.update(media)
                    live.append({"key": (row["job"], row["version"]), "position": row["position"],
                                 "media": media, "used": self._last_use(row, manifest)})
            # Kept files and audio assets stay whatever is evicted, so only what eviction
            # frees counts toward the cap (partial downloads included); otherwise a large
            # unfreeable part would evict every video.
            media_bytes = sum(on_disk.get(sha, (0, 0))[0] for sha in references if sha not in kept)
            kept_bytes = sum(on_disk.get(sha, (0, 0))[0] for sha in kept)

            def release(item):
                nonlocal media_bytes
                for sha in item["media"]:
                    references[sha] -= 1
                    if references[sha] == 0:
                        del references[sha]
                        if sha not in kept:
                            media_bytes -= on_disk.get(sha, (0, 0))[0]

            evictions = []
            candidates = sorted((item for item in live if item["key"] not in protected),
                                key=lambda item: (item["used"], item["position"]))
            for item in candidates:
                if item["used"] < now - retention:
                    reason = "unused"
                elif media_bytes > capacity and item["used"] < now - recent:
                    reason = "capacity"
                else:
                    continue
                release(item)
                evictions.append((*item["key"], now.isoformat(), reason))
            if stop is not None and stop.is_set():
                # Stopped while deciding: hide nothing whose media would then stay on disk.
                return {"skipped": "stopped"}
            if evictions:
                with self.connect() as db:
                    db.executemany("INSERT OR IGNORE INTO evictions(job, version, evicted_at, reason) "
                                   "VALUES (?, ?, ?, ?)", evictions)
        needed = kept | set(references)
        removed = freed = 0
        for name, (size, modified) in on_disk.items():
            if stop is not None and stop.is_set():
                break
            if name in needed:
                continue
            if name not in named and modified > (now - _ORPHAN_GRACE).timestamp():
                continue
            try:
                (self.objects / name).unlink()
            except OSError:
                # Open for playback on Windows, or already gone; the next run retries.
                continue
            removed += 1
            freed += size
        return {"evicted": sum(1 for item in evictions if item[3] == "unused"),
                "evicted_for_capacity": sum(1 for item in evictions if item[3] == "capacity"),
                "objects_removed": removed, "bytes_freed": freed, "media_bytes": media_bytes,
                "library_bytes": media_bytes + kept_bytes}
