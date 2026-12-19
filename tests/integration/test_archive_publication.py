"""Publication must wait for admitted archive commits, never a stale scan."""

import asyncio
from collections import OrderedDict
import itertools
import json
from pathlib import Path
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from tests.unit.test_evidence_archive import _install
from utils.file_utils import atomic_write_json


_NAME = "Synthetic"
_CUTS = ("sweep_read", "archive_read", "worker", "cancelled_worker", "before_append", "cancelled_append")
_REPLACEMENTS = ("same_process", "separate_process", "generation_only")
_PUBLICATIONS = ("hold", "retired", *_REPLACEMENTS)


def _entry(text, days, *, rid="r1"):
    return {
        "id": rid, "text": text, "entity": "master", "status": "confirmed",
        "source_fact_ids": [], "created_at": "2026-04-22T10:00:00",
        "feedback": None, "next_eligible_at": "2026-04-22T10:00:00",
        "sub_zero_days": days,
    }


async def _read_rows(path):
    return json.loads(await asyncio.to_thread(path.read_text, encoding="utf-8"))


def _read_shards(shards):
    return [
        row
        for path in shards.glob("*.json")
        for row in json.loads(path.read_text(encoding="utf-8"))
    ]


def _labels(rows):
    return [row["text"] for row in rows]


@pytest.fixture
def archive_stack(tmp_path, monkeypatch):
    from app.memory_server import evidence_loops, outbox_infra, review, routes, runtime
    from utils import recent_file

    journal, _, _, engine, _, config = _install(str(tmp_path))
    config.aload_characters = AsyncMock(return_value={"猫娘": {_NAME: {}}})
    view = Path(engine._reflections_path(_NAME))
    shards = Path(engine._reflections_archive_dir(_NAME))
    recent = tmp_path / _NAME / "recent.json"
    for path in (view, shards, recent, Path(journal._events_path(_NAME))):
        assert path.resolve().is_relative_to(tmp_path.resolve())

    # No live managers, network, model, embeddings or user directories.
    monkeypatch.setattr(runtime, "_config_manager", config)
    monkeypatch.setattr(runtime, "reflection_engine", engine)
    monkeypatch.setattr(runtime, "persona_manager", SimpleNamespace(aensure_persona=AsyncMock(return_value={})))
    monkeypatch.setattr(runtime, "fact_store", None)
    monkeypatch.setattr(runtime, "_dispose_character_engines_across_generations", lambda _: (0, 0))
    monkeypatch.setattr(runtime, "_active_character_requests", {})
    monkeypatch.setattr(runtime, "_active_character_request_events", {})
    monkeypatch.setattr(runtime, "_settle_locks", {})
    monkeypatch.setattr(runtime, "_reload_lock", asyncio.Lock())
    monkeypatch.setattr(outbox_infra, "_invalidate_resumed_outbox_replays", lambda _: None)
    monkeypatch.setattr(outbox_infra, "_volatile_cache_repairs", {})
    monkeypatch.setattr(review, "_review_spawn_locks", {})
    monkeypatch.setattr(review, "_retired_derived_task_names", set())
    monkeypatch.setattr(review, "_publication_held_derived_task_names", set())
    monkeypatch.setattr(review, "_derived_task_admission_claims", {})
    monkeypatch.setattr(review, "_released_derived_task_claim_tokens", OrderedDict())
    monkeypatch.setattr(routes, "_published_locale_identities", {})
    monkeypatch.setattr(routes, "_pending_hot_summaries", {})
    monkeypatch.setattr(routes, "_held_new_dialog_locales", {})
    monkeypatch.setattr(recent_file, "_GENERATIONS", {})
    monkeypatch.setattr(recent_file, "_NEXT_GENERATION", 1)
    monkeypatch.setattr(recent_file, "_REDIRECTS", {})
    monkeypatch.setattr(recent_file, "_DELETED", set())

    monkeypatch.setattr(outbox_infra, "_schedule_resumed_outbox_replay", lambda _: None)
    monkeypatch.setattr(evidence_loops, "_star_map_label_last_probe", {})
    monkeypatch.setattr(evidence_loops, "_subject_archive_last_run", {})
    return SimpleNamespace(
        journal=journal, engine=engine, view=view, shards=shards, recent=recent,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cut,publication",
    [("control", "unchanged"), ("control", "already_held"), *itertools.product(_CUTS, _PUBLICATIONS)],
)
async def test_archive_sweep_respects_publication(archive_stack, monkeypatch, cut, publication):
    """Exercise the real tick, admission gate, event journal, active view and shards."""
    from app.memory_server import evidence_loops, review, routes, runtime
    from app.memory_server.loop_scheduler import BackgroundLoopScheduler
    from memory import archive_shards
    from memory.event_log import EVT_REFLECTION_STATE_CHANGED
    from utils import recent_file

    monkeypatch.setattr(evidence_loops, "_amaybe_refresh_star_map_labels", AsyncMock())
    monkeypatch.setattr(evidence_loops, "_amaybe_sweep_subject_archive", AsyncMock())
    journal, engine = archive_stack.journal, archive_stack.engine
    view, shards, recent = archive_stack.view, archive_stack.shards, archive_stack.recent
    await engine.asave_reflections(_NAME, [_entry("old", 100_000)])

    started, resume, worker_done = asyncio.Event(), asyncio.Event(), asyncio.Event()
    release_worker = threading.Event()
    loop = asyncio.get_running_loop()
    read = engine._aload_reflections_full
    save = journal.record_and_save
    append = archive_shards.aappend_to_shard
    reads = 0

    async def pause_after_read(name):
        nonlocal reads
        reads += 1
        rows = await read(name)
        if reads == {"sweep_read": 1, "archive_read": 2}.get(cut):
            started.set()
            await resume.wait()
        return rows

    async def pause_before_append(*args, **kwargs):
        started.set()
        await resume.wait()
        return await append(*args, **kwargs)

    def pause_in_worker(*args, **kwargs):
        loop.call_soon_threadsafe(started.set)
        try:
            if not release_worker.wait(30):
                raise TimeoutError("archive probe did not release worker")
            return save(*args, **kwargs)
        finally:
            loop.call_soon_threadsafe(worker_done.set)

    monkeypatch.setattr(engine, "_aload_reflections_full", pause_after_read)
    appending = cut in {"before_append", "cancelled_append"}
    if appending:
        monkeypatch.setattr(archive_shards, "aappend_to_shard", pause_before_append)
    worker_cut = cut in {"worker", "cancelled_worker"}
    if worker_cut:
        monkeypatch.setattr(journal, "record_and_save", pause_in_worker)

    async def archive_snapshots():
        events = await asyncio.to_thread(journal.read_since, _NAME, None)
        return [
            event["payload"]["entry_snapshot"]
            for event in events
            if event["type"] == EVT_REFLECTION_STATE_CHANGED and event["payload"].get("to") == "archived"
        ]

    old_identity = routes._locale_identity(_NAME)

    async def release():
        hold = publication != "retired"
        result = await runtime.release_character_resources(
            _NAME, hold_derived_task_admission=hold,
            derived_task_claim_token="test-claim", derived_task_claim_generation=old_identity[1],
        )
        assert isinstance(result, dict) and result["status"] == "success"
        assert review.is_character_publication_held(_NAME) is hold
        assert not review.is_character_periodic_write_admitted(_NAME)

    scheduler = BackgroundLoopScheduler()
    scheduler.register(evidence_loops.default_loop_scheduler.get_spec("archive_sweep"))
    if publication == "already_held":
        await release()
    # Use an event rather than a timing assertion to observe the release at
    # its drain point, while the physical write deliberately cannot finish.
    reached_drain = asyncio.Event()
    wait_for_periodic = runtime.lifecycle_gate.wait_for_periodic_writes

    async def observe_drain(name, deadline):
        reached_drain.set()
        return await wait_for_periodic(name, deadline)

    monkeypatch.setattr(runtime.lifecycle_gate, "wait_for_periodic_writes", observe_drain)
    release_task = None
    cancelled = cut in {"cancelled_worker", "cancelled_append"}
    writing = cut not in {"control", "sweep_read"}
    tick = asyncio.create_task(scheduler.run_tick("archive_sweep"))
    try:
        if cut != "control":
            await asyncio.wait_for(started.wait(), 15)
            if cancelled:
                tick.cancel()
            assert _labels(await archive_snapshots()) == (["old"] if appending else [])
            release_task = asyncio.create_task(release())
            await asyncio.wait_for(reached_drain.wait(), 5)
            if writing:
                assert not release_task.done()
                assert not tick.done()
                assert not worker_done.is_set()
                assert not review.is_character_periodic_write_admitted(_NAME)
                with runtime.lifecycle_gate.periodic_write(_NAME) as admitted:
                    assert not admitted
                # No foreground or reload lock is held while workers drain.
                assert not runtime._get_settle_lock(_NAME).locked()
                assert not runtime._reload_lock.locked()
                resume.set()
                release_worker.set()
            await asyncio.wait_for(release_task, 5)
            if worker_cut:
                assert worker_done.is_set()
            # A read may be invalidated. A write already admitted must land
            # the entire event, view and shard before Main can publish.
            assert _labels(await _read_rows(view)) == ([] if writing else ["old"])
            assert _labels(await archive_snapshots()) == (["old"] if writing else [])
            archived = await asyncio.to_thread(_read_shards, shards)
            assert _labels(archived) == (["old"] if writing else [])
            if publication in _REPLACEMENTS:
                await asyncio.to_thread(
                    atomic_write_json, view, [_entry("fresh", 0), _entry("unrelated", 0, rid="r2")],
                )
                if publication != "separate_process":
                    recent_file.activate_recent_paths([recent])
                if publication != "generation_only":
                    routes._replace_locale_identity(_NAME)
                await review.resume_character_derived_task_admission(_NAME, published_generation=1)
                identity = routes._locale_identity(_NAME)
                assert not review.is_character_publication_held(_NAME)
                assert review.is_character_periodic_write_admitted(_NAME)
                assert (identity[0] is old_identity[0]) == (publication == "generation_only")
                assert (identity[1] != old_identity[1]) == (publication != "separate_process")
        before = await _read_rows(view)
    finally:
        resume.set()
        release_worker.set()
        (result,) = await asyncio.gather(tick, return_exceptions=True)
        if release_task is not None:
            await asyncio.gather(release_task, return_exceptions=True)
        if worker_cut and started.is_set():
            await asyncio.wait_for(worker_done.wait(), 15)
    if cancelled:
        assert isinstance(result, asyncio.CancelledError)
    elif isinstance(result, BaseException):
        raise result

    active = await _read_rows(view)
    archived = await asyncio.to_thread(_read_shards, shards)
    snapshots = await archive_snapshots()
    expected_archived = ["old"] if writing or publication == "unchanged" else []
    assert _labels(archived) == _labels(snapshots) == expected_archived
    if publication == "unchanged":
        assert active == []
    else:
        assert active == before
    if publication == "already_held":
        assert reads == 0
    if publication in _REPLACEMENTS:
        assert _labels(active) == ["fresh", "unrelated"]


@pytest.mark.asyncio
@pytest.mark.parametrize("hold", [False, True])
@pytest.mark.parametrize("action", ["timeout", "withdraw", "cancel"])
async def test_failed_release_compensates_only_its_own_claim(archive_stack, monkeypatch, hold, action):
    from app.memory_server import review, runtime

    gate = runtime.lifecycle_gate
    reached_drain = asyncio.Event()
    original_wait = gate.wait_for_periodic_writes

    async def observed(name, deadline):
        reached_drain.set()
        return await original_wait(name, deadline)

    monkeypatch.setattr(gate, "wait_for_periodic_writes", observed)
    dispose = Mock(return_value=(0, 0))
    monkeypatch.setattr(runtime, "_dispose_character_engines_across_generations", dispose)

    async def release(token):
        return await runtime.release_character_resources(
            _NAME, hold_derived_task_admission=hold,
            derived_task_claim_token=token, derived_task_claim_generation=0,
        )

    with gate.periodic_write("  " + _NAME + "  ") as admitted:
        assert admitted
        assert await gate.wait_for_periodic_writes("Other", asyncio.get_running_loop().time())
        if action == "timeout":
            monkeypatch.setattr(runtime, "_CHARACTER_REQUEST_DRAIN_TIMEOUT_SECONDS", 0.0)
            result = await release("claim")
            assert result.status_code == 503
        else:
            request = asyncio.create_task(release("claim"))
            await asyncio.wait_for(reached_drain.wait(), 5)
            assert not request.done()
            if action == "cancel":
                request.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await request
            else:
                await review.release_character_derived_task_admission_claim(_NAME, "claim")
                assert not request.done()
                with gate.periodic_write(_NAME) as late:
                    assert not late
        if action != "withdraw":
            assert review.is_character_periodic_write_admitted(_NAME)
            assert not await original_wait(_NAME, asyncio.get_running_loop().time())
    if action == "withdraw":
        assert (await asyncio.wait_for(request, 5)).status_code == 409
    assert review.is_character_periodic_write_admitted(_NAME)
    assert not review.is_character_publication_held(_NAME)
    assert (await release("claim")).status_code == 409
    dispose.assert_not_called()
    assert await original_wait(_NAME, asyncio.get_running_loop().time())


@pytest.mark.asyncio
async def test_full_reflection_scan_does_not_recreate_missing_directory(archive_stack, tmp_path):
    assert await archive_stack.engine._aload_reflections_full("Removed") == []
    assert not await asyncio.to_thread((tmp_path / "Removed").exists)


@pytest.mark.asyncio
async def test_archive_operations_are_individually_registered(archive_stack, monkeypatch):
    """Only store calls that can write participate, including cache initialization."""
    import config
    from app.memory_server import evidence_loops, runtime
    from memory import evidence
    from memory.scopes import MemorySubject

    subject = MemorySubject.group_chat("qq", "123")
    scoped = {**_entry("scoped", 0, rid="group"), **subject.as_entry_fields(),
              "created_at": "2000-01-01T00:00:00"}
    private = _entry("private", 100_000)
    seen = []

    def probe(label, response):
        async def observe(*args, **kwargs):
            now = asyncio.get_running_loop().time()
            busy = not await runtime.lifecycle_gate.wait_for_periodic_writes(_NAME, now)
            seen.append((label, busy))
            return response
        return observe

    monkeypatch.setattr(evidence, "maybe_mark_sub_zero", lambda *_: True)
    monkeypatch.setattr(config, "SCOPED_SUBJECT_ARCHIVE_ENABLED", True)
    monkeypatch.setattr(config, "SCOPED_SUBJECT_ARCHIVE_DRY_RUN", False)
    monkeypatch.setattr(evidence_loops, "_amaybe_refresh_star_map_labels", probe("star_probe", None))
    monkeypatch.setattr(runtime, "reflection_engine", SimpleNamespace(
        _aload_reflections_full=probe("reflections", [private, scoped]),
        aload_reflections=probe("active", [scoped]),
        aincrement_sub_zero=probe("reflection_increment", 100_001),
        aarchive_reflection=probe("reflection_archive", True),
    ))
    monkeypatch.setattr(runtime, "persona_manager", SimpleNamespace(
        aensure_persona=probe("persona_ensure", {
            "master": {"facts": [private]},
            subject.persona_section_key: {"facts": [scoped]},
        }),
        aincrement_sub_zero=probe("persona_increment", 100_001),
        aarchive_persona_entry=probe("persona_archive", True),
    ))
    monkeypatch.setattr(runtime, "fact_store", SimpleNamespace(
        aload_facts_full=probe("facts_load", [scoped]),
        aarchive_subject_facts=probe("scoped_facts", 1),
        aarchive_stale_weak_facts=probe("weak_facts", 1),
    ))

    await evidence_loops._run_archive_sweep_round()
    assert seen == [
        ("reflections", False), ("reflection_increment", True), ("reflection_archive", True),
        ("persona_ensure", True), ("persona_increment", True), ("persona_archive", True),
        ("facts_load", True), ("reflections", False), ("persona_ensure", True),
        ("active", False), ("scoped_facts", True), ("reflection_archive", True),
        ("persona_archive", True), ("weak_facts", True), ("star_probe", False),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("model_failure", [False, True])
@pytest.mark.parametrize("replacement", ["unchanged", "published", "snapshot", "waiting_for_lock"])
async def test_late_star_map_result_cannot_write_a_new_publication(
    archive_stack, monkeypatch, model_failure, replacement,
):
    """A delayed model call cannot delay release or write a stale label/failure stamp."""
    from app.memory_server import evidence_loops, review, routes, runtime
    from memory.analytics import star_map
    from memory.long_term_sync import advance_view_generation

    started, resume = asyncio.Event(), asyncio.Event()

    async def request(*args):
        started.set()
        await resume.wait()
        if model_failure:
            raise RuntimeError("mock model failed")
        return {"0": {"label": "old label", "motif": None}}

    async def direct(name, op, *args):
        return await op(*args)

    monkeypatch.setattr(evidence_loops.gates, "_ais_powerful_memory_enabled", AsyncMock(return_value=True))
    monkeypatch.setattr(evidence_loops, "run_with_character_prompt_locale", direct)
    monkeypatch.setattr(evidence_loops, "_amaybe_sweep_subject_archive", AsyncMock())
    monkeypatch.setattr(star_map, "abuild_star_map", AsyncMock(return_value={
        "ready": True, "clusters": [{"id": 0, "samples": ["synthetic"]}], "corpus_hash": "old",
        "points": [{"uid": "fact:master:f1", "cluster_id": 0}],
    }))
    monkeypatch.setattr(star_map, "assert_cloudsave_writable", Mock())
    monkeypatch.setattr(star_map, "_arequest_cluster_labels", request)
    save = Mock(return_value=True)
    monkeypatch.setattr(star_map, "_write_label_cache_sync", save)
    monkeypatch.setattr(star_map, "_record_label_failure_sync", save)
    tick = asyncio.create_task(evidence_loops._run_archive_sweep_round())
    try:
        await asyncio.wait_for(started.wait(), 5)
        lock = archive_stack.engine._get_alock(_NAME)
        assert not lock.locked() and not runtime._reload_lock.locked()
        assert await runtime.lifecycle_gate.wait_for_periodic_writes(_NAME, asyncio.get_running_loop().time())
        if replacement == "published":
            result = await runtime.release_character_resources(
                _NAME, hold_derived_task_admission=True,
                derived_task_claim_token="map", derived_task_claim_generation=0,
            )
            assert isinstance(result, dict) and result["status"] == "success"
            assert not tick.done()
            routes._replace_locale_identity(_NAME)
            await review.resume_character_derived_task_admission(_NAME, published_generation=1)
        elif replacement == "snapshot":
            await asyncio.to_thread(advance_view_generation, archive_stack.view.parent)
        elif replacement == "waiting_for_lock":
            waiting = asyncio.Event()
            acquire = lock.acquire

            async def observe():
                waiting.set()
                return await acquire()

            async with lock:
                monkeypatch.setattr(lock, "acquire", observe)
                resume.set()
                await asyncio.wait_for(waiting.wait(), 5)
                await asyncio.to_thread(advance_view_generation, archive_stack.view.parent)
    finally:
        resume.set()
        await tick
    assert save.call_count == (1 if replacement == "unchanged" else 0)


@pytest.mark.asyncio
async def test_daily_probe_windows_belong_to_the_published_identity(archive_stack, monkeypatch):
    from datetime import datetime

    import config
    from app.memory_server import evidence_loops, routes

    async def direct(name, op, *args):
        return await op(*args)

    subject, labels = AsyncMock(), AsyncMock()
    monkeypatch.setattr(config, "SCOPED_SUBJECT_ARCHIVE_ENABLED", True)
    monkeypatch.setattr(evidence_loops.gates, "_ais_powerful_memory_enabled", AsyncMock(return_value=True))
    monkeypatch.setattr(evidence_loops, "run_with_character_prompt_locale", direct)
    monkeypatch.setattr("memory.subject_archive.asweep_scoped_subject_archive", subject)
    monkeypatch.setattr("memory.analytics.alabel_star_map_clusters", labels)
    now = datetime(2026, 12, 18, 16)

    async def probe():
        await evidence_loops._amaybe_sweep_subject_archive(_NAME, now)
        await evidence_loops._amaybe_refresh_star_map_labels(_NAME, now)

    await probe()
    await probe()
    assert subject.await_count == labels.await_count == 1
    routes._replace_locale_identity(_NAME)
    await probe()
    assert subject.await_count == labels.await_count == 2
    from memory.long_term_sync import advance_view_generation
    await asyncio.to_thread(advance_view_generation, archive_stack.view.parent)
    await probe()
    assert subject.await_count == labels.await_count == 3


@pytest.mark.asyncio
async def test_two_pending_writers_drain_before_dispose(archive_stack, monkeypatch):
    from app.memory_server import runtime

    gate = runtime.lifecycle_gate
    waiting = asyncio.Event()
    original_wait = gate.wait_for_periodic_writes
    dispose = Mock(return_value=(1, 1))
    monkeypatch.setattr(runtime, "_dispose_character_engines_across_generations", dispose)

    async def observe(name, deadline):
        waiting.set()
        return await original_wait(name, deadline)

    monkeypatch.setattr(gate, "wait_for_periodic_writes", observe)
    with gate.periodic_write(_NAME) as one:
        with gate.periodic_write(_NAME) as two:
            assert one and two
            request = asyncio.create_task(runtime.release_character_resources(
                _NAME, derived_task_claim_token="two-writers", derived_task_claim_generation=0,
            ))
            await asyncio.wait_for(waiting.wait(), 5)
        # Leaving the inner operation cannot signal completion of the outer one.
        assert not await original_wait(_NAME, asyncio.get_running_loop().time())
        dispose.assert_not_called()
    result = await asyncio.wait_for(request, 5)
    assert isinstance(result, dict) and result["status"] == "success"
    dispose.assert_called_once_with(_NAME)


@pytest.mark.asyncio
@pytest.mark.parametrize("timing", ["scan", "waiting_for_lock"])
async def test_restored_view_keeps_new_rows_whose_ids_were_reused(archive_stack, monkeypatch, timing):
    """Restoring a snapshot can change the view without republishing the name."""
    from app.memory_server import evidence_loops, routes
    from memory.long_term_sync import advance_view_generation

    engine, view = archive_stack.engine, archive_stack.view
    await engine.asave_reflections(_NAME, [_entry("old", 100_000)])
    identity = routes.published_character_identity(_NAME)
    started = asyncio.Event()
    lock = engine._get_alock(_NAME)
    original_archive = engine.aarchive_reflection
    original_read = engine._aload_reflections_full

    async def restore():
        await asyncio.to_thread(advance_view_generation, view.parent)
        await asyncio.to_thread(
            atomic_write_json, view, [_entry("fresh", 0), _entry("unrelated", 0, rid="r2")],
        )

    async def observe_archive(*args, **kwargs):
        started.set()
        return await original_archive(*args, **kwargs)

    async def replace_after_read(name):
        rows = await original_read(name)
        if timing == "scan" and not started.is_set():
            async with lock:
                await restore()
            started.set()
        return rows

    monkeypatch.setattr(engine, "_aload_reflections_full", replace_after_read)
    monkeypatch.setattr(engine, "aarchive_reflection", observe_archive)
    monkeypatch.setattr(evidence_loops, "_amaybe_refresh_star_map_labels", AsyncMock())
    monkeypatch.setattr(evidence_loops, "_amaybe_sweep_subject_archive", AsyncMock())
    if timing == "waiting_for_lock":
        async with lock:
            tick = asyncio.create_task(evidence_loops._run_archive_sweep_round())
            await asyncio.wait_for(started.wait(), 5)
            await restore()
        await tick
    else:
        await evidence_loops._run_archive_sweep_round()
    assert started.is_set()
    assert routes.published_character_identity(_NAME) == identity
    assert _labels(await _read_rows(view)) == ["fresh", "unrelated"]
    assert not await asyncio.to_thread(_read_shards, archive_stack.shards)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [
    "reflection_increment", "reflection_archive", "persona_increment",
    "persona_archive", "scoped_facts", "weak_facts",
])
async def test_snapshot_guard_runs_under_each_store_lock(tmp_path, kind):
    """A guard checked only by the caller would miss a swap while queued."""
    from datetime import datetime
    from memory.scopes import MemorySubject

    _, facts, persona, reflection, _, _ = _install(str(tmp_path))
    now = datetime.now()
    subject = MemorySubject.group_chat("qq", "123")
    lock, operation, args = {
        "reflection_increment": (reflection._get_alock, reflection.aincrement_sub_zero, ("r1", now)),
        "reflection_archive": (reflection._get_alock, reflection.aarchive_reflection, ("r1",)),
        "persona_increment": (persona._get_alock, persona.aincrement_sub_zero, ("master", "p1", now)),
        "persona_archive": (persona._get_alock, persona.aarchive_persona_entry, ("master", "p1")),
        "scoped_facts": (facts._get_persist_alock, facts.aarchive_subject_facts, (subject, now.isoformat(), now)),
        "weak_facts": (facts._get_persist_alock, facts.aarchive_stale_weak_facts, ()),
    }[kind]
    calls = []

    async def replaced():
        calls.append(lock(_NAME).locked())
        return False

    assert not await operation(_NAME, *args, view_current=replaced)
    assert calls == [True]
    assert not await asyncio.to_thread((tmp_path / _NAME).exists)
