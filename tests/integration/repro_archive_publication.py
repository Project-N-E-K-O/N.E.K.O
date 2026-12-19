"""Opt-in reproduction of a periodic archive crossing character publication.

Run explicitly as shown in docs/design/archive-publication-race.md. Only a
known, exactly reproduced stale write is marked xfail. Other failures escape.
"""

import asyncio
from collections import OrderedDict
import itertools
import json
from pathlib import Path
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tests.unit.test_evidence_archive import _install
from utils.file_utils import atomic_write_json


_NAME = "Synthetic"
_CUTS = ("sweep_read", "archive_read", "worker", "cancelled_worker", "before_append")
_REPLACEMENTS = ("same_process", "separate_process")
_PUBLICATIONS = ("hold", "retired", *_REPLACEMENTS)


def _entry(text, days, *, rid="r1"):
    return {
        "id": rid, "text": text, "entity": "master", "status": "confirmed",
        "source_fact_ids": [], "created_at": "2026-04-22T10:00:00",
        "feedback": None, "next_eligible_at": "2026-04-22T10:00:00",
        "sub_zero_days": days,
    }


def _read_rows(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _labels(rows):
    return [row["text"] for row in rows]


def _observed_failure(cut, publication):
    if cut == "cancelled_worker":
        return [], []
    if cut == "before_append" and publication in _REPLACEMENTS:
        return ["fresh", "unrelated"], ["old"]
    if cut == "sweep_read" and publication in _REPLACEMENTS:
        return ["unrelated"], ["fresh"]
    return [], ["old"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cut,publication",
    [("control", "unchanged"), ("control", "already_held"), *itertools.product(_CUTS, _PUBLICATIONS)],
)
async def test_archive_sweep_respects_publication(tmp_path, monkeypatch, cut, publication):
    """Exercise the real tick, admission gate, event journal, active view and shards."""
    from app.memory_server import evidence_loops, outbox_infra, review, routes, runtime
    from app.memory_server.loop_scheduler import BackgroundLoopScheduler
    from memory import archive_shards
    from memory.event_log import EVT_REFLECTION_STATE_CHANGED
    from utils import recent_file

    journal, _, _, engine, _, config = _install(str(tmp_path))
    config.aload_characters = AsyncMock(return_value={"猫娘": {_NAME: {}}})
    view = Path(engine._reflections_path(_NAME))
    shards = Path(engine._reflections_archive_dir(_NAME))
    recent = tmp_path / _NAME / "recent.json"
    for path in (view, shards, recent, Path(journal._events_path(_NAME))):
        assert path.resolve().is_relative_to(tmp_path.resolve())
    await engine.asave_reflections(_NAME, [_entry("old", 100_000)])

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
    monkeypatch.setattr(evidence_loops, "_amaybe_refresh_star_map_labels", AsyncMock())
    monkeypatch.setattr(evidence_loops, "_amaybe_sweep_subject_archive", AsyncMock())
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
    if cut == "before_append":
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
    tick = asyncio.create_task(scheduler.run_tick("archive_sweep"))
    try:
        if cut != "control":
            await asyncio.wait_for(started.wait(), 15)
            if cut == "cancelled_worker":
                tick.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(tick, 5)
                assert not worker_done.is_set()
            expected_snapshots = ["old"] if cut == "before_append" else []
            assert _labels(await archive_snapshots()) == expected_snapshots
            await release()
            if publication in _REPLACEMENTS:
                # Simulate Main's atomic publication, outside the old engine's
                # asyncio lock. The file generation advances only in Main.
                atomic_write_json(view, [_entry("fresh", 0), _entry("unrelated", 0, rid="r2")])
                if publication == "same_process":
                    recent_file.activate_recent_paths([recent])
                routes._replace_locale_identity(_NAME)
                await review.resume_character_derived_task_admission(_NAME, published_generation=1)
                identity = routes._locale_identity(_NAME)
                assert not review.is_character_publication_held(_NAME)
                assert review.is_character_periodic_write_admitted(_NAME)
                assert identity[0] is not old_identity[0]
                assert (identity[1] != old_identity[1]) == (publication == "same_process")
        before = _read_rows(view)
        previous = [] if cut == "before_append" else ["old"]
        assert _labels(before) == (["fresh", "unrelated"] if publication in _REPLACEMENTS else previous)
        if cut == "before_append":
            assert not any(_read_rows(path) for path in shards.glob("*.json"))
    finally:
        resume.set()
        release_worker.set()
        (result,) = await asyncio.gather(tick, return_exceptions=True)
        if worker_cut and started.is_set():
            await asyncio.wait_for(worker_done.wait(), 15)
    if cut != "cancelled_worker" and isinstance(result, BaseException):
        raise result

    active = _read_rows(view)
    archived = [entry for path in shards.glob("*.json") for entry in _read_rows(path)]
    snapshots = await archive_snapshots()
    actual = _labels(active), _labels(archived)
    if publication == "unchanged":
        assert actual == ([], ["old"])
        assert _labels(snapshots) == ["old"]
        return
    if publication == "already_held":
        assert reads == 0
    if cut != "control" and actual == _observed_failure(cut, publication):
        assert _labels(snapshots) == (["old"] if cut == "cancelled_worker" else _labels(archived))
        pytest.xfail(f"stale archive at {cut}/{publication}: active, archived = {actual}")
    assert active == before
    assert archived == []
    assert _labels(snapshots) == (["old"] if cut == "before_append" else [])
