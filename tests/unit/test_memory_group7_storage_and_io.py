"""Unit tests for Group 7 / PR-5b Slice 3: EventLog, Archive Shards, Outbox, Sync IO & User Directives."""

from __future__ import annotations

import asyncio
import builtins
from contextlib import contextmanager
import errno
import json
import os
import shutil
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from memory.archive_shards import ensure_entry_in_named_shard_sync
from memory import event_log as event_log_mod
from memory.evidence_handlers import make_reflection_state_changed_handler
from memory.outbox import Outbox
from memory.user_directives import UserDirectivesManager
from utils.character_memory import (
    fence_character_runtime_writes,
    unfence_character_runtime_writes,
)


@contextmanager
def _write_fence(name: str):
    fence_character_runtime_writes(name)
    try:
        yield
    finally:
        unfence_character_runtime_writes(name)


def _make_cm(tmp_path: Path) -> SimpleNamespace:
    return SimpleNamespace(memory_dir=str(tmp_path))


def _make_event_log(tmp_path: Path) -> event_log_mod.EventLog:
    log = event_log_mod.EventLog()
    log._config_manager = _make_cm(tmp_path)
    return log


def _make_outbox(tmp_path: Path) -> Outbox:
    ob = Outbox()
    ob._config_manager = _make_cm(tmp_path)
    return ob


# ---------------------------------------------------------------------------
# 1. EventLog: read-only paths + read_sentinel transient retry / OSError
# ---------------------------------------------------------------------------


def test_event_log_readonly_paths_never_create_character_dir(tmp_path: Path):
    """read_since and read_sentinel (sync and async) must not create missing character dirs."""
    log = _make_event_log(tmp_path)
    ghost_dir = tmp_path / "GhostChar"

    assert log.read_since("GhostChar", None) == []
    assert log.read_sentinel("GhostChar") is None
    assert not ghost_dir.exists()

    async def _run_async():
        assert await log.aread_since("GhostChar", "ev-1") == []
        assert await log.aread_sentinel("GhostChar") is None

    asyncio.run(_run_async())
    assert not ghost_dir.exists()


def test_read_sentinel_retries_transient_permission_error(tmp_path: Path, monkeypatch):
    """read_sentinel retries transient Windows replace/AV PermissionError via read_json_tolerating_replace."""
    from tests.fake_clock import patch_module_clock
    import utils.file_utils as file_utils

    log = _make_event_log(tmp_path)
    char_dir = tmp_path / "Neko"
    char_dir.mkdir(parents=True)
    sentinel_path = char_dir / "events_applied.json"
    sentinel_path.write_text(
        json.dumps({"last_applied_event_id": "ev-42", "ts": "2026-12-01T00:00:00"}),
        encoding="utf-8",
    )

    real_open = builtins.open
    attempts = 0

    def flaky_open(file, *args, **kwargs):
        nonlocal attempts
        if os.path.abspath(str(file)) == os.path.abspath(str(sentinel_path)):
            attempts += 1
            if attempts < 3:
                raise PermissionError(errno.EACCES, "Sharing violation", str(file))
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", flaky_open)
    patch_module_clock(monkeypatch, file_utils, sleep=lambda _s: None)

    assert log.read_sentinel("Neko") == "ev-42"
    assert attempts == 3


@pytest.mark.parametrize(
    "raw_bytes",
    [
        b"{broken json",
        b"\xff\xfe\xfd",
        b"[1, 2, 3]",
        b'{"last_applied_event_id": 12345}',
    ],
)
def test_read_sentinel_corrupt_or_invalid_shape_returns_none(tmp_path: Path, raw_bytes: bytes):
    """Corrupt JSON, invalid UTF-8, non-dict JSON, and non-str IDs degrade to None."""
    log = _make_event_log(tmp_path)
    char_dir = tmp_path / "Neko"
    char_dir.mkdir(parents=True)
    (char_dir / "events_applied.json").write_bytes(raw_bytes)

    assert log.read_sentinel("Neko") is None


def test_read_sentinel_persistent_oserror_propagates_without_false_conflict_or_replay(
    tmp_path: Path, monkeypatch
):
    """Persistent non-missing OSError propagates instead of looking like an absent sentinel."""
    log = _make_event_log(tmp_path)
    ev1 = log.record_and_save(
        "Neko",
        "reflection.state_changed",
        {"reflection_id": "r1", "from": "pending", "to": "confirmed"},
        sync_load_view=lambda _n: [],
        sync_mutate_view=lambda _v: None,
        sync_save_view=lambda _n, _v: None,
    )
    ev2 = log.append(
        "Neko",
        "reflection.state_changed",
        {"reflection_id": "r2", "from": "pending", "to": "confirmed"},
    )
    assert log.read_sentinel("Neko") == ev1

    def locked_read(_path):
        raise PermissionError(errno.EACCES, "Locked by AV", str(_path))

    monkeypatch.setattr(event_log_mod, "read_json_tolerating_replace", locked_read)

    with pytest.raises(PermissionError):
        log.read_sentinel("Neko")

    called = []
    with pytest.raises(PermissionError) as exc_info:
        log.apply_and_advance(
            "Neko",
            ev2,
            lambda: called.append("ran") or True,
            expected_sentinel=ev1,
        )
    assert not isinstance(exc_info.value, event_log_mod.SentinelConflictError)
    assert called == []

    reconciler = event_log_mod.Reconciler(log)
    reconciler.register(
        "reflection.state_changed",
        lambda _n, _p: called.append("replayed") or True,
    )
    with pytest.raises(PermissionError):
        asyncio.run(reconciler.areconcile("Neko"))
    assert called == []
    assert "Neko" in log._replay_paused


# ---------------------------------------------------------------------------
# 2. Evidence handlers: reflection.state_changed stale replay guard
# ---------------------------------------------------------------------------


class _FakeReflectionEngine:
    def __init__(self, tmp_path: Path, initial: list[dict]):
        self._path = tmp_path / "Neko" / "reflections.json"
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(json.dumps(initial, ensure_ascii=False), encoding="utf-8")

    def _reflections_path(self, _name: str) -> str:
        return str(self._path)

    def read_items(self) -> list[dict]:
        return json.loads(self._path.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "terminal_status",
    ["promoted", "merged", "denied", "promote_blocked", "archived"],
)
def test_reflection_state_changed_skips_stale_replay_over_terminal_status(
    tmp_path: Path, terminal_status: str
):
    """Replaying an older pending->confirmed event must not downgrade a terminal reflection."""
    engine = _FakeReflectionEngine(
        tmp_path,
        [
            {
                "id": "ref-1",
                "text": "User enjoys cycling",
                "status": terminal_status,
                "confirmed_at": "2026-10-01T00:00:00",
                "promoted_at": "2026-10-02T00:00:00",
            }
        ],
    )
    handler = make_reflection_state_changed_handler(engine)

    changed = handler(
        "Neko",
        {
            "reflection_id": "ref-1",
            "from": "pending",
            "to": "confirmed",
            "ts": "2026-09-01T00:00:00",
        },
    )
    assert changed is False
    items = engine.read_items()
    assert items[0]["status"] == terminal_status
    assert items[0]["confirmed_at"] == "2026-10-01T00:00:00"


def test_reflection_state_changed_legacy_event_without_from_refuses_terminal_downgrade(
    tmp_path: Path,
):
    """Legacy events omitting 'from' still refuse downgrading a terminal status to non-terminal."""
    engine = _FakeReflectionEngine(
        tmp_path,
        [
            {
                "id": "ref-1",
                "text": "User enjoys cycling",
                "status": "promoted",
                "confirmed_at": "2026-10-01T00:00:00",
            }
        ],
    )
    handler = make_reflection_state_changed_handler(engine)

    changed = handler(
        "Neko",
        {
            "reflection_id": "ref-1",
            "to": "confirmed",
            "ts": "2026-09-01T00:00:00",
        },
    )
    assert changed is False
    assert engine.read_items()[0]["status"] == "promoted"


def test_reflection_state_changed_allows_valid_forward_and_idempotent_replay(tmp_path: Path):
    """Valid forward transitions and idempotent completion at `to` still apply cleanly."""
    engine = _FakeReflectionEngine(
        tmp_path,
        [{"id": "ref-1", "text": "User enjoys cycling", "status": "pending"}],
    )
    handler = make_reflection_state_changed_handler(engine)

    assert handler(
        "Neko",
        {
            "reflection_id": "ref-1",
            "from": "pending",
            "to": "confirmed",
            "ts": "2026-10-01T00:00:00",
        },
    ) is True
    assert engine.read_items()[0]["status"] == "confirmed"
    assert engine.read_items()[0]["confirmed_at"] == "2026-10-01T00:00:00"

    # Idempotent replay when already at `to` completes nothing new -> False.
    assert handler(
        "Neko",
        {
            "reflection_id": "ref-1",
            "from": "pending",
            "to": "confirmed",
            "ts": "2026-10-01T00:00:00",
        },
    ) is False

    # Next forward transition confirmed -> promoted applies cleanly.
    assert handler(
        "Neko",
        {
            "reflection_id": "ref-1",
            "from": "confirmed",
            "to": "promoted",
            "ts": "2026-10-02T00:00:00",
        },
    ) is True
    assert engine.read_items()[0]["status"] == "promoted"
    assert engine.read_items()[0]["promoted_at"] == "2026-10-02T00:00:00"


# ---------------------------------------------------------------------------
# 3. Archive shards: copy-fingerprint deduplication
# ---------------------------------------------------------------------------


def test_ensure_entry_in_named_shard_sync_dedups_by_id_fingerprint_and_subject(tmp_path: Path):
    """Same id + newer archived_at (re-archive) and distinct subjects must not be dropped."""
    archive_dir = str(tmp_path / "archive")
    shard_basename = "2026-12-01_a1b2c3d4.json"
    shard_path = Path(archive_dir) / shard_basename

    first = {"id": "r1", "archived_at": "2026-10-01T00:00:00", "text": "first copy"}
    assert ensure_entry_in_named_shard_sync(archive_dir, shard_basename, first) is True
    # Exact duplicate copy -> idempotent no-op.
    assert ensure_entry_in_named_shard_sync(archive_dir, shard_basename, dict(first)) is False

    # Same id re-archived at a later timestamp -> must append second copy.
    rearchived = {
        "id": "r1",
        "archived_at": "2026-10-05T00:00:00",
        "text": "restored then archived",
    }
    assert ensure_entry_in_named_shard_sync(archive_dir, shard_basename, rearchived) is True

    # Different id sharing the exact same batch archived_at -> must append.
    batch_peer = {"id": "r2", "archived_at": "2026-10-05T00:00:00", "text": "same batch peer"}
    assert ensure_entry_in_named_shard_sync(archive_dir, shard_basename, batch_peer) is True

    # Subject-aware dedup: legacy copy without entity_key vs copy with entity_key are distinct.
    legacy_persona = {"id": "p1", "archived_at": "2026-10-06T00:00:00", "text": "owns a cat"}
    scoped_persona = {
        "id": "p1",
        "archived_at": "2026-10-06T00:00:00",
        "entity_key": "user:pet",
        "text": "owns a cat",
    }
    assert ensure_entry_in_named_shard_sync(archive_dir, shard_basename, legacy_persona) is True
    assert ensure_entry_in_named_shard_sync(archive_dir, shard_basename, scoped_persona) is True
    assert (
        ensure_entry_in_named_shard_sync(archive_dir, shard_basename, dict(scoped_persona))
        is False
    )

    stored = json.loads(shard_path.read_text(encoding="utf-8"))
    assert len(stored) == 5
    assert [e["id"] for e in stored] == ["r1", "r1", "r2", "p1", "p1"]
    assert [e["archived_at"] for e in stored[:2]] == [
        "2026-10-01T00:00:00",
        "2026-10-05T00:00:00",
    ]


# ---------------------------------------------------------------------------
# 4. Outbox: read-only paths & write fencing
# ---------------------------------------------------------------------------


def test_outbox_readonly_and_compact_never_create_character_dir(tmp_path: Path):
    """pending_ops, compact, and maybe_compact must not create missing character dirs."""
    ob = _make_outbox(tmp_path)
    ghost_dir = tmp_path / "GhostChar"

    assert ob.pending_ops("GhostChar") == []
    assert ob.compact("GhostChar") == 0
    assert ob.maybe_compact("GhostChar") == 0
    assert not ghost_dir.exists()


def test_outbox_write_path_preserves_custom_filename_in_default_character_dir(
    tmp_path: Path, monkeypatch
):
    """_write_outbox_path preserves a custom filename overridden inside the default character dir."""
    ob = _make_outbox(tmp_path)
    custom_path = os.path.join(str(tmp_path), "Neko", "custom_outbox.ndjson")
    monkeypatch.setattr(ob, "_outbox_path", lambda _name: custom_path)

    op_id = ob.append_pending("Neko", "test.op", {"k": 7})
    assert Path(custom_path).is_file()
    assert not (tmp_path / "Neko" / "outbox.ndjson").exists()
    pending = ob.pending_ops("Neko")
    assert len(pending) == 1
    assert pending[0]["op_id"] == op_id


def test_outbox_write_and_compact_respect_character_write_fence(tmp_path: Path):
    """Write fencing blocks outbox appends (without creating dirs) and skips compaction rewrites."""
    ob = _make_outbox(tmp_path)

    op1 = ob.append_pending("Neko", "test.op", {"k": 1})
    ob.append_done("Neko", op1)
    raw_before = (tmp_path / "Neko" / "outbox.ndjson").read_text(encoding="utf-8")

    with _write_fence("Neko"):
        with pytest.raises(PermissionError):
            ob.append_pending("Neko", "test.op", {"k": 2})
        with pytest.raises(PermissionError):
            ob.append_done("Neko", op1)
        with pytest.raises(PermissionError):
            ob.append_attempt("Neko", op1)
        assert ob.compact("Neko") == 0

    assert (tmp_path / "Neko" / "outbox.ndjson").read_text(encoding="utf-8") == raw_before

    # Fenced write on a deleted/nonexistent character must not recreate its directory.
    deleted_dir = tmp_path / "DeletedChar"
    with _write_fence("DeletedChar"):
        with pytest.raises(PermissionError):
            ob.append_pending("DeletedChar", "test.op", {"k": 1})
    assert not deleted_dir.exists()


# ---------------------------------------------------------------------------
# 5. Long-term sync: event-loop IO offload
# ---------------------------------------------------------------------------


def _make_cached_cm(tmp_path: Path, uid: str, *, warm: bool):
    """ConfigManager stand-in with _characters_cache_lock whose sync load_characters fails."""
    data = {"猫娘": {"Neko": {"_reserved": {"character_uid": uid}}}}

    class _CachedCM:
        def __init__(self):
            self.memory_dir = str(tmp_path / "memory")
            self.app_docs_dir = str(tmp_path / "app_docs")
            self.local_state_dir = str(tmp_path / "local_state")
            self._characters_cache_lock = threading.Lock()
            self._characters_cache = data if warm else None
            self.aload_calls = 0

        def load_characters(self):
            raise AssertionError("sync load_characters must not be called on the event loop")

        async def aload_characters(self):
            self.aload_calls += 1
            return data

    return _CachedCM()


def test_long_term_sync_consume_runs_disk_preflight_off_event_loop(tmp_path: Path, monkeypatch):
    """consume() checks incoming file existence and authority on a worker thread."""
    import app.memory_server.long_term_sync as lts

    uid = "a" * 32
    cm = _make_cached_cm(tmp_path, uid, warm=True)
    incoming_path = lts.DesktopLongTermAdapter(cm).incoming_path(uid)
    incoming_path.parent.mkdir(parents=True, exist_ok=True)
    incoming_path.write_text("{}", encoding="utf-8")

    authority_threads: list[int] = []
    monkeypatch.setattr(lts.runtime, "_config_manager", cm)
    monkeypatch.setattr(
        lts,
        "_authority",
        lambda: authority_threads.append(threading.get_ident()) or None,
    )

    async def _run():
        main_tid = threading.get_ident()
        res = await lts.consume(uid)
        return main_tid, res

    main_tid, res = asyncio.run(_run())
    assert res is False
    assert len(authority_threads) == 1
    assert authority_threads[0] != main_tid


def test_long_term_sync_tend_organizer_avoids_sync_load_characters(tmp_path: Path, monkeypatch):
    """tend_organizer() resolves UID via aload_characters instead of sync _uid()."""
    import app.memory_server.long_term_sync as lts

    uid = "b" * 32
    cm = _make_cached_cm(tmp_path, uid, warm=True)
    publishable_calls: list[tuple[str, int]] = []

    async def fake_rank():
        return 1

    monkeypatch.setattr(lts.runtime, "_config_manager", cm)
    monkeypatch.setattr(lts, "_organizer_rank", fake_rank)
    monkeypatch.setattr(
        lts,
        "_publishable",
        lambda target_uid: publishable_calls.append((target_uid, threading.get_ident())) or False,
    )

    async def _run():
        main_tid = threading.get_ident()
        res = await lts.tend_organizer("Neko")
        return main_tid, res

    main_tid, res = asyncio.run(_run())
    assert res is False
    assert cm.aload_calls == 1
    assert len(publishable_calls) == 1
    assert publishable_calls[0][0] == uid
    assert publishable_calls[0][1] != main_tid


@pytest.mark.parametrize("warm", [True, False])
def test_long_term_sync_queue_capture_avoids_sync_load_characters_with_cache(
    tmp_path: Path, monkeypatch, warm: bool
):
    """queue_capture() reads cached UID without disk IO and resolves cold cache asynchronously."""
    import app.memory_server.long_term_sync as lts

    uid = "c" * 32
    cm = _make_cached_cm(tmp_path, uid, warm=warm)
    monkeypatch.setattr(lts.runtime, "_config_manager", cm)
    monkeypatch.setattr(lts, "_publishable", lambda _uid: False)

    async def _run():
        lts._capture_tasks.clear()
        lts._capture_requests.clear()
        lts._capture_intents.clear()
        orig_sleep = asyncio.sleep

        async def fast_sleep(_delay):
            await orig_sleep(0)

        monkeypatch.setattr(lts.asyncio, "sleep", fast_sleep)
        monkeypatch.setattr(lts.runtime, "_spawn_background_task", asyncio.create_task)

        lts.queue_capture("Neko", force=True)
        if warm:
            assert lts._capture_intents.get(uid) is True
        task = lts._capture_tasks.get("Neko")
        assert task is not None
        await task
        if not warm:
            assert cm.aload_calls == 1
        assert uid not in lts._capture_intents

    asyncio.run(_run())


def test_long_term_sync_aqueue_capture_after_extraction_offloads_uid_and_owed_mark(
    tmp_path: Path, monkeypatch
):
    """aqueue_capture_after_extraction resolves UID asynchronously and touches owed mark off-loop."""
    import app.memory_server.long_term_sync as lts

    uid = "d" * 32
    cm = _make_cached_cm(tmp_path, uid, warm=False)
    touch_threads: list[int] = []
    real_touch = lts._maintenance_domain

    def spy_touch(name):
        touch_threads.append(threading.get_ident())
        return real_touch(name)

    monkeypatch.setattr(lts.runtime, "_config_manager", cm)
    monkeypatch.setattr(lts, "_maintenance_domain", spy_touch)

    async def _run():
        lts._extraction_captures.clear()

        def fake_spawn(coro):
            coro.close()
            fut = asyncio.get_running_loop().create_future()
            fut.set_result(None)
            return fut

        monkeypatch.setattr(lts.runtime, "_spawn_background_task", fake_spawn)
        main_tid = threading.get_ident()
        await lts.aqueue_capture_after_extraction("Neko")
        lts._extraction_captures.clear()
        return main_tid

    main_tid = asyncio.run(_run())
    assert cm.aload_calls == 0  # UID lookup now shares the worker's grant lock.
    assert len(touch_threads) == 1
    assert touch_threads[0] != main_tid
    # No binding exists. An empty sentinel could otherwise leak into a later account.
    assert not lts.DesktopLongTermAdapter(cm).owed_path(uid).exists()


@pytest.mark.parametrize(
    "bad_payload",
    [
        None,
        [],
        {"猫娘": ["Neko"]},
        {"猫娘": "corrupt"},
        {"猫娘": {"Neko": "not-a-dict"}},
    ],
)
def test_long_term_sync_uid_helpers_handle_malformed_characters_payload(
    tmp_path: Path, monkeypatch, bad_payload
):
    """_uid, _cached_uid, and _auid return None on non-dict payloads or non-dict character maps."""
    import app.memory_server.long_term_sync as lts

    class _MalformedCM:
        def __init__(self):
            self.memory_dir = str(tmp_path / "memory")
            self._characters_cache_lock = threading.Lock()
            self._characters_cache = bad_payload

        def load_characters(self):
            return bad_payload

        async def aload_characters(self):
            return bad_payload

    monkeypatch.setattr(lts.runtime, "_config_manager", _MalformedCM())
    assert lts._uid("Neko") is None
    assert lts._cached_uid("Neko") == (True, None)
    assert asyncio.run(lts._auid("Neko")) is None


def test_long_term_sync_cold_cache_auid_error_backs_off_and_preserves_force(
    tmp_path: Path, monkeypatch
):
    """Transient _auid errors on cold-cache queue_capture back off inside run() and preserve force."""
    import app.memory_server.long_term_sync as lts

    uid = "e" * 32
    cm = _make_cached_cm(tmp_path, uid, warm=False)
    auid_attempts = 0

    async def flaky_aload():
        nonlocal auid_attempts
        auid_attempts += 1
        if auid_attempts == 1:
            raise OSError("temporary characters.json lock")
        return {"猫娘": {"Neko": {"_reserved": {"character_uid": uid}}}}

    cm.aload_characters = flaky_aload
    monkeypatch.setattr(lts.runtime, "_config_manager", cm)
    monkeypatch.setattr(lts, "_publishable", lambda _uid: True)

    captured_calls: list[tuple[str, bool, str]] = []
    sleep_delays: list[float] = []
    spawn_count = 0

    async def fake_consume(_uid):
        return False

    @lts.asynccontextmanager
    async def fake_views_locked(_name):
        yield

    async def fake_complete(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    def fake_capture(name, force, target_uid, publish):
        captured_calls.append((name, force, target_uid))
        return "captured"

    monkeypatch.setattr(lts, "consume", fake_consume)
    monkeypatch.setattr(lts, "_views_locked", fake_views_locked)
    monkeypatch.setattr(lts, "_complete_file_commit", fake_complete)
    monkeypatch.setattr(lts, "_capture", fake_capture)

    async def _run():
        nonlocal spawn_count
        lts._capture_tasks.clear()
        lts._capture_requests.clear()
        lts._capture_intents.clear()
        orig_sleep = asyncio.sleep

        async def record_sleep(delay):
            sleep_delays.append(delay)
            await orig_sleep(0)

        def count_spawn(coro):
            nonlocal spawn_count
            spawn_count += 1
            return asyncio.create_task(coro)

        monkeypatch.setattr(lts.asyncio, "sleep", record_sleep)
        monkeypatch.setattr(lts.runtime, "_spawn_background_task", count_spawn)

        lts.queue_capture("Neko", force=True)
        task = lts._capture_tasks.get("Neko")
        assert task is not None
        await task
        # Let done callbacks settle and verify no extra respawn occurred.
        await orig_sleep(0)
        # Restore asyncio.sleep before asyncio.run() teardown calls sleep(0).
        monkeypatch.setattr(lts.asyncio, "sleep", orig_sleep)

    asyncio.run(_run())
    assert spawn_count == 1
    assert auid_attempts == 2
    assert sleep_delays == [0.2, 0.4]
    assert captured_calls == [("Neko", True, uid)]
    assert "Neko" not in lts._capture_requests
    assert uid not in lts._capture_intents


def test_long_term_sync_warm_cache_reverify_switches_to_fresh_uid_on_recreate(
    tmp_path: Path, monkeypatch
):
    """Warm-cache queue_capture re-verifies UID via _auid and switches cleanly on recreate."""
    import app.memory_server.long_term_sync as lts

    stale_uid = "1" * 32
    fresh_uid = "2" * 32
    cm = _make_cached_cm(tmp_path, stale_uid, warm=True)

    async def fresh_aload():
        cm.aload_calls += 1
        return {"猫娘": {"Neko": {"_reserved": {"character_uid": fresh_uid}}}}

    cm.aload_characters = fresh_aload
    monkeypatch.setattr(lts.runtime, "_config_manager", cm)
    monkeypatch.setattr(lts, "_publishable", lambda target_uid: target_uid == fresh_uid)

    captured_calls: list[tuple[str, bool, str]] = []

    async def fake_consume(_uid):
        return False

    @lts.asynccontextmanager
    async def fake_views_locked(_name):
        yield

    async def fake_complete(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    def fake_capture(name, force, target_uid, publish):
        captured_calls.append((name, force, target_uid))
        return "captured"

    monkeypatch.setattr(lts, "consume", fake_consume)
    monkeypatch.setattr(lts, "_views_locked", fake_views_locked)
    monkeypatch.setattr(lts, "_complete_file_commit", fake_complete)
    monkeypatch.setattr(lts, "_capture", fake_capture)

    async def _run():
        lts._capture_tasks.clear()
        lts._capture_requests.clear()
        lts._capture_intents.clear()
        orig_sleep = asyncio.sleep

        async def fast_sleep(_delay):
            await orig_sleep(0)

        monkeypatch.setattr(lts.asyncio, "sleep", fast_sleep)
        monkeypatch.setattr(lts.runtime, "_spawn_background_task", asyncio.create_task)

        lts.queue_capture("Neko", force=True)
        assert lts._capture_intents.get(stale_uid) is True
        task = lts._capture_tasks.get("Neko")
        assert task is not None
        await task
        monkeypatch.setattr(lts.asyncio, "sleep", orig_sleep)

    asyncio.run(_run())
    assert cm.aload_calls == 1
    assert captured_calls == [("Neko", True, fresh_uid)]
    assert stale_uid not in lts._capture_intents
    assert fresh_uid not in lts._capture_intents


def test_long_term_sync_extraction_capture_rechecks_uid_and_preserves_mid_await_requests(
    tmp_path: Path, monkeypatch
):
    """Delayed extraction captures re-verify UID after sleeping, and a new request
    arriving while _auid yields None is not dropped."""
    import app.memory_server.long_term_sync as lts

    stale_uid = "3" * 32
    fresh_uid = "4" * 32
    cm = _make_cached_cm(tmp_path, stale_uid, warm=True)
    auid_stage = 0

    async def staged_aload():
        nonlocal auid_stage
        auid_stage += 1
        if auid_stage == 1:
            # Simulate a concurrent recreate + new queue_capture arriving mid-await.
            lts._capture_requests["Neko"] = True
            return {"猫娘": {}}
        return {"猫娘": {"Neko": {"_reserved": {"character_uid": fresh_uid}}}}

    cm.aload_characters = staged_aload
    monkeypatch.setattr(lts.runtime, "_config_manager", cm)
    monkeypatch.setattr(lts, "_publishable", lambda target_uid: target_uid == fresh_uid)

    captured_calls: list[tuple[str, bool, str]] = []

    async def fake_consume(_uid):
        return False

    @lts.asynccontextmanager
    async def fake_views_locked(_name):
        yield

    async def fake_complete(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    def fake_capture(name, force, target_uid, publish):
        captured_calls.append((name, force, target_uid))
        return "captured"

    monkeypatch.setattr(lts, "consume", fake_consume)
    monkeypatch.setattr(lts, "_views_locked", fake_views_locked)
    monkeypatch.setattr(lts, "_complete_file_commit", fake_complete)
    monkeypatch.setattr(lts, "_capture", fake_capture)

    async def _run():
        lts._capture_tasks.clear()
        lts._capture_requests.clear()
        lts._capture_intents.clear()
        lts._extraction_captures.clear()
        orig_sleep = asyncio.sleep

        async def fast_sleep(_delay):
            await orig_sleep(0)

        monkeypatch.setattr(lts.asyncio, "sleep", fast_sleep)
        monkeypatch.setattr(lts.runtime, "_spawn_background_task", asyncio.create_task)

        lts._spawn_extraction_capture("Neko", stale_uid)
        ext_task = lts._extraction_captures.get("Neko")
        assert ext_task is not None
        await ext_task
        cap_task = lts._capture_tasks.get("Neko")
        assert cap_task is not None
        await cap_task
        monkeypatch.setattr(lts.asyncio, "sleep", orig_sleep)

    asyncio.run(_run())
    assert auid_stage == 2
    assert captured_calls == [("Neko", True, fresh_uid)]
    assert "Neko" not in lts._capture_requests
    assert fresh_uid not in lts._capture_intents


# ---------------------------------------------------------------------------
# 6. UserDirectivesManager + NotifyMixin async offloading & dir/fence safety
# ---------------------------------------------------------------------------


def _make_directives_manager(tmp_path: Path) -> UserDirectivesManager:
    mgr = UserDirectivesManager()
    mgr._config_manager = _make_cm(tmp_path)
    return mgr


def test_user_directives_readonly_and_clear_never_create_character_dir(tmp_path: Path):
    """Read-only directive queries and clear() on absent characters must not create dirs."""
    mgr = _make_directives_manager(tmp_path)
    ghost_dir = tmp_path / "GhostChar"

    assert mgr.get_active("GhostChar") == []
    assert mgr.get_active_terms("GhostChar") == []
    assert mgr.render_prompt_block("GhostChar", "zh-CN") == ""
    mgr.clear("GhostChar")
    assert not ghost_dir.exists()

    async def _run():
        assert await mgr.aget_active("GhostChar") == []
        assert await mgr.aget_active_terms("GhostChar") == []
        assert await mgr.arender_prompt_block("GhostChar", "zh-CN") == ""

    asyncio.run(_run())
    assert not ghost_dir.exists()


def test_user_directives_write_fence_and_retire_block_writes_and_rollback_cache(tmp_path: Path):
    """Write fencing and retire_character block sidecar writes, avoid dir resurrection, and rollback cache."""
    mgr = _make_directives_manager(tmp_path)
    fenced_dir = tmp_path / "FencedChar"

    with _write_fence("FencedChar"):
        fenced_rec = mgr.record("FencedChar", locale="zh", kind="ban_topic", term="相亲")
        assert fenced_rec == {}
        pending_taken = mgr.take_pending_injection("FencedChar")
        assert pending_taken is False
        assert mgr.get_active_terms("FencedChar") == []
        with pytest.raises(PermissionError):
            asyncio.run(mgr.arecord("FencedChar", locale="zh", kind="ban_topic", term="相亲"))
        assert mgr.get_active_terms("FencedChar") == []
    assert not fenced_dir.exists()

    # Live character records cleanly, then is deleted and retired.
    saved = mgr.record("Mimi", locale="zh", kind="ban_topic", term="加班", now=1000.0)
    assert saved["term"] == "加班"
    mimi_dir = tmp_path / "Mimi"
    assert (mimi_dir / "user_directives.json").is_file()

    # Fenced purge_expired and remove must leave disk/cache intact and report 0 / False.
    with _write_fence("Mimi"):
        purged = mgr.purge_expired("Mimi", now=10**12)
        assert purged == 0
        removed = mgr.remove("Mimi", "加班")
        assert removed is False
        with pytest.raises(PermissionError):
            asyncio.run(mgr.aremove("Mimi", "加班"))
        assert mgr.get_active_terms("Mimi", now=1001.0) == ["加班"]

    # Delete directory and retire character: late writes must not resurrect the directory.
    shutil.rmtree(mimi_dir)
    mgr.retire_character("Mimi")
    retired_rec = mgr.record("Mimi", locale="zh", kind="ban_topic", term="加班", now=1005.0)
    assert retired_rec == {}
    with pytest.raises(PermissionError):
        asyncio.run(mgr.arecord("Mimi", locale="zh", kind="ban_topic", term="加班", now=1005.0))
    assert not mimi_dir.exists()

    # Reviving allows writes again.
    mgr.revive_character("Mimi")
    revived = mgr.record("Mimi", locale="zh", kind="ban_topic", term="加班", now=1010.0)
    assert revived["term"] == "加班"
    assert (mimi_dir / "user_directives.json").is_file()


def test_user_directives_async_helpers_and_notify_wrappers_run_off_event_loop(
    tmp_path: Path, monkeypatch
):
    """arender_prompt_block, aget_active_terms, and NotifyMixin helpers execute off the event loop."""
    from main_logic.core.notify import NotifyMixin

    mgr = _make_directives_manager(tmp_path)
    mgr.record("Neko", locale="en", kind="ban_topic", term="spoilers")

    # 1. Real UserDirectivesManager runs on a worker thread.
    observed_threads: list[int] = []
    real_render = mgr.render_prompt_block
    real_terms = mgr.get_active_terms

    def tracked_render(name, lang, *, now=None):
        observed_threads.append(threading.get_ident())
        return real_render(name, lang, now=now)

    def tracked_terms(name, *, now=None):
        observed_threads.append(threading.get_ident())
        return real_terms(name, now=now)

    monkeypatch.setattr(mgr, "render_prompt_block", tracked_render)
    monkeypatch.setattr(mgr, "get_active_terms", tracked_terms)

    async def _run_real():
        main_tid = threading.get_ident()
        terms = await NotifyMixin._aget_active_directive_terms(mgr, "Neko")
        block = await NotifyMixin._arender_directives_block(mgr, "Neko", "en")
        return main_tid, terms, block

    main_tid, terms, block = asyncio.run(_run_real())
    assert terms == ["spoilers"]
    assert "spoilers" in block
    # get_active_terms + render_prompt_block (which calls get_active_terms) all ran off-loop.
    assert len(observed_threads) == 3
    assert all(tid != main_tid for tid in observed_threads)

    # 2. Sync-only stub (without async methods) still offloads via asyncio.to_thread.
    stub_threads: list[int] = []

    class _SyncOnlyStub:
        def get_active_terms(self, _key):
            stub_threads.append(threading.get_ident())
            return ["stub-term"]

        def render_prompt_block(self, _key, _lang):
            stub_threads.append(threading.get_ident())
            return "STUB BLOCK"

    async def _run_stub():
        main_tid_local = threading.get_ident()
        stub = _SyncOnlyStub()
        t = await NotifyMixin._aget_active_directive_terms(stub, "Neko")
        b = await NotifyMixin._arender_directives_block(stub, "Neko", "en")
        return main_tid_local, t, b

    stub_main_tid, stub_terms, stub_block = asyncio.run(_run_stub())
    assert stub_terms == ["stub-term"]
    assert stub_block == "STUB BLOCK"
    assert len(stub_threads) == 2
    assert all(tid != stub_main_tid for tid in stub_threads)

    # 3. MagicMock (non-coroutine attribute auto-creation) delegates cleanly to sync methods.
    mock_mgr = MagicMock()
    mock_mgr.get_active_terms.return_value = ["mock-term"]
    mock_mgr.render_prompt_block.return_value = "MOCK BLOCK"

    async def _run_mock():
        t = await NotifyMixin._aget_active_directive_terms(mock_mgr, "Neko")
        b = await NotifyMixin._arender_directives_block(mock_mgr, "Neko", "en")
        return t, b

    mock_terms, mock_block = asyncio.run(_run_mock())
    assert mock_terms == ["mock-term"]
    assert mock_block == "MOCK BLOCK"
    mock_mgr.get_active_terms.assert_called_once_with("Neko")
    mock_mgr.render_prompt_block.assert_called_once_with("Neko", "en")


def test_notify_directives_snapshot_uses_single_read_and_preserves_mock_fallback(
    tmp_path: Path, monkeypatch
):
    """_arender_directives_snapshot reads terms once so terms and block never drift apart."""
    from main_logic.core.notify import NotifyMixin

    mgr = _make_directives_manager(tmp_path)
    mgr.record("Neko", locale="en", kind="ban_topic", term="spoilers")

    # 1. Real UserDirectivesManager reads once even if directive is deleted immediately after.
    read_threads: list[int] = []
    real_get_terms = mgr.get_active_terms

    def read_then_delete(name, *, now=None):
        read_threads.append(threading.get_ident())
        terms = real_get_terms(name, now=now)
        mgr.remove(name, "spoilers")
        return terms

    monkeypatch.setattr(mgr, "get_active_terms", read_then_delete)

    async def _run_real():
        main_tid = threading.get_ident()
        t, b = await NotifyMixin._arender_directives_snapshot(mgr, "Neko", "en")
        return main_tid, t, b

    main_tid, snap_terms, snap_block = asyncio.run(_run_real())
    assert len(read_threads) == 1
    assert read_threads[0] != main_tid
    assert snap_terms == ["spoilers"]
    assert "spoilers" in snap_block

    # 2. Sync-only snapshot helper offloads via asyncio.to_thread.
    sync_threads: list[int] = []

    class _SyncSnapshotStub:
        def render_prompt_block_with_terms(self, _key, _lang):
            sync_threads.append(threading.get_ident())
            return ["sync-term"], "SYNC SNAPSHOT"

    async def _run_sync():
        main_tid_local = threading.get_ident()
        t, b = await NotifyMixin._arender_directives_snapshot(_SyncSnapshotStub(), "Neko", "en")
        return main_tid_local, t, b

    sync_main_tid, sync_terms, sync_block = asyncio.run(_run_sync())
    assert sync_terms == ["sync-term"]
    assert sync_block == "SYNC SNAPSHOT"
    assert len(sync_threads) == 1
    assert sync_threads[0] != sync_main_tid

    # 3. Unconfigured MagicMock falls back cleanly to get_active_terms + render_prompt_block.
    mock_mgr = MagicMock()
    mock_mgr.get_active_terms.return_value = ["mock-term"]
    mock_mgr.render_prompt_block.return_value = "MOCK BLOCK"

    async def _run_mock():
        return await NotifyMixin._arender_directives_snapshot(mock_mgr, "Neko", "en")

    mock_terms, mock_block = asyncio.run(_run_mock())
    assert mock_terms == ["mock-term"]
    assert mock_block == "MOCK BLOCK"
    mock_mgr.get_active_terms.assert_called_once_with("Neko")
    mock_mgr.render_prompt_block.assert_called_once_with("Neko", "en")


def test_character_memory_runtime_cache_hooks_retire_revive_and_evict_user_directives(
    tmp_path: Path, monkeypatch
):
    """character_memory retire/revive/evict hooks drive user_directives singleton and pending set."""
    import memory.user_directives as ud_mod
    from utils.character_memory import (
        evict_character_runtime_caches,
        retire_character_runtime_caches,
        revive_character_runtime_caches,
    )

    # 1. Existing singleton path.
    mgr = _make_directives_manager(tmp_path)
    monkeypatch.setattr(ud_mod, "_GLOBAL_MANAGER", mgr)
    monkeypatch.setattr(ud_mod, "_PENDING_RETIREMENTS", set())

    saved = mgr.record("Mimi", locale="zh", kind="ban_topic", term="加班", now=1000.0)
    assert saved["term"] == "加班"
    mimi_dir = tmp_path / "Mimi"
    shutil.rmtree(mimi_dir)

    retire_character_runtime_caches("Mimi")
    assert mgr.record("Mimi", locale="zh", kind="ban_topic", term="加班", now=1005.0) == {}
    assert not mimi_dir.exists()

    revive_character_runtime_caches("Mimi")
    revived = mgr.record("Mimi", locale="zh", kind="ban_topic", term="加班", now=1010.0)
    assert revived["term"] == "加班"
    assert (mimi_dir / "user_directives.json").is_file()

    shutil.rmtree(mimi_dir)
    retire_character_runtime_caches("Mimi")
    assert mgr.record("Mimi", locale="zh", kind="ban_topic", term="加班", now=1015.0) == {}
    assert not mimi_dir.exists()

    evict_character_runtime_caches("Mimi")
    recreated = mgr.record("Mimi", locale="zh", kind="ban_topic", term="加班", now=1020.0)
    assert recreated["term"] == "加班"
    assert (mimi_dir / "user_directives.json").is_file()

    # 2. Pre-construction pending retirement survives lazy singleton creation.
    monkeypatch.setattr(ud_mod, "_GLOBAL_MANAGER", None)
    monkeypatch.setattr(ud_mod, "_PENDING_RETIREMENTS", set())

    retire_character_runtime_caches("BeforeBoot")
    assert ud_mod._GLOBAL_MANAGER is None
    lazy_mgr = ud_mod.get_user_directives_manager()
    lazy_mgr._config_manager = _make_cm(tmp_path)
    assert lazy_mgr.record("BeforeBoot", locale="zh", kind="ban_topic", term="加班") == {}
    assert not (tmp_path / "BeforeBoot").exists()

    revive_character_runtime_caches("BeforeBoot")
    assert lazy_mgr.record("BeforeBoot", locale="zh", kind="ban_topic", term="加班")["term"] == "加班"
    assert (tmp_path / "BeforeBoot" / "user_directives.json").is_file()
