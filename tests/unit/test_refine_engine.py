# -*- coding: utf-8 -*-
"""Phase A-3 — MemoryRefineEngine static methods.

Covers _cluster_hash / _all_stamped_fresh / _cluster_starvation_key /
_render_cluster — the pure-function backbone of the refine pipeline.
Full integration (cosine cluster + LLM + manager apply) sits in
test_persona_refine_apply.py and test_reflection_refine_apply.py."""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest


def _refl(rid, **kw):
    from memory.refine import REFINE_TYPE_KEY, REFINE_ENTITY_KEY
    d = {'id': rid, REFINE_TYPE_KEY: 'reflection', REFINE_ENTITY_KEY: 'master'}
    d.update(kw)
    return d


def _fact(fid, **kw):
    from memory.refine import REFINE_TYPE_KEY, REFINE_ENTITY_KEY
    d = {'id': fid, REFINE_TYPE_KEY: 'fact', REFINE_ENTITY_KEY: 'master'}
    d.update(kw)
    return d


def _persona(pid, **kw):
    from memory.refine import REFINE_TYPE_KEY, REFINE_ENTITY_KEY
    d = {'id': pid, REFINE_TYPE_KEY: 'persona', REFINE_ENTITY_KEY: 'master'}
    d.update(kw)
    return d


# ── _cluster_hash ────────────────────────────────────────────────────


def test_cluster_hash_is_order_independent():
    from memory.refine import MemoryRefineEngine
    a = MemoryRefineEngine._cluster_hash([_refl('r2'), _refl('r1'), _refl('r3')])
    b = MemoryRefineEngine._cluster_hash([_refl('r3'), _refl('r1'), _refl('r2')])
    assert a == b


def test_cluster_hash_excludes_fact_ids():
    """Adding/removing facts from a cluster must not change its hash: facts are read-only information sources."""
    from memory.refine import MemoryRefineEngine
    base = [_refl('r1'), _refl('r2')]
    with_fact = base + [_fact('f1'), _fact('f2')]
    assert MemoryRefineEngine._cluster_hash(base) == MemoryRefineEngine._cluster_hash(with_fact)


def test_cluster_hash_changes_when_refl_member_changes():
    from memory.refine import MemoryRefineEngine
    a = MemoryRefineEngine._cluster_hash([_refl('r1'), _refl('r2')])
    b = MemoryRefineEngine._cluster_hash([_refl('r1'), _refl('r3')])
    assert a != b


def test_cluster_locale_text_excludes_read_only_facts():
    from memory.refine import MemoryRefineEngine

    assert MemoryRefineEngine._cluster_locale_text([
        _refl('r1', text='喜歡貓'),
        _fact('f1', text='A long English fact used only as reference context.'),
    ]) == '喜歡貓'


# ── _all_stamped_fresh ───────────────────────────────────────────────


def test_all_stamped_fresh_true_when_full_match():
    from memory.refine import MemoryRefineEngine
    now = datetime.now().isoformat()
    h = 'abc12345'
    cluster = [
        _refl('r1', last_refine_cluster_hash=h, last_refine_at=now),
        _refl('r2', last_refine_cluster_hash=h, last_refine_at=now),
    ]
    assert MemoryRefineEngine._all_stamped_fresh(cluster, h) is True


def test_all_stamped_fresh_false_when_any_unstamped():
    from memory.refine import MemoryRefineEngine
    now = datetime.now().isoformat()
    h = 'abc12345'
    cluster = [
        _refl('r1', last_refine_cluster_hash=h, last_refine_at=now),
        _refl('r2'),  # never refined
    ]
    assert MemoryRefineEngine._all_stamped_fresh(cluster, h) is False


def test_all_stamped_fresh_false_when_hash_mismatch():
    from memory.refine import MemoryRefineEngine
    now = datetime.now().isoformat()
    cluster = [
        _refl('r1', last_refine_cluster_hash='old_hash', last_refine_at=now),
        _refl('r2', last_refine_cluster_hash='new_hash', last_refine_at=now),
    ]
    assert MemoryRefineEngine._all_stamped_fresh(cluster, 'new_hash') is False


def test_all_stamped_fresh_false_when_any_stale():
    from memory.refine import MemoryRefineEngine
    from config import MEMORY_REFINE_REVISIT_AFTER_DAYS
    h = 'h'
    fresh = datetime.now().isoformat()
    stale = (datetime.now() - timedelta(days=MEMORY_REFINE_REVISIT_AFTER_DAYS + 5)).isoformat()
    cluster = [
        _refl('r1', last_refine_cluster_hash=h, last_refine_at=fresh),
        _refl('r2', last_refine_cluster_hash=h, last_refine_at=stale),
    ]
    assert MemoryRefineEngine._all_stamped_fresh(cluster, h) is False


def test_all_stamped_fresh_skips_fact_members():
    """Facts lack last_refine and must not break the skip decision."""
    from memory.refine import MemoryRefineEngine
    h = 'h'
    now = datetime.now().isoformat()
    cluster = [
        _refl('r1', last_refine_cluster_hash=h, last_refine_at=now),
        _fact('f1'),  # A fact without a stamp: skip it.
    ]
    assert MemoryRefineEngine._all_stamped_fresh(cluster, h) is True


# ── _cluster_starvation_key ──────────────────────────────────────────


def test_starvation_key_returns_min_non_fact_timestamp():
    from memory.refine import MemoryRefineEngine
    cluster = [
        _refl('r1', last_refine_at='2026-04-01T00:00:00'),
        _refl('r2', last_refine_at='2026-01-15T00:00:00'),
        _fact('f1', last_refine_at='2010-01-01T00:00:00'),  # ignored
    ]
    assert MemoryRefineEngine._cluster_starvation_key(cluster) == '2026-01-15T00:00:00'


def test_starvation_key_empty_string_when_any_unstamped():
    """Unstamped members are treated as hungriest (''); the entire cluster sorts first."""
    from memory.refine import MemoryRefineEngine
    cluster = [
        _refl('r1', last_refine_at='2026-04-01T00:00:00'),
        _refl('r2'),  # Missing last_refine_at -> ''.
    ]
    assert MemoryRefineEngine._cluster_starvation_key(cluster) == ''


def test_starvation_key_empty_when_all_facts():
    """An all-fact cluster (theoretically impossible) returns ''."""
    from memory.refine import MemoryRefineEngine
    cluster = [_fact('f1'), _fact('f2')]
    assert MemoryRefineEngine._cluster_starvation_key(cluster) == ''


@pytest.mark.parametrize('scoped', [False, True], ids=['private', 'scoped'])
@pytest.mark.parametrize('stamp', [1700000000, ['legacy'], {'at': 1}])
def test_non_string_refine_stamp_counts_as_unstamped(stamp, scoped):
    from memory.refine import MemoryRefineEngine
    from memory.scoped_refine import ScopedLiteRefineEngine

    cluster = [
        _persona('p1', last_refine_at='2026-01-15T00:00:00'),
        _persona('p2', last_refine_at=stamp),
    ]
    engine = ScopedLiteRefineEngine if scoped else MemoryRefineEngine
    assert engine._cluster_starvation_key(cluster) == ''


# ── _render_cluster ──────────────────────────────────────────────────


def test_render_cluster_persona_format():
    from memory.refine import MemoryRefineEngine
    out = MemoryRefineEngine._render_cluster([
        _persona('p1', text='主人住在东京'),
    ])
    assert '[0] (persona id=p1) 主人住在东京' in out


def test_render_cluster_reflection_includes_ontology():
    from memory.refine import MemoryRefineEngine
    out = MemoryRefineEngine._render_cluster([
        _refl('r1', text='主人喜欢咖啡', relation_type='preference', temporal_scope='pattern'),
    ])
    assert 'reflection id=r1' in out
    assert 'relation_type=preference' in out
    assert 'temporal_scope=pattern' in out


def test_render_cluster_fact_includes_importance():
    from memory.refine import MemoryRefineEngine
    out = MemoryRefineEngine._render_cluster([
        _fact('f1', text='主人今早喝了三杯咖啡', importance=7),
    ])
    assert 'fact id=f1' in out
    assert 'importance=7' in out


def test_render_cluster_skips_entries_missing_text_or_id():
    from memory.refine import MemoryRefineEngine
    out = MemoryRefineEngine._render_cluster([
        _refl('r1', text='valid'),
        _refl('r2', text=''),       # Missing text: skip.
        _refl('', text='no id'),    # Missing id: skip.
    ])
    assert out.count('\n') == 0  # Only the r1 row.
    assert 'valid' in out
    assert 'no id' not in out


# ── refine_pass embedding-disabled fallback ──────────────────────────


@pytest.mark.asyncio
async def test_refine_pass_noop_when_embedding_disabled():
    """Embedding service disabled: the entire pass is a noop, with zero LLM calls."""
    from unittest.mock import MagicMock, patch
    from memory.refine import MemoryRefineEngine

    cm = MagicMock()
    with patch('memory.refine.get_embedding_service') as mock_svc:
        svc = MagicMock()
        svc.is_disabled = MagicMock(return_value=True)
        mock_svc.return_value = svc
        engine = MemoryRefineEngine(cm)

        async def _never_call(*args, **kwargs):
            raise AssertionError("apply_fn should not be called when embedding disabled")

        result = await engine.refine_pass(
            candidates_by_entity={'master': [_refl('r1'), _refl('r2')]},
            apply_fn=_never_call,
            scope_label='test',
        )
    assert result == {
        'clusters_seen': 0,
        'clusters_skipped': 0,
        'clusters_resolved': 0,
        'clusters_failed': 0,
    }


@pytest.mark.asyncio
async def test_refine_pass_prioritizes_invalid_stamp_across_clusters(monkeypatch):
    from unittest.mock import AsyncMock, MagicMock, patch
    from memory.refine import MemoryRefineEngine

    with patch('memory.refine.get_embedding_service') as service:
        service.return_value.is_disabled.return_value = False
        engine = MemoryRefineEngine(MagicMock())

    stamped = [_refl('r1', last_refine_at='2026-01-15T00:00:00'), _fact('f1')]
    legacy = [_refl('r2', last_refine_at=1700000000), _fact('f2')]
    monkeypatch.setattr(engine, '_compute_clusters', lambda entries: [stamped, legacy])
    resolve = AsyncMock(return_value=True)
    monkeypatch.setattr(engine, '_resolve_cluster', resolve)

    result = await engine.refine_pass(
        {'master': stamped + legacy}, apply_fn=AsyncMock(), scope_label='test', max_clusters=1,
    )

    assert result['clusters_resolved'] == 1
    assert resolve.await_args.args[1] == legacy


@pytest.mark.asyncio
async def test_refine_pass_honors_explicit_cluster_budget(monkeypatch):
    from unittest.mock import AsyncMock, MagicMock, patch

    from memory.refine import MemoryRefineEngine

    with patch("memory.refine.get_embedding_service") as mock_svc:
        svc = MagicMock()
        svc.is_disabled.return_value = False
        mock_svc.return_value = svc
        engine = MemoryRefineEngine(MagicMock())

    clusters = [
        [_refl(f"r{i}a", text="a"), _refl(f"r{i}b", text="b")]
        for i in range(3)
    ]
    monkeypatch.setattr(engine, "_compute_clusters", lambda _entries: clusters)
    monkeypatch.setattr(engine, "_resolve_cluster", AsyncMock(return_value=True))

    result = await engine.refine_pass(
        {"master": [_refl("seed")]},
        apply_fn=AsyncMock(),
        scope_label="test",
        max_clusters=1,
    )

    assert result["clusters_resolved"] == 1
    assert engine._resolve_cluster.await_count == 1


@pytest.mark.asyncio
async def test_resolve_cluster_json_error_does_not_log_raw_memory_text(caplog, monkeypatch):
    """Malformed LLM JSON must emit only non-PII diagnostics without raw memory content."""
    import logging
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock
    from memory import thinking_llm
    from memory.refine import MemoryRefineEngine

    cm = MagicMock()
    cm.aget_model_api_config = AsyncMock(return_value={"model": "m", "api_key": "k", "base_url": "https://x"})
    engine = MemoryRefineEngine(cm)

    secret_payload = "not-json SENSITIVE_PERSONA_SECRET_TEXT"
    monkeypatch.setattr(
        thinking_llm,
        "ainvoke_thinking",
        AsyncMock(return_value=(SimpleNamespace(content=secret_payload), None)),
    )

    cluster = [_refl("r1", text="mem one"), _refl("r2", text="mem two")]
    with caplog.at_level(logging.WARNING):
        ok = await engine._resolve_cluster(
            "master",
            cluster,
            cluster_hash="abc123",
            apply_fn=AsyncMock(),
        )

    assert ok is False
    assert "SENSITIVE_PERSONA_SECRET_TEXT" not in caplog.text
    assert "cluster_hash=abc123" in caplog.text
    assert "JSONDecodeError" in caplog.text
    assert f"len={len(secret_payload)}" in caplog.text
    assert "sha1=" in caplog.text
