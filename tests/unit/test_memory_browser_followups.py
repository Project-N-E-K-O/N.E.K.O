# -*- coding: utf-8 -*-
"""Follow-ups to the Memory Browser (PR #3918).

Covers: the Star Map background naming gate and failure cooldown, the
marker pairs around the memory blocks of three browser prompts, text
rewrite replay that writes lost rewrites back instead of pausing, snapshot
restore journaled as one event (replay, full-replay start, compaction),
and compressed vector-free snapshots with separate automatic quotas.
"""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import os
import re
from contextlib import nullcontext
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

NAME = "跟进猫"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"))


def _read_json(path: Path):
    return json.loads(path.read_bytes().decode("utf-8"))


def _cm(root: Path):
    cm = MagicMock()
    cm.memory_dir = str(root)
    cm.load_root_state.return_value = {"mode": "normal"}
    return cm


def _event_log(root: Path):
    from memory.event_log import EventLog

    cm = _cm(root)
    with patch("memory.event_log.get_config_manager", return_value=cm):
        log = EventLog()
    log._config_manager = cm
    return log


def _journal(root: Path) -> list[dict]:
    path = root / NAME / "events.ndjson"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# ── ① Star Map naming ────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("powerful", [False, True])
async def test_star_map_background_refresh_runs_only_with_powerful_memory(monkeypatch, powerful):
    from app.memory_server import evidence_loops as loops

    label = AsyncMock(return_value={"skipped": True, "labels": {}})
    monkeypatch.setattr(loops.gates, "_ais_powerful_memory_enabled", AsyncMock(return_value=powerful))
    monkeypatch.setattr("memory.analytics.alabel_star_map_clusters", label)

    async def _direct(name, op, *args):
        return await op(*args)

    monkeypatch.setattr(loops, "run_with_character_prompt_locale", _direct)
    loops._star_map_label_last_probe.pop(NAME, None)
    try:
        await loops._amaybe_refresh_star_map_labels(NAME, datetime(2026, 11, 22, 12, 0))
    finally:
        loops._star_map_label_last_probe.pop(NAME, None)
    assert label.await_count == (1 if powerful else 0)


@pytest.mark.asyncio
async def test_star_map_label_failure_cools_down_like_success(tmp_path):
    from memory.analytics import star_map

    cm = MagicMock()
    cm.memory_dir = str(tmp_path)
    char_dir = tmp_path / NAME
    char_dir.mkdir()
    ready = {
        "ready": True,
        "clusters": [{"id": 0, "samples": ["morning coffee"]}],
        "points": [{"uid": "fact:master:f1", "cluster_id": 0}, {"uid": "fact:master:f2", "cluster_id": -1}],
        "corpus_hash": "h1",
    }
    t0 = datetime(2026, 11, 1, 9, 0)
    request = AsyncMock(side_effect=RuntimeError("upstream 400"))
    with patch.object(star_map, "abuild_star_map", AsyncMock(return_value=ready)), \
            patch.object(star_map, "assert_cloudsave_writable"), \
            patch.object(star_map, "_arequest_cluster_labels", request):
        with pytest.raises(RuntimeError):
            await star_map.alabel_star_map_clusters(NAME, config_manager=cm, language="en", force=False, now=t0)
        cache = _read_json(char_dir / "star_map_clusters_cache.json")
        assert cache["last_failed_at"] == t0.isoformat()

        # Background retries the next day are skipped without a model call.
        res = await star_map.alabel_star_map_clusters(
            NAME, config_manager=cm, language="en", force=False, now=t0 + timedelta(days=1),
        )
        assert res["skipped"] and res["reason"] == "failure_cooldown"
        assert request.await_count == 1

        # The manual button ignores the cooldown.
        with pytest.raises(RuntimeError):
            await star_map.alabel_star_map_clusters(
                NAME, config_manager=cm, language="en", force=True, now=t0 + timedelta(days=1),
            )
        assert request.await_count == 2

        # A week after the last failure the background may try again; success clears the mark.
        request.side_effect = None
        request.return_value = {"0": {"label": "Coffee", "motif": "cat-teacup"}}
        res = await star_map.alabel_star_map_clusters(
            NAME, config_manager=cm, language="en", force=False, now=t0 + timedelta(days=9),
        )
        assert res["skipped"] is False and res["labels"] == {"0": "Coffee"}
        cache = _read_json(char_dir / "star_map_clusters_cache.json")
        assert "last_failed_at" not in cache and cache["labels"] == {"0": "Coffee"}
        assert cache["clusters"] == [
            {
                "label": "Coffee", "motif": "cat-teacup",
                "member_uids": ["fact:master:f1"], "scoped_uids": [],
            },
        ]


_OPEN = re.compile(r"^======(以下为[^=\n]*)======$", re.M)
_CLOSE = re.compile(r"^======(以上为[^=\n]*)======$", re.M)


@pytest.mark.parametrize("table_name,placeholders", [
    ("IMPRINT_NOTE_PROMPT", ["{MEMORY_DIGEST}"]),
    ("STAR_MAP_CLUSTER_LABEL_PROMPT", ["{CLUSTERS}", "{MOTIFS}"]),
    ("DEEP_CONFLICT_CHECK_PROMPT", ["{PAIRS}"]),
])
def test_browser_prompts_wrap_memory_blocks(table_name, placeholders):
    from config.prompts import prompts_memory

    table = getattr(prompts_memory, table_name)
    assert set(table) == {"zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"}
    for lang, text in table.items():
        opens, closes = _OPEN.findall(text), _CLOSE.findall(text)
        assert len(opens) == len(closes) == len(placeholders), (table_name, lang)
        assert text.count("======") == 4 * len(placeholders), (table_name, lang)
        for body in (*opens, *closes):
            assert not re.search(r"[:：—]", body), (table_name, lang, body)
            assert not body.startswith(("以下为=", "以上为=")), (table_name, lang)
        assert [body[3:] for body in opens] == [body[3:] for body in closes], (table_name, lang)
        blocks = [
            text[start.end():end.start()].strip()
            for start, end in zip(_OPEN.finditer(text), _CLOSE.finditer(text), strict=True)
        ]
        assert blocks == placeholders, (table_name, lang)


# ── ② Text rewrite replay ────────────────────────────────────────────


def _persona_manager(root: Path, event_log=None):
    from memory.persona import PersonaManager

    cm = _cm(root)
    with patch("memory.persona.manager.get_config_manager", return_value=cm):
        pm = PersonaManager(event_log=event_log)
    pm._config_manager = cm
    return pm


def _reflection_engine(root: Path, pm, event_log=None):
    from memory.facts import FactStore
    from memory.reflection import ReflectionEngine

    cm = _cm(root)
    with patch("memory.facts.get_config_manager", return_value=cm), \
            patch("memory.reflection.manager.get_config_manager", return_value=cm):
        fs = FactStore()
        fs._config_manager = cm
        eng = ReflectionEngine(fs, pm, event_log=event_log)
    eng._config_manager = cm
    return eng


def _seed_persona(root: Path, text: str, **extra) -> Path:
    path = root / NAME / "persona.json"
    _write_json(path, {"master": {"facts": [{"id": "p1", "text": text, "source": "manual", **extra}]}})
    return path


def _rewrite_payload(old: str, new: str, **extra) -> dict:
    return {
        "entity_key": "master",
        "entry_id": "p1",
        "rewrite_text_sha256": _sha(new),
        "rewrite_text": new,
        "previous_text_sha256": _sha(old),
        **extra,
    }


def test_persona_rewrite_replay_normal_path_only_applies_snapshot_fields(tmp_path):
    from memory.evidence_handlers import make_persona_entry_handler

    path = _seed_persona(tmp_path, "new words")
    pm = _persona_manager(tmp_path)
    handler = make_persona_entry_handler(pm)
    assert handler(NAME, _rewrite_payload("old words", "new words", reinforcement=2.0)) is True
    entry = _read_json(path)["master"]["facts"][0]
    assert entry["text"] == "new words" and entry["reinforcement"] == 2.0
    assert "version_history" not in entry


def test_persona_rewrite_replay_writes_back_a_lost_edit(tmp_path):
    from memory.evidence_handlers import make_persona_entry_handler

    path = _seed_persona(
        tmp_path, "old words",
        embedding="AAAA", embedding_text_sha256=_sha("old words"), embedding_model_id="m-8d-int8",
        token_count=3,
    )
    pm = _persona_manager(tmp_path)
    handler = make_persona_entry_handler(pm)
    payload = _rewrite_payload(
        "old words", "new words", history_reason="manual_edit", replaced_at="2026-11-22T10:00:00",
    )
    assert handler(NAME, payload) is True
    entry = _read_json(path)["master"]["facts"][0]
    assert entry["text"] == "new words"
    assert entry["version_history"] == [
        {"text": "old words", "replaced_at": "2026-11-22T10:00:00", "reason": "manual_edit"},
    ]
    assert entry["embedding"] is None and entry["embedding_text_sha256"] is None
    assert entry["token_count"] is None
    assert pm._personas[NAME]["master"]["facts"][0]["text"] == "new words"
    # Idempotent: the second replay sees the new text and does nothing more.
    assert handler(NAME, payload) is False
    assert len(_read_json(path)["master"]["facts"][0]["version_history"]) == 1


def test_persona_rewrite_replay_skips_a_later_rewrite(tmp_path):
    from memory.evidence_handlers import make_persona_entry_handler

    path = _seed_persona(tmp_path, "the user's third wording")
    before = path.read_bytes()
    handler = make_persona_entry_handler(_persona_manager(tmp_path))
    assert handler(NAME, _rewrite_payload("old words", "new words", reinforcement=9.0)) is False
    assert path.read_bytes() == before


def test_persona_rewrite_chain_back_to_old_text_is_not_replayed(tmp_path):
    """A -> B -> A: both rewrites landed; replaying either adds no history row."""
    from memory.evidence_handlers import make_persona_entry_handler

    history = [
        {"text": "A", "replaced_at": "t1", "reason": "manual_edit"},
        {"text": "B", "replaced_at": "t2", "reason": "manual_edit"},
    ]
    path = _seed_persona(tmp_path, "A", version_history=history)
    before = path.read_bytes()
    handler = make_persona_entry_handler(_persona_manager(tmp_path))
    first = _rewrite_payload("A", "B", history_reason="manual_edit", replaced_at="t1")
    second = _rewrite_payload("B", "A", history_reason="manual_edit", replaced_at="t2")
    assert handler(NAME, first) is False
    assert handler(NAME, second) is False
    assert path.read_bytes() == before

    # History trimmed past the old row (cap 5): the never-trimmed revision still says
    # this save (or a later one) landed, so replay keeps the current text.
    path = _seed_persona(tmp_path, "A", version_history=[], text_revision=7)
    before = path.read_bytes()
    stamped = _rewrite_payload(
        "A", "B", history_reason="manual_edit", replaced_at="2026-11-22T10:01:00",
        text_revision=1,
    )
    assert handler(NAME, stamped) is False
    assert path.read_bytes() == before

    # Lost save: the revision is below the event's, so the rewrite comes back with it.
    path = _seed_persona(tmp_path, "A")
    assert handler(NAME, stamped) is True
    entry = _read_json(path)["master"]["facts"][0]
    assert entry["text"] == "B" and entry["text_revision"] == 1

    # Promotion merge: its reflection id already in merged_from_ids means it landed.
    path = _seed_persona(tmp_path, "A", merged_from_ids=["ref_1"])
    before = path.read_bytes()
    assert handler(NAME, _rewrite_payload("A", "merged", merged_from_ids=["ref_1"])) is False
    assert path.read_bytes() == before


def test_persona_rewrite_replay_skips_an_old_event_without_text(tmp_path):
    from memory.evidence_handlers import make_persona_entry_handler

    path = _seed_persona(tmp_path, "old words")
    before = path.read_bytes()
    handler = make_persona_entry_handler(_persona_manager(tmp_path))
    payload = {"entity_key": "master", "entry_id": "p1", "rewrite_text_sha256": _sha("new words")}
    assert handler(NAME, payload) is False
    assert path.read_bytes() == before


@pytest.mark.asyncio
async def test_persona_edit_lost_in_a_crash_comes_back_on_replay(tmp_path):
    """End to end: the writer's payload is enough for replay to repair the view."""
    from memory.event_log import Reconciler
    from memory.evidence_handlers import register_evidence_handlers

    log = _event_log(tmp_path)
    path = _seed_persona(tmp_path, "old words")
    pm = _persona_manager(tmp_path, log)
    with patch("memory.persona.persistence.assert_cloudsave_writable"),             patch("memory.persona.facts.assert_cloudsave_writable"):
        before = path.read_bytes()
        await pm.aedit_persona_entry(NAME, "master", "p1", "new words")
        assert _read_json(path)["master"]["facts"][0]["text"] == "new words"
        # Simulate the save never landing: old view on disk, sentinel not advanced.
        path.write_bytes(before)
        (tmp_path / NAME / "events_applied.json").unlink()
        pm._personas.pop(NAME, None)

    reconciler = Reconciler(log)
    eng = _reflection_engine(tmp_path, pm, log)
    register_evidence_handlers(reconciler, pm, eng)
    await reconciler.areconcile(NAME)
    entry = _read_json(path)["master"]["facts"][0]
    assert entry["text"] == "new words"
    assert entry["version_history"][-1]["text"] == "old words"
    assert entry["version_history"][-1]["reason"] == "manual_edit"
    assert log.read_sentinel(NAME) == _journal(tmp_path)[-1]["event_id"]


def _seed_reflections(root: Path, rows: list[dict]) -> Path:
    path = root / NAME / "reflections.json"
    _write_json(path, rows)
    return path


def test_reflection_confirm_replay_writes_back_lost_edit_and_skips_later_one(tmp_path):
    from memory.evidence_handlers import make_reflection_state_changed_handler

    pm = _persona_manager(tmp_path)
    eng = _reflection_engine(tmp_path, pm)
    handler = make_reflection_state_changed_handler(eng)
    payload = {
        "reflection_id": "r1", "from": "pending", "to": "confirmed",
        "rewrite_text_sha256": _sha("edited"), "rewrite_text": "edited",
        "previous_text_sha256": _sha("draft"),
        "rewrite_updated_at": "2026-11-01T11:20:13.200000",
    }

    path = _seed_reflections(tmp_path, [{
        "id": "r1", "text": "draft", "status": "pending",
        "embedding": "AAAA", "embedding_model": "legacy",
    }])
    assert handler(NAME, payload) is True
    assert _read_json(path)[0]['updated_at'] == payload['rewrite_updated_at']
    row = _read_json(path)[0]
    assert row["text"] == "edited" and row["status"] == "confirmed"
    assert row["embedding"] is None and "embedding_model" not in row

    path = _seed_reflections(tmp_path, [{"id": "r1", "text": "rewritten later", "status": "pending"}])
    before = path.read_bytes()
    assert handler(NAME, payload) is False
    assert path.read_bytes() == before

    # Confirmed with the edit, then edited straight back (no event): the save
    # landed (confirmed_at matches), so the old text is a later change.
    landed = {**payload, "ts": "2026-11-22T10:00:00"}
    path = _seed_reflections(tmp_path, [{
        "id": "r1", "text": "draft", "status": "confirmed", "confirmed_at": "2026-11-22T10:00:00",
    }])
    before = path.read_bytes()
    assert handler(NAME, landed) is False
    assert path.read_bytes() == before


def test_reflection_merge_archive_replay_three_states(tmp_path):
    from memory.evidence_handlers import make_reflection_archive_handler

    pm = _persona_manager(tmp_path)
    eng = _reflection_engine(tmp_path, pm)
    handler = make_reflection_archive_handler(eng)
    payload = {
        "reflection_id": "r_drop", "to": "archived",
        "merged_keep_id": "r_keep",
        "merged_keep_text_sha256": _sha("merged"),
        "merged_keep_text": "merged",
        "merged_keep_previous_text_sha256": _sha("keep before"),
    }

    # Crash: survivor still holds its old text -> merged text written back, drop archived.
    path = _seed_reflections(tmp_path, [
        {"id": "r_keep", "text": "keep before", "embedding": "AAAA"},
        {"id": "r_drop", "text": "drop"},
    ])
    assert handler(NAME, payload) is True
    rows = _read_json(path)
    assert [r["id"] for r in rows] == ["r_keep"]
    assert rows[0]["text"] == "merged" and rows[0]["embedding"] is None

    # Crash in a merge that kept the survivor's wording: drop is still archived.
    same = {
        **payload, "merged_keep_text": "keep before",
        "merged_keep_text_sha256": _sha("keep before"),
        "merged_keep_previous_text_sha256": _sha("keep before"),
        "from": "pending", "entry_snapshot": {"id": "r_drop", "text": "drop"},
    }
    path = _seed_reflections(tmp_path, [
        {"id": "r_keep", "text": "keep before"},
        {"id": "r_drop", "text": "drop"},
    ])
    assert handler(NAME, same) is True
    assert _read_json(path) == [{"id": "r_keep", "text": "keep before"}]

    # Merge landed (drop gone) and the survivor was edited afterwards: survivor untouched.
    path = _seed_reflections(tmp_path, [{"id": "r_keep", "text": "edited afterwards"}])
    before = path.read_bytes()
    assert handler(NAME, payload) is False
    assert path.read_bytes() == before

    # Merge never landed and the user then changed either row: skipped whole.
    for rows in (
        [{"id": "r_keep", "text": "edited afterwards"}, {"id": "r_drop", "text": "drop"}],
        [{"id": "r_keep", "text": "merged"}, {"id": "r_drop", "text": "drop"}],
        [{"id": "r_keep", "text": "keep before"}, {"id": "r_drop", "text": "drop, edited"}],
        [{"id": "r_keep", "text": "keep before"}, {"id": "r_drop", "text": "drop", "status": "confirmed"}],
        [{"id": "r_keep", "text": "keep before", "status": "confirmed"}, {"id": "r_drop", "text": "drop"}],
        [{"id": "r_keep", "text": "keep before"}, {"id": "r_drop", "text": "drop", "reinforcement": 2.0}],
    ):
        path = _seed_reflections(tmp_path, rows)
        before = path.read_bytes()
        full = {
            **payload, "from": "pending", "merged_keep_status": "pending",
            "entry_snapshot": {"id": "r_drop", "text": "drop", "reinforcement": 1.0},
        }
        assert handler(NAME, full) is False
        assert path.read_bytes() == before

    # Older event without the merged text: skipped whole, nothing archived.
    old_payload = {k: v for k, v in payload.items() if k in (
        "reflection_id", "to", "merged_keep_id", "merged_keep_text_sha256")}
    path = _seed_reflections(tmp_path, [
        {"id": "r_keep", "text": "keep before"},
        {"id": "r_drop", "text": "drop"},
    ])
    before = path.read_bytes()
    assert handler(NAME, old_payload) is False
    assert path.read_bytes() == before


# ── ③ / ④ Snapshots ──────────────────────────────────────────────────


class _Facts:
    def __init__(self):
        import threading
        self._facts = {NAME: [{"stale": True}]}
        self._alock = asyncio.Lock()
        self._tlock = threading.Lock()

    def _get_persist_alock(self, _n):
        return self._alock

    def _get_lock(self, _n):
        return self._tlock


class _Persona:
    def __init__(self):
        self._personas = {NAME: {"stale": True}}
        self._lock = asyncio.Lock()

    def _get_alock(self, _n):
        return self._lock


_VEC = "AAAAAAAAAAA="


def _seed_memory(root: Path, persona_text: str, fact_text: str) -> Path:
    char_dir = root / NAME
    _write_json(char_dir / "persona.json", {"master": {"facts": [{
        "id": "p1", "text": persona_text,
        "embedding": _VEC, "embedding_text_sha256": _sha(persona_text), "embedding_model_id": "m-4d-int8",
    }]}})
    _write_json(char_dir / "facts.json", [{
        "id": "f1", "text": fact_text,
        "embedding": _VEC, "embedding_text_sha256": _sha(fact_text), "embedding_model_id": "m-4d-int8",
    }])
    return char_dir


async def _snapshot(root: Path, **kwargs):
    from memory.analytics.snapshots import acreate_snapshot

    with patch("memory.analytics.snapshots.assert_cloudsave_writable"):
        return await acreate_snapshot(NAME, config_manager=_cm(root), memory_dir=root, **kwargs)


async def _delete_snapshot(root: Path, snapshot_id: str, *, event_log=None):
    from memory.analytics.snapshots import adelete_snapshot

    with patch("memory.analytics.snapshots.assert_cloudsave_writable"):
        return await adelete_snapshot(
            NAME, snapshot_id, config_manager=_cm(root),
            event_log=event_log or _event_log(root),
            views_lock=lambda _name: nullcontext(),
        )


async def _restore(root: Path, snapshot_id: str, *, event_log=None, **kwargs):
    from memory.analytics.snapshots import arestore_snapshot

    with patch("memory.analytics.snapshots.assert_cloudsave_writable"):
        return await arestore_snapshot(
            NAME, snapshot_id, config_manager=_cm(root), memory_dir=root,
            persona_manager=kwargs.pop("persona_manager", None) or _Persona(),
            fact_store=_Facts(), event_log=event_log,
            directives_manager=MagicMock(spec=[]), **kwargs,
        )


@pytest.mark.asyncio
async def test_snapshot_is_compressed_and_vector_free(tmp_path):
    char_dir = _seed_memory(tmp_path, "likes jazz", "drinks oolong")
    meta = await _snapshot(tmp_path, label="before")
    snap_dir = char_dir / "browser_snapshots" / meta["snapshot_id"]
    assert meta["format"] == 2 and sorted(meta["files"]) == ["facts.json", "persona.json"]
    assert not (snap_dir / "persona.json").exists()
    stored = json.loads(gzip.decompress((snap_dir / "persona.json.gz").read_bytes()))
    entry = stored["master"]["facts"][0]
    assert entry["text"] == "likes jazz"
    assert entry["embedding"] is None and entry["embedding_text_sha256"] is None
    assert _VEC not in gzip.decompress((snap_dir / "facts.json.gz").read_bytes()).decode("utf-8")


@pytest.mark.asyncio
async def test_restore_takes_vectors_back_only_for_unchanged_text(tmp_path):
    char_dir = _seed_memory(tmp_path, "likes jazz", "drinks oolong")
    meta = await _snapshot(tmp_path)
    # Live persona keeps its text (and vector); live fact is reworded.
    facts = _read_json(char_dir / "facts.json")
    facts[0].update(text="drinks coffee", embedding_text_sha256=_sha("drinks coffee"))
    _write_json(char_dir / "facts.json", facts)

    res = await _restore(tmp_path, meta["snapshot_id"])
    assert set(res["restored_files"]) == {"persona.json", "facts.json"}
    persona = _read_json(char_dir / "persona.json")["master"]["facts"][0]
    assert persona["embedding"] == _VEC and persona["embedding_text_sha256"] == _sha("likes jazz")
    fact = _read_json(char_dir / "facts.json")[0]
    assert fact["text"] == "drinks oolong"
    assert fact["embedding"] is None and fact["embedding_model_id"] is None


@pytest.mark.asyncio
async def test_legacy_plain_snapshot_still_lists_and_restores(tmp_path):
    from memory.analytics.snapshots import alist_snapshots

    char_dir = _seed_memory(tmp_path, "now", "now fact")
    legacy = char_dir / "browser_snapshots" / "snap_20260101_000000_abcdef"
    _write_json(legacy / "persona.json", {"master": {"facts": [{
        "id": "p1", "text": "legacy", "embedding": _VEC, "embedding_text_sha256": _sha("legacy"),
    }]}})
    _write_json(legacy / "meta.json", {
        "snapshot_id": legacy.name, "label": "old", "reason": "manual",
        "created_at": "2026-01-01T00:00:00", "files": ["persona.json"], "stats": {},
    })
    listed = await alist_snapshots(NAME, memory_dir=tmp_path)
    assert [s["snapshot_id"] for s in listed] == [legacy.name]
    await _restore(tmp_path, legacy.name)
    persona = _read_json(char_dir / "persona.json")["master"]["facts"][0]
    assert persona["text"] == "legacy" and persona["embedding"] == _VEC
    assert not (char_dir / "facts.json").exists()


@pytest.mark.asyncio
async def test_auto_snapshots_have_their_own_quota_and_merges_share_one(tmp_path):
    from memory.analytics.snapshots import alist_snapshots

    char_dir = _seed_memory(tmp_path, "a", "b")
    manual = [await _snapshot(tmp_path, label=f"m{i}") for i in range(4)]
    first = await _snapshot(tmp_path, reason="pre_merge")
    again = await _snapshot(tmp_path, reason="pre_merge")
    assert again["snapshot_id"] == first["snapshot_id"]

    # Age the shared backup past the reuse window: the next merge takes a new one.
    meta_path = char_dir / "browser_snapshots" / first["snapshot_id"] / "meta.json"
    meta = _read_json(meta_path)
    meta["created_at"] = (datetime.now() - timedelta(minutes=11)).isoformat()
    _write_json(meta_path, meta)
    later = await _snapshot(tmp_path, reason="pre_merge")
    assert later["snapshot_id"] != first["snapshot_id"]

    for _ in range(3):
        await _snapshot(tmp_path, reason="pre_restore")
    listed = await alist_snapshots(NAME, memory_dir=tmp_path)
    autos = [s for s in listed if s["reason"] in ("pre_merge", "pre_restore")]
    manuals = [s for s in listed if s["reason"] == "manual"]
    assert len(autos) == 3
    assert {s["snapshot_id"] for s in manuals} == {m["snapshot_id"] for m in manual}


@pytest.mark.asyncio
async def test_pre_sync_delete_snapshot_has_its_own_quota_and_reuses_only_when_live_files_match(tmp_path):
    import config
    from memory.analytics.snapshots import alist_snapshots

    char_dir = _seed_memory(tmp_path, "likes jazz", "drinks oolong")
    manual = [await _snapshot(tmp_path, label=f"m{i}") for i in range(4)]

    first = await _snapshot(tmp_path, reason="pre_sync_delete")
    same_state = await _snapshot(tmp_path, reason="pre_sync_delete")
    assert same_state["snapshot_id"] == first["snapshot_id"]

    # Any change on disk must produce a fresh pre_sync_delete snapshot even within the reuse window.
    facts = _read_json(char_dir / "facts.json")
    facts.append({"id": "f2", "entity": "master", "text": "reads sci-fi"})
    _write_json(char_dir / "facts.json", facts)
    changed_state = await _snapshot(tmp_path, reason="pre_sync_delete")
    assert changed_state["snapshot_id"] != first["snapshot_id"]

    # Neither bucket may roll out what the others hold.
    restores = [await _snapshot(tmp_path, reason="pre_restore") for _ in range(config.MEMORY_BROWSER_AUTO_SNAPSHOT_MAX_KEEP)]
    listed = await alist_snapshots(NAME, memory_dir=tmp_path)
    assert {s["snapshot_id"] for s in listed if s["reason"] == "pre_sync_delete"} == {
        first["snapshot_id"], changed_state["snapshot_id"],
    }
    for index in range(config.MEMORY_BROWSER_SYNC_SNAPSHOT_MAX_KEEP):
        facts.append({"id": f"extra{index}", "entity": "master", "text": f"extra {index}"})
        _write_json(char_dir / "facts.json", facts)
        await _snapshot(tmp_path, reason="pre_sync_delete")
    listed = await alist_snapshots(NAME, memory_dir=tmp_path)
    syncs = {s["snapshot_id"] for s in listed if s["reason"] == "pre_sync_delete"}
    assert len(syncs) == config.MEMORY_BROWSER_SYNC_SNAPSHOT_MAX_KEEP
    assert first["snapshot_id"] not in syncs
    assert {s["snapshot_id"] for s in listed if s["reason"] == "pre_restore"} == {r["snapshot_id"] for r in restores}
    assert {s["snapshot_id"] for s in listed if s["reason"] == "manual"} == {m["snapshot_id"] for m in manual}


def test_small_sync_deletions_share_the_backup_that_already_holds_them(tmp_path):
    from memory.analytics.snapshots import create_snapshot_sync, list_snapshots

    char_dir = _seed_memory(tmp_path, "likes jazz", "drinks oolong")
    rows = [{"id": f"f{index}", "entity": "master", "text": f"fact {index}"} for index in range(6)]
    _write_json(char_dir / "facts.json", rows)

    def before_deleting(*gone):
        entries = [("fact", row["entity"], row["id"], row["text"]) for row in gone]
        return create_snapshot_sync(NAME, reason="pre_sync_delete", memory_dir=tmp_path, reuse_if_holds=entries)

    large = before_deleting()
    # Deleted one at a time afterwards: the first backup still holds every one of them.
    for index in range(4):
        rows = rows[1:]
        _write_json(char_dir / "facts.json", rows)
        assert before_deleting(rows[0])["snapshot_id"] == large["snapshot_id"]
    # A fact learned since is in no earlier backup, even when another entry there
    # reads the same: restoring that one would not bring this one back.
    rows.append({"id": "late", "entity": "master", "text": "fact 0"})
    _write_json(char_dir / "facts.json", rows)
    assert before_deleting(rows[-1])["snapshot_id"] != large["snapshot_id"]

    # An old backup is no longer shared, even though it holds the entry.
    for snap in list_snapshots(NAME, memory_dir=tmp_path):
        meta_path = char_dir / "browser_snapshots" / snap["snapshot_id"] / "meta.json"
        meta = _read_json(meta_path)
        # Shifted, not stamped anew: the order of the two must not change.
        meta["created_at"] = (datetime.fromisoformat(meta["created_at"]) - timedelta(hours=25)).isoformat()
        _write_json(meta_path, meta)
    known = {snap["snapshot_id"] for snap in list_snapshots(NAME, memory_dir=tmp_path)}
    # Unless nothing changed since: a write that keeps failing for days takes no second slot.
    assert before_deleting(rows[0])["snapshot_id"] in known
    _write_json(char_dir / "facts.json", rows[:1])
    assert before_deleting(rows[0])["snapshot_id"] not in known


def test_entries_without_an_id_share_a_backup_too(tmp_path):
    from memory.analytics.snapshots import create_snapshot_sync
    from memory.long_term_sync import _entry_id

    char_dir = _seed_memory(tmp_path, "likes jazz", "drinks oolong")
    rows = [{"entity": "master", "text": f"legacy {index}"} for index in range(3)]
    _write_json(char_dir / "facts.json", rows)
    _write_json(char_dir / "persona.json", {"master": {"facts": ["legacy trait"]}})
    first = create_snapshot_sync(NAME, reason="pre_sync_delete", memory_dir=tmp_path)

    _write_json(char_dir / "facts.json", rows[1:])
    entries = [("fact", "master", _entry_id("master", rows[1]), "legacy 1"),
               ("persona", "master", _entry_id("master", {"text": "legacy trait"}), "legacy trait")]
    again = create_snapshot_sync(NAME, reason="pre_sync_delete", memory_dir=tmp_path, reuse_if_holds=entries)
    assert again["snapshot_id"] == first["snapshot_id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("requested,used", [
    ("manual", "manual"), ("pre_merge", "pre_merge"), ("pre_sync_delete", "manual"),
])
async def test_a_browser_request_cannot_take_a_sync_slot(monkeypatch, requested, used):
    from app.memory_server import browser_routes

    create = AsyncMock(return_value={"snapshot_id": "snap_x"})
    monkeypatch.setattr("memory.analytics.acreate_snapshot", create)
    body = browser_routes._BrowserSnapshotCreateRequest(label="mine", reason=requested)
    assert (await browser_routes.browser_create_snapshot(NAME, body))["success"] is True
    assert create.await_args.kwargs["reason"] == used


def test_sync_rollout_keeps_what_an_unfinished_restore_still_needs(tmp_path):
    import config
    from memory.analytics.snapshots import create_snapshot_sync, list_snapshots
    from memory.event_log import EVT_MEMORY_SNAPSHOT_RESTORED

    char_dir = _seed_memory(tmp_path, "likes jazz", "drinks oolong")

    def back_up(text):
        _write_json(char_dir / "facts.json", [{"id": "f", "entity": "master", "text": text}])
        return create_snapshot_sync(NAME, reason="pre_sync_delete", memory_dir=tmp_path)["snapshot_id"]

    def kept():
        return {snap["snapshot_id"] for snap in list_snapshots(NAME, memory_dir=tmp_path)}

    source = back_up("restore source")
    log = _event_log(tmp_path)
    restore = log.append(NAME, EVT_MEMORY_SNAPSHOT_RESTORED, {
        "snapshot_id": source, "pre_restore_snapshot_id": "snap_before_restore"})
    # A later write can move the sentinel past a restore that never finished.
    log.advance_sentinel(NAME, restore)
    assert log.read_since(NAME, log.read_sentinel(NAME)) == []
    for index in range(config.MEMORY_BROWSER_SYNC_SNAPSHOT_MAX_KEEP):
        back_up(f"state {index}")
    assert source in kept()

    # Settled restores need nothing any more, so the next rollout may take it.
    _write_json(char_dir / "browser_snapshots" / "completed_restores.json", ["snap_before_restore"])
    back_up("after the restore finished")
    assert source not in kept()
    assert len(kept()) == config.MEMORY_BROWSER_SYNC_SNAPSHOT_MAX_KEEP


def test_a_new_backup_survives_its_own_rollout_after_the_clock_is_set_back(tmp_path):
    import config
    from memory.analytics.snapshots import create_snapshot_sync, list_snapshots

    char_dir = _seed_memory(tmp_path, "likes jazz", "drinks oolong")

    def back_up(text):
        _write_json(char_dir / "facts.json", [{"id": "f", "entity": "master", "text": text}])
        return create_snapshot_sync(NAME, reason="pre_sync_delete", memory_dir=tmp_path)["snapshot_id"]

    earlier = [back_up(f"state {index}") for index in range(config.MEMORY_BROWSER_SYNC_SNAPSHOT_MAX_KEEP)]
    for index, snapshot_id in enumerate(earlier):
        meta_path = char_dir / "browser_snapshots" / snapshot_id / "meta.json"
        meta = _read_json(meta_path)
        meta["created_at"] = (datetime.now() + timedelta(hours=1, minutes=index)).isoformat()
        _write_json(meta_path, meta)
    latest = back_up("after the clock moved back")
    kept = {snap["snapshot_id"] for snap in list_snapshots(NAME, memory_dir=tmp_path)}
    assert kept == {latest, *earlier[1:]}


def test_backups_of_deletions_that_never_happened_cost_no_older_one(tmp_path):
    import config
    from memory.analytics.snapshots import create_snapshot_sync, finish_sync_delete_rollout, list_snapshots

    char_dir = _seed_memory(tmp_path, "likes jazz", "drinks oolong")
    grant = ["d" * 32, 3]

    def back_up(text, base):
        _write_json(char_dir / "facts.json", [{"id": "f", "entity": "master", "text": text}])
        return create_snapshot_sync(
            NAME, reason="pre_sync_delete", memory_dir=tmp_path, defer_rollout=True,
            sync_for={"grant": grant, "base": base})["snapshot_id"]

    def kept():
        return {snap["snapshot_id"] for snap in list_snapshots(NAME, memory_dir=tmp_path)}

    limit = config.MEMORY_BROWSER_SYNC_SNAPSHOT_MAX_KEEP
    # Applied one after the other, each on the base the one before left.
    used = []
    for revision in range(1, limit + 1):
        used.append(back_up(f"state {revision}", [revision, revision * 10]))
        if revision < limit:
            finish_sync_delete_rollout(NAME, used[-1], memory_dir=tmp_path)
    # The last one was applied too, but the process stopped before its backup was settled.
    base = [limit + 1, (limit + 1) * 10]
    # Given up three times in a row, with edits in between: the base never moved.
    for text in ("edited", "edited again", "and again"):
        pending = back_up(text, base)
        assert kept() == {*used, pending}
    # The deletion went through: only now does the oldest one make room.
    finish_sync_delete_rollout(NAME, pending, memory_dir=tmp_path)
    assert kept() == {*used[1:], pending}

    # The server lost its history and numbers from the start, or even comes back to the same base.
    for base_after in ([1, 990], base):
        latest = back_up(f"after {base_after}", base_after)
        assert {*used[2:], pending, latest} <= kept()
        finish_sync_delete_rollout(NAME, latest, memory_dir=tmp_path)


def test_sharing_an_older_backup_also_clears_a_deletion_that_never_happened(tmp_path):
    import config
    from memory.analytics.snapshots import create_snapshot_sync, finish_sync_delete_rollout, list_snapshots

    char_dir = _seed_memory(tmp_path, "likes jazz", "drinks oolong")

    def back_up(rows, base, **kwargs):
        _write_json(char_dir / "facts.json", [{"id": row, "entity": "master", "text": row} for row in rows])
        return create_snapshot_sync(
            NAME, reason="pre_sync_delete", memory_dir=tmp_path, defer_rollout=True,
            sync_for={"grant": ["d" * 32, 3], "base": base}, **kwargs)["snapshot_id"]

    used = []
    for revision in range(1, config.MEMORY_BROWSER_SYNC_SNAPSHOT_MAX_KEEP + 1):
        used.append(back_up(["shared", f"only {revision}"] if revision == 1 else [f"only {revision}"], [revision, revision]))
        finish_sync_delete_rollout(NAME, used[-1], memory_dir=tmp_path)
    given_up = back_up(["kept"], [9, 9])
    # A small deletion the oldest backup already covers takes no new one.
    shared = back_up(["shared", "kept", "new"], [9, 9], reuse_if_holds=[("fact", "master", "shared", "shared")])
    assert shared == used[0] and given_up not in used
    finish_sync_delete_rollout(NAME, shared, memory_dir=tmp_path)
    kept = {snap["snapshot_id"] for snap in list_snapshots(NAME, memory_dir=tmp_path)}
    assert kept == set(used)


def test_a_sync_backup_never_rolls_out_a_restore_point_of_another_bucket(tmp_path):
    from memory.analytics.snapshots import create_snapshot_sync, list_snapshots

    _seed_memory(tmp_path, "likes jazz", "drinks oolong")
    oldest = create_snapshot_sync(NAME, reason="pre_restore", memory_dir=tmp_path, auto_max_keep=1)
    # Restoring the oldest one protects it, so its bucket is one over the quota for now.
    create_snapshot_sync(NAME, reason="pre_restore", memory_dir=tmp_path, auto_max_keep=1, protect=(oldest["snapshot_id"],))
    create_snapshot_sync(NAME, reason="pre_sync_delete", memory_dir=tmp_path, auto_max_keep=1)
    reasons = [snap["reason"] for snap in list_snapshots(NAME, memory_dir=tmp_path)]
    assert sorted(reasons) == ["pre_restore", "pre_restore", "pre_sync_delete"]


def test_failed_snapshot_leaves_no_directory_and_costs_no_manual_backup(tmp_path):
    from memory.analytics import snapshots

    char_dir = _seed_memory(tmp_path, "likes jazz", "drinks oolong")
    root = char_dir / "browser_snapshots"
    manual = {snapshots.create_snapshot_sync(NAME, label=f"m{index}", memory_dir=tmp_path)["snapshot_id"]
              for index in range(3)}
    write, written = snapshots.atomic_write_bytes, []

    def disk_full_after_one_file(path, data):
        if written:
            raise OSError("disk full")
        written.append(path)
        write(path, data)

    for _ in range(4):
        written.clear()
        with patch("memory.analytics.snapshots.atomic_write_bytes", disk_full_after_one_file), pytest.raises(OSError):
            snapshots.create_snapshot_sync(NAME, reason="pre_sync_delete", memory_dir=tmp_path)
        assert written
        assert {child.name for child in root.iterdir()} == manual

    # Directories left by a killed process sort after every date, yet take no manual slot.
    for index in range(5):
        (root / f"snap_leftover_{index}").mkdir()
    newest = snapshots.create_snapshot_sync(NAME, memory_dir=tmp_path, max_keep=4)["snapshot_id"]
    kept = {snap["snapshot_id"] for snap in snapshots.list_snapshots(NAME, memory_dir=tmp_path)}
    assert kept == manual | {newest}


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["manual", "pre_merge", "pre_restore", "pre_sync_delete"])
async def test_snapshot_delete_only_removes_the_confirmed_backup(tmp_path, reason):
    from memory.analytics.snapshots import alist_snapshots

    char_dir = _seed_memory(tmp_path, "likes jazz", "drinks oolong")
    live = {rel: (char_dir / rel).read_bytes() for rel in ("persona.json", "facts.json")}
    backup = await _snapshot(tmp_path, reason=reason)
    kept = await _snapshot(tmp_path)
    snapshot_id = backup["snapshot_id"]

    with pytest.raises(ValueError, match="Invalid snapshot_id"):
        await _delete_snapshot(tmp_path, "../persona.json")
    assert await _delete_snapshot(tmp_path, snapshot_id) is True
    assert await _delete_snapshot(tmp_path, snapshot_id) is False
    assert not (char_dir / "browser_snapshots" / snapshot_id).exists()
    assert [item["snapshot_id"] for item in await alist_snapshots(NAME, memory_dir=tmp_path)] == [kept["snapshot_id"]]
    assert {rel: (char_dir / rel).read_bytes() for rel in live} == live
    await _restore(tmp_path, kept["snapshot_id"])


@pytest.mark.asyncio
@pytest.mark.parametrize("restored_directory", [False, True])
async def test_snapshot_delete_retries_cleanup_without_listing_a_partial_backup(tmp_path, restored_directory):
    import shutil

    from memory.analytics.snapshots import alist_snapshots

    char_dir = _seed_memory(tmp_path, "likes jazz", "drinks oolong")
    backup = await _snapshot(tmp_path)
    snapshot_id = backup["snapshot_id"]
    with patch("memory.analytics.snapshots.shutil.rmtree", side_effect=PermissionError), pytest.raises(PermissionError):
        await _delete_snapshot(tmp_path, snapshot_id)

    assert await alist_snapshots(NAME, memory_dir=tmp_path) == []
    pending_dir = char_dir / "browser_snapshots" / (".deleting-" + snapshot_id)
    if restored_directory:
        shutil.copytree(pending_dir, pending_dir.with_name(snapshot_id))
    (pending_dir / "meta.json").unlink()
    pending = await alist_snapshots(NAME, memory_dir=tmp_path, include_pending_deletions=True)
    assert [(item["snapshot_id"], item.get("pending_delete", False)) for item in pending] == [
        (snapshot_id, not restored_directory),
    ]
    assert await _delete_snapshot(tmp_path, snapshot_id) is True
    assert list((char_dir / "browser_snapshots").iterdir()) == []


@pytest.mark.asyncio
async def test_half_deleted_snapshot_takes_no_quota_slot(tmp_path):
    from memory.analytics.snapshots import alist_snapshots

    _seed_memory(tmp_path, "likes jazz", "drinks oolong")
    older = await _snapshot(tmp_path)
    backup = await _snapshot(tmp_path)
    with patch("memory.analytics.snapshots.shutil.rmtree", side_effect=PermissionError), pytest.raises(PermissionError):
        await _delete_snapshot(tmp_path, backup["snapshot_id"])
    newest = await _snapshot(tmp_path, max_keep=2)

    kept = {item["snapshot_id"] for item in await alist_snapshots(NAME, memory_dir=tmp_path)}
    assert kept == {older["snapshot_id"], newest["snapshot_id"]}


@pytest.mark.asyncio
async def test_snapshot_delete_through_browser_proxy(tmp_path, monkeypatch):
    import httpx2 as httpx
    from fastapi import FastAPI

    import config
    from app.memory_server import runtime
    from main_routers import memory_router
    from main_routers.system_router import _shared

    char_dir = _seed_memory(tmp_path, "likes jazz", "drinks oolong")
    snapshot_id = (await _snapshot(tmp_path, reason="pre_restore"))["snapshot_id"]
    monkeypatch.setattr(runtime, "_config_manager", _cm(tmp_path))
    monkeypatch.setattr(runtime, "_memory_runtime_init_completed", True)
    monkeypatch.setattr(runtime, "_memory_storage_blocked_after_init", False)
    monkeypatch.setattr(runtime, "fact_store", _Facts())
    monkeypatch.setattr(runtime, "reflection_engine", _Persona())
    monkeypatch.setattr(runtime, "persona_manager", _Persona())
    monkeypatch.setattr(runtime, "event_log", _event_log(tmp_path))
    monkeypatch.setattr(runtime, "_reload_lock", asyncio.Lock())
    settle_lock = asyncio.Lock()
    monkeypatch.setattr(runtime, "_get_settle_lock", lambda _name: settle_lock)
    monkeypatch.setattr(_shared, "AUTOSTART_CSRF_TOKEN", "snapshot-test-token")
    monkeypatch.setattr("memory.analytics.snapshots.assert_cloudsave_writable", MagicMock())

    main_app = FastAPI()
    main_app.include_router(memory_router.router)
    origin = "http://127.0.0.1:48911"
    async with (
        httpx.AsyncClient(transport=httpx.ASGITransport(app=runtime.app)) as internal,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=main_app), base_url=origin) as browser,
    ):
        monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: internal)
        endpoint = f"/api/memory/snapshots/delete/{NAME}"
        response = await browser.post(endpoint, json={"snapshot_id": snapshot_id}, headers={"Origin": origin})
        assert response.status_code == 403
        assert (char_dir / "browser_snapshots" / snapshot_id).is_dir()

        headers = {"Origin": origin, "X-CSRF-Token": "snapshot-test-token"}
        with patch("memory.analytics.snapshots.shutil.rmtree", side_effect=PermissionError):
            response = await browser.post(endpoint, json={"snapshot_id": snapshot_id}, headers=headers)
        assert response.status_code == 500
        assert response.json()["success"] is False

        response = await browser.get(f"/api/memory/snapshots/{NAME}")
        assert [(item["snapshot_id"], item["pending_delete"]) for item in response.json()["snapshots"]] == [
            (snapshot_id, True)
        ]

        response = await browser.post(endpoint, json={"snapshot_id": snapshot_id}, headers=headers)
        assert response.json() == {"success": True, "deleted": True}
        response = await browser.get(f"/api/memory/snapshots/{NAME}")
        body = response.json()
        assert body["snapshots"] == []
        # The vault tells the user how many backups are kept.
        assert body["max_keep"] == {
            "manual": config.MEMORY_BROWSER_SNAPSHOT_MAX_KEEP,
            "auto": config.MEMORY_BROWSER_AUTO_SNAPSHOT_MAX_KEEP,
            "sync": config.MEMORY_BROWSER_SYNC_SNAPSHOT_MAX_KEEP,
        }

    assert (char_dir / "persona.json").is_file()


@pytest.mark.asyncio
async def test_restoring_the_oldest_auto_snapshot_at_capacity_keeps_it(tmp_path):
    char_dir = _seed_memory(tmp_path, "a", "b")
    oldest = await _snapshot(tmp_path, reason="pre_restore", auto_max_keep=2)
    await _snapshot(tmp_path, reason="pre_restore", auto_max_keep=2)
    await _restore(tmp_path, oldest["snapshot_id"], auto_max_keep=2)
    assert (char_dir / "browser_snapshots" / oldest["snapshot_id"]).is_dir()


@pytest.mark.asyncio
async def test_restore_is_one_journaled_event(tmp_path):
    from memory.analytics.snapshots import content_fingerprint
    from memory.event_log import EVT_MEMORY_SNAPSHOT_RESTORED

    log = _event_log(tmp_path)
    char_dir = _seed_memory(tmp_path, "likes jazz", "drinks oolong")
    meta = await _snapshot(tmp_path)
    _write_json(char_dir / "facts.json", [{"id": "f2", "text": "new"}])
    pre_bytes = (char_dir / "facts.json").read_bytes()

    res = await _restore(tmp_path, meta["snapshot_id"], event_log=log)
    events = _journal(tmp_path)
    assert [e["type"] for e in events] == [EVT_MEMORY_SNAPSHOT_RESTORED]
    payload = events[0]["payload"]
    assert payload["snapshot_id"] == meta["snapshot_id"]
    assert payload["pre_restore_snapshot_id"] == res["pre_restore_snapshot_id"]
    assert payload["pre_restore_files"]["facts.json"] == content_fingerprint(pre_bytes)
    assert payload["target_files"]["facts.json"] == content_fingerprint((char_dir / "facts.json").read_bytes())
    assert log.read_sentinel(NAME) == events[0]["event_id"]
    assert (char_dir / ".long_term_generation").is_file()


def _restore_handler(root: Path):
    from memory.analytics.snapshots import make_snapshot_restore_handler

    return make_snapshot_restore_handler(
        fact_store=_Facts(), persona_manager=_Persona(),
        directives_manager_fn=lambda: None, memory_dir_fn=lambda: root,
    )


async def _restored_with_event(root: Path):
    log = _event_log(root)
    char_dir = _seed_memory(root, "likes jazz", "drinks oolong")
    meta = await _snapshot(root)
    _write_json(char_dir / "persona.json", {"master": {"facts": [{"id": "p1", "text": "likes rock"}]}})
    _write_json(char_dir / "facts.json", [{"id": "f2", "text": "new"}])
    pre = {rel: (char_dir / rel).read_bytes() for rel in ("persona.json", "facts.json")}
    await _restore(root, meta["snapshot_id"], event_log=log)
    target = {rel: (char_dir / rel).read_bytes() for rel in ("persona.json", "facts.json")}
    return log, char_dir, meta, pre, target, _journal(root)[-1]["payload"]


@pytest.mark.asyncio
async def test_snapshot_delete_refuses_backups_an_unfinished_restore_still_needs(tmp_path):
    from memory.analytics.snapshots import SnapshotInUseError

    log, char_dir, meta, pre, target, payload = await _restored_with_event(tmp_path)
    spare = await _snapshot(tmp_path)
    # A crash halfway through the swap: one file still old, nothing recorded.
    (char_dir / "facts.json").write_bytes(pre["facts.json"])
    (char_dir / "browser_snapshots" / "completed_restores.json").unlink()
    (char_dir / "events_applied.json").unlink()

    ids = (meta["snapshot_id"], payload["pre_restore_snapshot_id"])
    for snapshot_id in ids:
        with pytest.raises(SnapshotInUseError):
            await _delete_snapshot(tmp_path, snapshot_id, event_log=log)
        assert (char_dir / "browser_snapshots" / snapshot_id).is_dir()
    assert await _delete_snapshot(tmp_path, spare["snapshot_id"], event_log=log) is True

    # The next start finishes the restore, and both backups are free again.
    assert _restore_handler(tmp_path)(NAME, payload) is True
    assert (char_dir / "facts.json").read_bytes() == target["facts.json"]
    for snapshot_id in ids:
        assert await _delete_snapshot(tmp_path, snapshot_id, event_log=log) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["completed", "cancelled", "replayed"])
async def test_snapshot_delete_frees_backups_once_replay_cannot_need_them(tmp_path, outcome):
    from memory.event_log import EVT_REFLECTION_EVIDENCE_UPDATED

    log, char_dir, meta, pre, _target, payload = await _restored_with_event(tmp_path)
    snapshots_dir = char_dir / "browser_snapshots"
    (char_dir / "facts.json").write_bytes(pre["facts.json"])
    if outcome != "completed":
        (snapshots_dir / "completed_restores.json").unlink()
    if outcome == "replayed":
        # A later write moved the sentinel past the restore: no start replays it.
        log.record_and_save(
            NAME, EVT_REFLECTION_EVIDENCE_UPDATED, {"reflection_id": "later"},
            sync_load_view=lambda _name: {},
            sync_mutate_view=lambda _view: None,
            sync_save_view=lambda _name, _view: None,
        )
    else:
        (char_dir / "events_applied.json").unlink()
    if outcome == "cancelled":
        _write_json(snapshots_dir / "voided_restores.json", [payload["pre_restore_snapshot_id"]])

    for snapshot_id in (meta["snapshot_id"], payload["pre_restore_snapshot_id"]):
        assert await _delete_snapshot(tmp_path, snapshot_id, event_log=log) is True


@pytest.mark.asyncio
async def test_restore_replay_finishes_an_interrupted_swap(tmp_path):
    from memory.analytics.snapshots import content_fingerprint

    _log, char_dir, _meta, pre, target, payload = await _restored_with_event(tmp_path)
    # Crash after the first file: facts.json still holds the pre-restore version.
    (char_dir / "facts.json").write_bytes(pre["facts.json"])
    (char_dir / "browser_snapshots" / "completed_restores.json").unlink()  # never got that far
    handler = _restore_handler(tmp_path)
    assert handler(NAME, payload) is True
    assert content_fingerprint((char_dir / "facts.json").read_bytes()) == content_fingerprint(target["facts.json"])
    assert _read_json(char_dir / "persona.json")["master"]["facts"][0]["text"] == "likes jazz"
    # Done now: replaying again changes nothing.
    assert handler(NAME, payload) is False


@pytest.mark.asyncio
async def test_restore_replay_leaves_later_changes_and_missing_snapshots_alone(tmp_path):
    import shutil

    _log, char_dir, meta, pre, _target, payload = await _restored_with_event(tmp_path)
    handler = _restore_handler(tmp_path)

    # Completed restore followed by an edit: neither version -> nothing to do.
    _write_json(char_dir / "facts.json", [{"id": "f9", "text": "edited after restore"}])
    edited = (char_dir / "facts.json").read_bytes()
    assert handler(NAME, payload) is False
    assert (char_dir / "facts.json").read_bytes() == edited

    # A vector backfill alone is not a content change.
    persona = _read_json(char_dir / "persona.json")
    (char_dir / "facts.json").write_bytes(pre["facts.json"])
    persona["master"]["facts"][0]["embedding"] = "BBBB"
    _write_json(char_dir / "persona.json", persona)
    shutil.rmtree(char_dir / "browser_snapshots" / meta["snapshot_id"])
    # Interrupted, but the snapshot is gone: logged and skipped, files untouched.
    assert handler(NAME, payload) is False
    assert (char_dir / "facts.json").read_bytes() == pre["facts.json"]


@pytest.mark.asyncio
async def test_registered_restore_replay_drains_and_full_replay_starts_at_restore(tmp_path):
    from memory.analytics.snapshots import register_snapshot_restore_replay
    from memory.event_log import EVT_REFLECTION_EVIDENCE_UPDATED, Reconciler

    log, char_dir, _meta, pre, _target, _payload = await _restored_with_event(tmp_path)
    before_id = log.append(NAME, EVT_REFLECTION_EVIDENCE_UPDATED, {"reflection_id": "x"})
    # Move the pre-restore event in front of the restore record in the body.
    lines = (char_dir / "events.ndjson").read_text(encoding="utf-8").splitlines()
    (char_dir / "events.ndjson").write_bytes(("\n".join([lines[1], lines[0]]) + "\n").encode("utf-8"))
    restore_id = json.loads(lines[0])["event_id"]
    after_id = log.append(NAME, EVT_REFLECTION_EVIDENCE_UPDATED, {"reflection_id": "y"})

    # read_since hands back whole tails; the Reconciler cuts them (below).
    assert [r["event_id"] for r in log.read_since(NAME, None)] == [before_id, restore_id, after_id]
    assert [r["event_id"] for r in log.read_since(NAME, "not-in-body")] == [before_id, restore_id, after_id]
    assert [r["event_id"] for r in log.read_since(NAME, restore_id)] == [after_id]

    (char_dir / "facts.json").write_bytes(pre["facts.json"])
    (char_dir / "browser_snapshots" / "completed_restores.json").unlink()  # never got that far
    (char_dir / "events_applied.json").unlink()
    reconciler = Reconciler(log)
    seen = []
    reconciler.register(EVT_REFLECTION_EVIDENCE_UPDATED, lambda n, p: seen.append(p["reflection_id"]) or False)
    register_snapshot_restore_replay(
        reconciler, fact_store=_Facts(), persona_manager=_Persona(),
        directives_manager_fn=lambda: None, memory_dir_fn=lambda: tmp_path,
    )
    applied = await reconciler.areconcile(NAME)
    assert applied == 1 and seen == ["y"]
    assert log.read_sentinel(NAME) == after_id
    assert _read_json(char_dir / "facts.json") == [{
        "id": "f1", "text": "drinks oolong",
        "embedding": None, "embedding_text_sha256": None, "embedding_model_id": None,
    }]


def test_compaction_keeps_the_newest_restore_records(tmp_path):
    from memory import event_log as event_log_module
    from memory.event_log import EVT_MEMORY_SNAPSHOT_RESTORED, EVT_REFLECTION_EVIDENCE_UPDATED

    log = _event_log(tmp_path)
    old = (datetime.now() - timedelta(days=40)).isoformat()
    rows = [
        {"event_id": "a", "type": EVT_REFLECTION_EVIDENCE_UPDATED},
        {"event_id": "r1", "type": EVT_MEMORY_SNAPSHOT_RESTORED},
        {"event_id": "b", "type": EVT_REFLECTION_EVIDENCE_UPDATED},
        {"event_id": "r2", "type": EVT_MEMORY_SNAPSHOT_RESTORED},
        {"event_id": "r3", "type": EVT_MEMORY_SNAPSHOT_RESTORED},
        {"event_id": "c", "type": EVT_REFLECTION_EVIDENCE_UPDATED},
        {"event_id": "r4", "type": EVT_MEMORY_SNAPSHOT_RESTORED},
        {"event_id": "anchor", "type": EVT_REFLECTION_EVIDENCE_UPDATED},
    ]
    char_dir = tmp_path / NAME
    char_dir.mkdir()
    (char_dir / "events.ndjson").write_bytes("".join(
        json.dumps({**row, "ts": old, "payload": {}}) + "\n" for row in rows
    ).encode("utf-8"))
    _write_json(char_dir / "events_applied.json", {"last_applied_event_id": "anchor"})
    with patch.object(event_log_module, "_RETAIN_APPLIED_DAYS", 0), \
            patch.object(event_log_module, "_RETAIN_APPLIED_MAX_BYTES", 0):
        result = log.compact_applied_history(NAME)
    assert result.outcome == "compacted"
    assert result.kept_restore == 3 and result.pinned == 0
    assert [e["event_id"] for e in _journal(tmp_path)] == ["r2", "r3", "r4", "anchor"]


@pytest.mark.asyncio
async def test_restore_clears_caches_when_the_step_after_the_swap_fails(tmp_path):
    from memory.analytics.snapshots import arestore_snapshot

    log = _event_log(tmp_path)
    char_dir = _seed_memory(tmp_path, "likes jazz", "drinks oolong")
    meta = await _snapshot(tmp_path)
    _write_json(char_dir / "facts.json", [{"id": "f2", "text": "new"}])
    persona, facts = _Persona(), _Facts()
    facts._time_indexed = MagicMock()
    facts._time_indexed.arebuild_fact_index = AsyncMock()

    def _broken_sentinel(*_args, **_kwargs):
        raise OSError("disk full")

    # The files are swapped, only recording completion fails: the restore
    # counts as done (the event left behind replays as a no-op).
    log._write_sentinel_unlocked = _broken_sentinel
    with patch("memory.analytics.snapshots.assert_cloudsave_writable"):
        res = await arestore_snapshot(
            NAME, meta["snapshot_id"], config_manager=_cm(tmp_path), memory_dir=tmp_path,
            persona_manager=persona, fact_store=facts, event_log=log,
            directives_manager=MagicMock(spec=[]),
        )
    assert res["restored_snapshot_id"] == meta["snapshot_id"]
    assert _read_json(char_dir / "facts.json")[0]["id"] == "f1"
    assert NAME not in persona._personas and NAME not in facts._facts
    facts._time_indexed.arebuild_fact_index.assert_awaited_once()


@pytest.mark.asyncio
async def test_pending_restore_is_finished_ahead_of_startup_rewrites(tmp_path):
    from memory.analytics.snapshots import register_snapshot_restore_replay
    from memory.event_log import EVT_REFLECTION_EVIDENCE_UPDATED, Reconciler

    log, char_dir, _meta, pre, _target, _payload = await _restored_with_event(tmp_path)
    events = _journal(tmp_path)
    restore_line = (char_dir / "events.ndjson").read_text(encoding="utf-8")
    # Crash during the restore: an unapplied event sits between the sentinel and
    # the restore record, and facts.json is still the pre-restore version.
    anchor = log.append(NAME, EVT_REFLECTION_EVIDENCE_UPDATED, {"reflection_id": "anchor"})
    stale = log.append(NAME, EVT_REFLECTION_EVIDENCE_UPDATED, {"reflection_id": "stale"})
    lines = (char_dir / "events.ndjson").read_text(encoding="utf-8").splitlines()
    body = [lines[1], lines[2], restore_line.strip()]
    (char_dir / "events.ndjson").write_bytes(("\n".join(body) + "\n").encode("utf-8"))
    _write_json(char_dir / "events_applied.json", {"last_applied_event_id": anchor})
    (char_dir / "facts.json").write_bytes(pre["facts.json"])
    (char_dir / "browser_snapshots" / "completed_restores.json").unlink()  # never got that far

    # read_since hands back the whole tail; the Reconciler cuts it once the restore is in effect.
    assert [r["event_id"] for r in log.read_since(NAME, anchor)] == [stale, events[0]["event_id"]]

    reconciler = Reconciler(log)
    seen = []
    reconciler.register(EVT_REFLECTION_EVIDENCE_UPDATED, lambda n, p: seen.append(p["reflection_id"]) or False)
    register_snapshot_restore_replay(
        reconciler, fact_store=_Facts(), persona_manager=_Persona(),
        directives_manager_fn=lambda: None, memory_dir_fn=lambda: tmp_path,
    )
    assert await reconciler.arun_pending_ahead(NAME, "memory.snapshot_restored") is True
    assert _read_json(char_dir / "facts.json")[0]["id"] == "f1"
    assert log.read_sentinel(NAME) == anchor

    # A startup step rewriting persona.json now no longer hides the restore.
    persona = _read_json(char_dir / "persona.json")
    persona["master"]["facts"].append({"id": "card", "text": "card sync", "source": "character_card"})
    _write_json(char_dir / "persona.json", persona)
    assert await reconciler.areconcile(NAME) == 0
    assert seen == [] and stale not in seen
    assert log.read_sentinel(NAME) == events[0]["event_id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("sentinel,changed_later", [
    ("anchor", False), (None, False), ("not-in-body", False), ("anchor", True),
])
async def test_restore_that_never_took_effect_keeps_earlier_events_replayable(
    tmp_path, sentinel, changed_later,
):
    import shutil
    from memory.analytics.snapshots import register_snapshot_restore_replay
    from memory.event_log import EVT_REFLECTION_EVIDENCE_UPDATED, Reconciler

    log, char_dir, meta, pre, _target, _payload = await _restored_with_event(tmp_path)
    restore_line = (char_dir / "events.ndjson").read_text(encoding="utf-8").strip()
    anchor = log.append(NAME, EVT_REFLECTION_EVIDENCE_UPDATED, {"reflection_id": "anchor"})
    stale = log.append(NAME, EVT_REFLECTION_EVIDENCE_UPDATED, {"reflection_id": "stale"})
    lines = (char_dir / "events.ndjson").read_text(encoding="utf-8").splitlines()
    body = [lines[1], lines[2], restore_line]
    (char_dir / "events.ndjson").write_bytes("".join(line + chr(10) for line in body).encode("utf-8"))
    _write_json(char_dir / "events_applied.json", {
        "last_applied_event_id": anchor if sentinel == "anchor" else sentinel,
    })
    # Crash before the swap, and the snapshot is gone by the next start.
    for rel, raw in pre.items():
        (char_dir / rel).write_bytes(raw)
    shutil.rmtree(char_dir / "browser_snapshots" / meta["snapshot_id"])
    (char_dir / "browser_snapshots" / "completed_restores.json").unlink()
    if changed_later:
        # Never restored, then edited: a third version must not read as "restored, then changed".
        _write_json(char_dir / "facts.json", [{"id": "f3", "text": "edited later"}])

    reconciler = Reconciler(log)
    seen = []
    reconciler.register(EVT_REFLECTION_EVIDENCE_UPDATED, lambda n, p: seen.append(p["reflection_id"]) or False)
    register_snapshot_restore_replay(
        reconciler, fact_store=_Facts(), persona_manager=_Persona(),
        directives_manager_fn=lambda: None, memory_dir_fn=lambda: tmp_path,
    )
    await reconciler.areconcile(NAME)
    # A full replay (sentinel missing or not in the body) also replays "anchor".
    assert seen == (["stale"] if sentinel == "anchor" else ["anchor", "stale"])
    if not changed_later:
        assert {rel: (char_dir / rel).read_bytes() for rel in pre} == pre


@pytest.mark.asyncio
@pytest.mark.parametrize("rollback_fails", [False, True])
async def test_failed_restore_is_not_finished_later_after_a_clean_rollback(tmp_path, rollback_fails):
    from memory.analytics import snapshots
    from memory.analytics.snapshots import register_snapshot_restore_replay
    from memory.event_log import Reconciler

    log = _event_log(tmp_path)
    char_dir = _seed_memory(tmp_path, "likes jazz", "drinks oolong")
    meta = await _snapshot(tmp_path)
    _write_json(char_dir / "persona.json", {"master": {"facts": [{"id": "p1", "text": "likes rock"}]}})
    _write_json(char_dir / "facts.json", [{"id": "f2", "text": "new"}])
    pre = {rel: (char_dir / rel).read_bytes() for rel in ("persona.json", "facts.json")}
    real_write = snapshots.atomic_write_bytes
    live_writes = []

    def _flaky_write(path, data):
        if "browser_snapshots" not in str(path):
            live_writes.append(path)
            # Second live file fails (a lock held by antivirus or a sync client);
            # with rollback_fails, putting the first one back (4th write) fails too.
            if len(live_writes) == 2 or (rollback_fails and len(live_writes) == 4):
                raise PermissionError("locked")
        return real_write(path, data)

    sentinel_before = log.read_sentinel(NAME)
    persona = _Persona()
    with patch.object(snapshots, "atomic_write_bytes", _flaky_write), pytest.raises(PermissionError):
        await _restore(tmp_path, meta["snapshot_id"], event_log=log, persona_manager=persona)

    reconciler = Reconciler(log)
    register_snapshot_restore_replay(
        reconciler, fact_store=_Facts(), persona_manager=_Persona(),
        directives_manager_fn=lambda: None, memory_dir_fn=lambda: tmp_path,
    )
    if rollback_fails:
        # Mixed files on disk: the event stays pending and the next start finishes the restore.
        assert (char_dir / "persona.json").read_bytes() != pre["persona.json"]
        assert (char_dir / "facts.json").read_bytes() == pre["facts.json"]
        # persona.json is at the target now: no cached old copy may survive.
        assert NAME not in persona._personas
        assert await reconciler.arun_pending_ahead(NAME, "memory.snapshot_restored") is True
        assert _read_json(char_dir / "facts.json")[0]["id"] == "f1"
    else:
        # Clean rollback: the failure the user saw stands.
        assert {rel: (char_dir / rel).read_bytes() for rel in pre} == pre
        # Cancelled on disk, not by moving the sentinel past older unapplied events.
        assert log.read_sentinel(NAME) == sentinel_before
        assert await reconciler.arun_pending_ahead(NAME, "memory.snapshot_restored") is False
        await reconciler.areconcile(NAME)
        assert {rel: (char_dir / rel).read_bytes() for rel in pre} == pre
        # Even a full replay after the sentinel file is lost leaves it cancelled.
        (char_dir / "events_applied.json").unlink()
        assert await reconciler.arun_pending_ahead(NAME, "memory.snapshot_restored") is False
        await reconciler.areconcile(NAME)
        assert {rel: (char_dir / rel).read_bytes() for rel in pre} == pre


@pytest.mark.asyncio
async def test_star_map_unconfigured_model_does_not_start_a_cooldown(tmp_path):
    from memory.analytics import star_map

    cm = MagicMock()
    cm.memory_dir = str(tmp_path)
    cm.aget_model_api_config = AsyncMock(return_value={"model": "", "base_url": "", "api_key": ""})
    (tmp_path / NAME).mkdir()
    ready = {"ready": True, "clusters": [{"id": 0, "samples": ["tea"]}], "corpus_hash": "h1"}
    with (
        patch.object(star_map, "abuild_star_map", AsyncMock(return_value=ready)),
        patch.object(star_map, "assert_cloudsave_writable"),
        patch.object(star_map, "create_chat_llm_async", AsyncMock()) as make_llm,
    ):
        with pytest.raises(star_map.StarMapLabelModelNotConfigured):
            await star_map.alabel_star_map_clusters(
                NAME, config_manager=cm, language="en", force=False, now=datetime(2026, 11, 1),
            )
    make_llm.assert_not_awaited()
    assert not (tmp_path / NAME / "star_map_clusters_cache.json").exists()


@pytest.mark.asyncio
async def test_tail_cut_falls_back_to_an_earlier_restore_in_effect(tmp_path):
    from memory.event_log import EVT_MEMORY_SNAPSHOT_RESTORED, EVT_REFLECTION_EVIDENCE_UPDATED, Reconciler

    log = _event_log(tmp_path)
    log.append(NAME, EVT_REFLECTION_EVIDENCE_UPDATED, {"reflection_id": "old"})
    log.append(NAME, EVT_MEMORY_SNAPSHOT_RESTORED, {"ok": True})
    log.append(NAME, EVT_REFLECTION_EVIDENCE_UPDATED, {"reflection_id": "mid"})
    log.append(NAME, EVT_MEMORY_SNAPSHOT_RESTORED, {"ok": False})  # cancelled later restore
    log.append(NAME, EVT_REFLECTION_EVIDENCE_UPDATED, {"reflection_id": "after"})
    reconciler = Reconciler(log)
    seen = []
    reconciler.register(EVT_REFLECTION_EVIDENCE_UPDATED, lambda n, p: seen.append(p["reflection_id"]) or False)
    reconciler.register(EVT_MEMORY_SNAPSHOT_RESTORED, lambda n, p: False)
    reconciler.register_tail_cut(EVT_MEMORY_SNAPSHOT_RESTORED, lambda n, p: p["ok"])
    await reconciler.areconcile(NAME)  # no sentinel: full replay
    assert seen == ["mid", "after"]


def test_compaction_keeps_the_newest_restore_that_was_not_cancelled(tmp_path):
    from memory import event_log as event_log_module
    from memory.event_log import EVT_MEMORY_SNAPSHOT_RESTORED, EVT_REFLECTION_EVIDENCE_UPDATED

    log = _event_log(tmp_path)
    old = (datetime.now() - timedelta(days=40)).isoformat()
    rows = [
        {"event_id": "r1", "type": EVT_MEMORY_SNAPSHOT_RESTORED, "payload": {"pre_restore_snapshot_id": "p1"}},
        {"event_id": "b", "type": EVT_REFLECTION_EVIDENCE_UPDATED, "payload": {}},
        {"event_id": "r2", "type": EVT_MEMORY_SNAPSHOT_RESTORED, "payload": {"pre_restore_snapshot_id": "p2"}},
        {"event_id": "anchor", "type": EVT_REFLECTION_EVIDENCE_UPDATED, "payload": {}},
    ]
    char_dir = tmp_path / NAME
    char_dir.mkdir()
    (char_dir / "events.ndjson").write_bytes("".join(
        json.dumps({**row, "ts": old}) + chr(10) for row in rows
    ).encode("utf-8"))
    _write_json(char_dir / "events_applied.json", {"last_applied_event_id": "anchor"})
    _write_json(char_dir / "browser_snapshots" / "voided_restores.json", ["p2"])
    from memory.analytics.snapshots import make_restore_cancelled_check

    with patch.object(event_log_module, "_RETAIN_APPLIED_DAYS", 0), \
            patch.object(event_log_module, "_RETAIN_APPLIED_MAX_BYTES", 0):
        result = log.compact_applied_history(
            NAME, restore_cancelled=make_restore_cancelled_check(char_dir),
        )
    assert result.outcome == "compacted" and result.kept_restore == 1
    assert [e["event_id"] for e in _journal(tmp_path)] == ["r1", "anchor"]



@pytest.mark.asyncio
async def test_cancelled_restore_keeps_older_unapplied_events(tmp_path):
    from memory.analytics import snapshots
    from memory.analytics.snapshots import register_snapshot_restore_replay
    from memory.event_log import EVT_REFLECTION_EVIDENCE_UPDATED, Reconciler

    log = _event_log(tmp_path)
    char_dir = _seed_memory(tmp_path, "likes jazz", "drinks oolong")
    meta = await _snapshot(tmp_path)
    anchor = log.append(NAME, EVT_REFLECTION_EVIDENCE_UPDATED, {"reflection_id": "anchor"})
    _write_json(char_dir / "events_applied.json", {"last_applied_event_id": anchor})
    log.append(NAME, EVT_REFLECTION_EVIDENCE_UPDATED, {"reflection_id": "pending"})
    real_write = snapshots.atomic_write_bytes
    live_writes = []

    def _locked(path, data):
        if "browser_snapshots" not in str(path):
            live_writes.append(path)
            if len(live_writes) == 1:
                raise PermissionError("locked")
        return real_write(path, data)

    with patch.object(snapshots, "atomic_write_bytes", _locked), pytest.raises(PermissionError):
        await _restore(tmp_path, meta["snapshot_id"], event_log=log)
    assert log.read_sentinel(NAME) == anchor

    reconciler = Reconciler(log)
    seen = []
    reconciler.register(EVT_REFLECTION_EVIDENCE_UPDATED, lambda n, p: seen.append(p["reflection_id"]) or False)
    register_snapshot_restore_replay(
        reconciler, fact_store=_Facts(), persona_manager=_Persona(),
        directives_manager_fn=lambda: None, memory_dir_fn=lambda: tmp_path,
    )
    await reconciler.areconcile(NAME)
    assert seen == ["pending"]
    assert _read_json(char_dir / "persona.json")["master"]["facts"][0]["text"] == "likes jazz"



@pytest.mark.asyncio
async def test_restore_finished_before_its_completion_mark_is_marked_on_replay(tmp_path):
    from memory.analytics.snapshots import make_snapshot_restore_in_effect

    _log, char_dir, _meta, _pre, _target, payload = await _restored_with_event(tmp_path)
    completed = char_dir / "browser_snapshots" / "completed_restores.json"
    completed.unlink()  # crash after the last file, before the mark
    handler = _restore_handler(tmp_path)
    assert handler(NAME, payload) is False
    assert _read_json(completed) == [payload["pre_restore_snapshot_id"]]
    # A startup step changing a file afterwards no longer hides that the restore finished.
    _write_json(char_dir / "facts.json", [{"id": "f9", "text": "card sync"}])
    assert make_snapshot_restore_in_effect(memory_dir_fn=lambda: tmp_path)(NAME, payload) is True


def test_restore_outcome_ids_are_trimmed_against_the_journal_not_by_count(tmp_path):
    from memory.analytics.snapshots import _mark_restore_outcome, _restore_outcomes
    from memory.event_log import EVT_MEMORY_SNAPSHOT_RESTORED

    log = _event_log(tmp_path)
    char_dir = tmp_path / NAME
    (char_dir / "browser_snapshots").mkdir(parents=True)
    for i in range(60):
        log.append(NAME, EVT_MEMORY_SNAPSHOT_RESTORED, {"pre_restore_snapshot_id": f"p{i}"})
        _mark_restore_outcome(char_dir, f"p{i}", "voided_restores.json")
    assert len(_restore_outcomes(char_dir, "voided_restores.json")) == 60
    # Once the journal no longer holds a restore record, its id goes on the next write.
    (char_dir / "events.ndjson").write_bytes(b"")
    log.append(NAME, EVT_MEMORY_SNAPSHOT_RESTORED, {"pre_restore_snapshot_id": "p_new"})
    _mark_restore_outcome(char_dir, "p_new", "voided_restores.json")
    assert _restore_outcomes(char_dir, "voided_restores.json") == {"p_new"}



@pytest.mark.asyncio
async def test_failed_cancel_record_never_moves_the_sentinel_past_unapplied_events(tmp_path):
    from memory.analytics import snapshots
    from memory.event_log import EVT_REFLECTION_EVIDENCE_UPDATED

    log = _event_log(tmp_path)
    char_dir = _seed_memory(tmp_path, "likes jazz", "drinks oolong")
    meta = await _snapshot(tmp_path)
    anchor = log.append(NAME, EVT_REFLECTION_EVIDENCE_UPDATED, {"reflection_id": "anchor"})
    _write_json(char_dir / "events_applied.json", {"last_applied_event_id": anchor})
    log.append(NAME, EVT_REFLECTION_EVIDENCE_UPDATED, {"reflection_id": "pending"})
    real_write = snapshots.atomic_write_bytes
    live_writes = []

    def _locked(path, data):
        if "browser_snapshots" not in str(path):
            live_writes.append(path)
            if len(live_writes) == 1:
                raise PermissionError("locked")
        return real_write(path, data)

    def _no_marks(*_args, **_kwargs):
        raise OSError("disk full")

    with (
        patch.object(snapshots, "atomic_write_bytes", _locked),
        patch.object(snapshots, "_mark_restore_outcome", _no_marks),
        pytest.raises(PermissionError),
    ):
        await _restore(tmp_path, meta["snapshot_id"], event_log=log)
    # The restore is not the whole tail ("pending" is in front), so the sentinel stays.
    assert log.read_sentinel(NAME) == anchor


def test_compaction_always_keeps_the_newest_completed_restore(tmp_path):
    from memory import event_log as event_log_module
    from memory.event_log import EVT_MEMORY_SNAPSHOT_RESTORED, EVT_REFLECTION_EVIDENCE_UPDATED

    log = _event_log(tmp_path)
    old = (datetime.now() - timedelta(days=40)).isoformat()
    rows = [
        {"event_id": "old", "type": EVT_REFLECTION_EVIDENCE_UPDATED, "payload": {}},
        {"event_id": "r_done", "type": EVT_MEMORY_SNAPSHOT_RESTORED, "payload": {"pre_restore_snapshot_id": "done"}},
    ]
    rows += [
        {"event_id": f"r_never{i}", "type": EVT_MEMORY_SNAPSHOT_RESTORED,
         "payload": {"pre_restore_snapshot_id": f"never{i}"}}
        for i in range(3)
    ]
    rows.append({"event_id": "anchor", "type": EVT_REFLECTION_EVIDENCE_UPDATED, "payload": {}})
    char_dir = tmp_path / NAME
    char_dir.mkdir()
    (char_dir / "events.ndjson").write_bytes("".join(
        json.dumps({**row, "ts": old}) + chr(10) for row in rows
    ).encode("utf-8"))
    _write_json(char_dir / "events_applied.json", {"last_applied_event_id": "anchor"})
    _write_json(char_dir / "browser_snapshots" / "completed_restores.json", ["done"])
    from memory.analytics.snapshots import make_restore_cancelled_check, make_restore_completed_check

    with patch.object(event_log_module, "_RETAIN_APPLIED_DAYS", 0), \
            patch.object(event_log_module, "_RETAIN_APPLIED_MAX_BYTES", 0):
        result = log.compact_applied_history(
            NAME,
            restore_cancelled=make_restore_cancelled_check(char_dir),
            restore_completed=make_restore_completed_check(char_dir),
        )
    assert result.outcome == "compacted" and result.kept_restore == 4
    assert [e["event_id"] for e in _journal(tmp_path)] == [
        "r_done", "r_never0", "r_never1", "r_never2", "anchor",
    ]



@pytest.mark.asyncio
async def test_completed_restore_is_not_finished_again_when_a_file_goes_back(tmp_path):
    _log, char_dir, _meta, pre, target, payload = await _restored_with_event(tmp_path)
    # Finished and marked; later the user puts facts.json back to its old version.
    (char_dir / "facts.json").write_bytes(pre["facts.json"])
    handler = _restore_handler(tmp_path)
    assert handler(NAME, payload) is False
    assert (char_dir / "facts.json").read_bytes() == pre["facts.json"]


@pytest.mark.asyncio
async def test_startup_pre_run_skips_a_cancelled_newer_restore(tmp_path):
    from memory.analytics import snapshots
    from memory.analytics.snapshots import register_snapshot_restore_replay
    from memory.event_log import Reconciler

    log, char_dir, meta, pre, _target, older = await _restored_with_event(tmp_path)
    # The older restore was interrupted: facts.json still pre-restore, no completion mark.
    (char_dir / "facts.json").write_bytes(pre["facts.json"])
    (char_dir / "browser_snapshots" / "completed_restores.json").unlink()
    (char_dir / "events_applied.json").unlink()
    # A newer restore record that was cancelled.
    log.append(NAME, "memory.snapshot_restored", {
        **older, "pre_restore_snapshot_id": "cancelled_one",
    })
    snapshots._mark_restore_outcome(char_dir, "cancelled_one", "voided_restores.json")

    reconciler = Reconciler(log)
    register_snapshot_restore_replay(
        reconciler, fact_store=_Facts(), persona_manager=_Persona(),
        directives_manager_fn=lambda: None, memory_dir_fn=lambda: tmp_path,
    )
    assert await reconciler.arun_pending_ahead(NAME, "memory.snapshot_restored") is True
    assert _read_json(char_dir / "facts.json")[0]["id"] == "f1"



def test_merge_recovery_compares_a_synced_drop_row_after_normalizing(tmp_path):
    from memory.evidence_handlers import make_reflection_archive_handler
    from memory.reflection.persistence import normalize_reflection

    pm = _persona_manager(tmp_path)
    eng = _reflection_engine(tmp_path, pm)
    handler = make_reflection_archive_handler(eng)
    # A row written by sync lacks the defaults the loader fills in.
    raw_drop = {"id": "r_drop", "text": "drop", "status": "pending"}
    snapshot = normalize_reflection(dict(raw_drop))
    assert any(key not in raw_drop for key in snapshot)
    path = _seed_reflections(tmp_path, [
        {"id": "r_keep", "text": "keep before", "status": "pending"},
        raw_drop,
    ])
    payload = {
        "reflection_id": "r_drop", "to": "archived", "from": "pending",
        "merged_keep_id": "r_keep",
        "merged_keep_text_sha256": _sha("merged"),
        "merged_keep_text": "merged",
        "merged_keep_previous_text_sha256": _sha("keep before"),
        "merged_keep_status": "pending",
        "entry_snapshot": snapshot,
    }
    assert handler(NAME, payload) is True
    rows = _read_json(path)
    assert [r["id"] for r in rows] == ["r_keep"] and rows[0]["text"] == "merged"


@pytest.mark.asyncio
@pytest.mark.parametrize("status,second", [(409, 409), (500, 429)])
async def test_manual_star_map_cooldown_skips_a_request_refused_for_missing_model(monkeypatch, status, second):
    from fastapi.responses import JSONResponse
    from main_routers import memory_router

    monkeypatch.setattr(memory_router, "_validate_browser_character_or_400", lambda _name: None)
    monkeypatch.setattr(memory_router, "_parse_and_validate_browser_post", AsyncMock(return_value=({}, None)))
    monkeypatch.setattr(
        memory_router, "_proxy_memory_browser",
        AsyncMock(return_value=JSONResponse({"success": False}, status_code=status)),
    )
    memory_router._manual_llm_last_trigger.pop(("star_map_labels", NAME), None)
    try:
        first = await memory_router.label_memory_star_map_clusters(NAME, MagicMock())
        again = await memory_router.label_memory_star_map_clusters(NAME, MagicMock())
    finally:
        memory_router._manual_llm_last_trigger.pop(("star_map_labels", NAME), None)
    # A refusal for a missing model sends nothing, so it starts no cooldown.
    assert first.status_code == status and again.status_code == second


@pytest.mark.asyncio
async def test_restore_failing_before_its_event_logs_no_replay_warning(tmp_path):
    from memory.analytics import snapshots

    log = _event_log(tmp_path)
    _seed_memory(tmp_path, "likes jazz", "drinks oolong")
    meta = await _snapshot(tmp_path)

    def _no_backup(*_args, **_kwargs):
        raise OSError("disk full")

    fake_logger = MagicMock()
    with (
        patch.object(snapshots, "create_snapshot_sync", _no_backup),
        patch.object(snapshots, "logger", fake_logger),
        pytest.raises(OSError),
    ):
        await _restore(tmp_path, meta["snapshot_id"], event_log=log)
    assert not (tmp_path / NAME / "events.ndjson").exists() or not _journal(tmp_path)
    warnings = [str(call.args[0]) for call in fake_logger.warning.call_args_list]
    assert not any("left for replay" in text for text in warnings), warnings


@pytest.mark.asyncio
async def test_refused_star_map_request_keeps_a_newer_requests_cooldown(monkeypatch):
    from fastapi.responses import JSONResponse
    from main_routers import memory_router

    key = ("star_map_labels", NAME)

    async def _slow_refusal(*_args, **_kwargs):
        # Another request passed the cooldown while this one was in flight.
        memory_router._manual_llm_last_trigger[key] = 123456.0
        return JSONResponse({"success": False}, status_code=409)

    monkeypatch.setattr(memory_router, "_validate_browser_character_or_400", lambda _name: None)
    monkeypatch.setattr(memory_router, "_parse_and_validate_browser_post", AsyncMock(return_value=({}, None)))
    monkeypatch.setattr(memory_router, "_proxy_memory_browser", _slow_refusal)
    memory_router._manual_llm_last_trigger.pop(key, None)
    try:
        await memory_router.label_memory_star_map_clusters(NAME, MagicMock())
        assert memory_router._manual_llm_last_trigger.get(key) == 123456.0
    finally:
        memory_router._manual_llm_last_trigger.pop(key, None)
