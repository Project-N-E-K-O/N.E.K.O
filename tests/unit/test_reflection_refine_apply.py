# -*- coding: utf-8 -*-
"""Phase A-3: ReflectionEngine.apply_refine_actions: immutable facts and the four-field set.

Facts in clusters are read-only information sources; reject all split / discard / modify actions targeting fact IDs.
A fact listed among a merge's source_ids is read as one of its absorbed facts.
Facts may be absorbed_from_fact_ids for merge / modify, with their information entering the result's
source_fact_ids."""
from __future__ import annotations

from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def _mock_cm(tmpdir):
    cm = MagicMock()
    cm.memory_dir = tmpdir
    cm.aget_character_data = AsyncMock(return_value=(
        "主人", "小天", {}, {}, {"human": "主人", "system": "SYS"}, {}, {}, {}, {},
    ))
    cm.get_character_data = MagicMock(return_value=(
        "主人", "小天", {}, {}, {"human": "主人", "system": "SYS"}, {}, {}, {}, {},
    ))
    cm.get_model_api_config = MagicMock(return_value={
        "model": "fake", "base_url": "http://fake", "api_key": "sk-fake",
    })
    return cm


def _install(tmpdir):
    from memory.event_log import EventLog
    from memory.facts import FactStore
    from memory.persona import PersonaManager
    from memory.reflection import ReflectionEngine

    cm = _mock_cm(tmpdir)
    with patch("memory.event_log.get_config_manager", return_value=cm), \
         patch("memory.persona.manager.get_config_manager", return_value=cm), \
         patch("memory.facts.get_config_manager", return_value=cm), \
         patch("memory.reflection.manager.get_config_manager", return_value=cm):
        event_log = EventLog()
        fact_store = FactStore()
        pm = PersonaManager(event_log=event_log)
        engine = ReflectionEngine(fact_store=fact_store, persona_manager=pm)
        event_log._config_manager = cm
        fact_store._config_manager = cm
        pm._config_manager = cm
        engine._config_manager = cm
    return engine


async def _seed_refl(engine, name, **kw):
    refls = await engine.aload_reflections(name)
    refl = engine._normalize_reflection({
        'id': kw.get('id', 'r_test'),
        'text': kw.get('text', 'text'),
        'entity': kw.get('entity', 'master'),
        'status': kw.get('status', 'pending'),
        'source_fact_ids': kw.get('source_fact_ids', []),
        'created_at': datetime.now().isoformat(),
        'relation_type': kw.get('relation_type'),
        'temporal_scope': kw.get('temporal_scope'),
    })
    refls.append(refl)
    await engine.asave_reflections(name, refls)
    return refl


def _annot_refl(r, entity='master'):
    from memory.refine import annotate_entry
    return annotate_entry(r, type_='reflection', entity=entity)


def _annot_fact(fid, text='fact text', importance=5, entity='master'):
    from memory.refine import annotate_entry
    return annotate_entry(
        {'id': fid, 'text': text, 'importance': importance},
        type_='fact', entity=entity,
    )


@pytest.mark.asyncio
async def test_fact_cannot_be_split_source(tmp_path):
    engine = _install(str(tmp_path))
    cluster = [
        _annot_fact('f_immutable'),
        _annot_refl(await _seed_refl(engine, "小天", id='r1', text='r')),
    ]
    actions = [{
        'action': 'split',
        'source_id': 'f_immutable',
        'produce': [{'text': 'A'}, {'text': 'B'}],
    }]
    applied = await engine.apply_refine_actions("小天", "master", cluster, actions, 'h1')
    assert applied == 0


@pytest.mark.asyncio
async def test_fact_cannot_be_modify_source(tmp_path):
    engine = _install(str(tmp_path))
    cluster = [
        _annot_fact('f_immutable'),
        _annot_refl(await _seed_refl(engine, "小天", id='r1', text='r')),
    ]
    actions = [{
        'action': 'modify',
        'source_id': 'f_immutable',
        'produce': {'text': 'rewritten'},
        'reason': 'x',
    }]
    applied = await engine.apply_refine_actions("小天", "master", cluster, actions, 'h1b')
    assert applied == 0


@pytest.mark.asyncio
async def test_fact_cannot_be_discard_source(tmp_path):
    engine = _install(str(tmp_path))
    cluster = [
        _annot_fact('f_immutable'),
        _annot_refl(await _seed_refl(engine, "小天", id='r1', text='r')),
    ]
    actions = [{
        'action': 'discard',
        'source_id': 'f_immutable',
        'reason': 'noise',
    }]
    applied = await engine.apply_refine_actions("小天", "master", cluster, actions, 'h1c')
    assert applied == 0


@pytest.mark.asyncio
async def test_merge_reads_a_listed_fact_as_absorbed(tmp_path):
    """A fact among a merge's source_ids is an information source: the merge
    applies with the fact absorbed, and the fact itself is never consumed."""
    engine = _install(str(tmp_path))
    r1 = await _seed_refl(engine, "小天", id='r1', text='r1')
    r2 = await _seed_refl(engine, "小天", id='r2', text='r2')
    cluster = [
        _annot_refl(r1),
        _annot_refl(r2),
        _annot_fact('f1'),
    ]
    actions = [{
        'action': 'merge',
        'source_ids': ['r1', 'r2', 'f1'],
        'produce': {'text': 'merged'},
    }]
    applied = await engine.apply_refine_actions("小天", "master", cluster, actions, 'h2')
    assert applied == 1
    refls = await engine.aload_reflections("小天")
    ids = [r.get('id') for r in refls]
    assert 'r1' not in ids and 'r2' not in ids
    merged = next(r for r in refls if r.get('text') == 'merged')
    assert 'f1' in merged['source_fact_ids']


@pytest.mark.asyncio
async def test_modify_absorbs_fact_into_source_fact_ids(tmp_path):
    engine = _install(str(tmp_path))
    r1 = await _seed_refl(
        engine, "小天", id='r1', text='old',
        source_fact_ids=['existing_fact'],
    )
    cluster = [
        _annot_refl(r1),
        _annot_fact('f_new', 'fact info'),
    ]
    actions = [{
        'action': 'modify',
        'source_id': 'r1',
        'absorbed_from_fact_ids': ['f_new'],
        'produce': {'text': 'new text'},
        'reason': '吸收 f_new 后表述更准',
    }]
    applied = await engine.apply_refine_actions("小天", "master", cluster, actions, 'h3')
    assert applied == 1
    refls = await engine.aload_reflections("小天")
    target = next(r for r in refls if r.get('id') == 'r1')
    assert target['text'] == 'new text'
    assert 'existing_fact' in target['source_fact_ids']
    assert 'f_new' in target['source_fact_ids']
    # Text changed: clear all three embedding fields.
    assert target['embedding'] is None
    assert target['embedding_text_sha256'] is None
    assert target['embedding_model_id'] is None
    # Record modification_history.
    mh = target.get('modification_history') or []
    assert mh and mh[-1]['reason'] == '吸收 f_new 后表述更准'
    assert mh[-1]['absorbed_fact_ids'] == ['f_new']


@pytest.mark.asyncio
async def test_merge_with_absorbed_fact_ids_combines_sources(tmp_path):
    engine = _install(str(tmp_path))
    r1 = await _seed_refl(engine, "小天", id='r1', text='a', source_fact_ids=['f_old_1'])
    r2 = await _seed_refl(engine, "小天", id='r2', text='b', source_fact_ids=['f_old_2'])
    cluster = [
        _annot_refl(r1),
        _annot_refl(r2),
        _annot_fact('f_new', 'extra info'),
    ]
    actions = [{
        'action': 'merge',
        'source_ids': ['r1', 'r2'],
        'absorbed_from_fact_ids': ['f_new'],
        'produce': {
            'text': 'merged',
            'relation_type': 'preference',
            'temporal_scope': 'pattern',
        },
    }]
    applied = await engine.apply_refine_actions("小天", "master", cluster, actions, 'h4')
    assert applied == 1
    refls = await engine.aload_reflections("小天")
    target = next(r for r in refls if r.get('text') == 'merged')
    assert set(target['source_fact_ids']) == {'f_old_1', 'f_old_2', 'f_new'}
    assert target['relation_type'] == 'preference'
    assert target['temporal_scope'] == 'pattern'
    ids = [r.get('id') for r in refls]
    assert 'r1' not in ids and 'r2' not in ids


@pytest.mark.asyncio
async def test_discard_reflection_removes_it(tmp_path):
    engine = _install(str(tmp_path))
    r1 = await _seed_refl(engine, "小天", id='r1', text='discard me')
    cluster = [_annot_refl(r1)]
    actions = [{'action': 'discard', 'source_id': 'r1', 'reason': 'noise'}]
    applied = await engine.apply_refine_actions("小天", "master", cluster, actions, 'h5')
    assert applied == 1
    refls = await engine.aload_reflections("小天")
    assert all(r.get('id') != 'r1' for r in refls)


@pytest.mark.asyncio
async def test_all_malformed_actions_does_not_stamp_reflection(tmp_path):
    """Codex P2 fix: if every nonempty action is rejected (including invalid source_id targeting a fact),
    applied=0 without stamping, allowing a retry next round."""
    engine = _install(str(tmp_path))
    r1 = await _seed_refl(engine, "小天", id='r_keep', text='kept')
    cluster = [_annot_refl(r1), _annot_fact('f_ctx')]
    actions = [
        {'action': 'split', 'source_id': 'f_ctx',  # Facts cannot be split.
         'produce': [{'text': 'a'}, {'text': 'b'}]},
        {'action': 'invent_an_action', 'source_id': 'r_keep'},
    ]
    applied = await engine.apply_refine_actions("小天", "master", cluster, actions, 'h_bad')
    assert applied == 0
    refls = await engine.aload_reflections("小天")
    target = next(r for r in refls if r.get('id') == 'r_keep')
    assert target.get('last_refine_cluster_hash') is None
    assert target.get('last_refine_at') is None


@pytest.mark.asyncio
async def test_empty_actions_still_stamps_cluster_reflections(tmp_path):
    """Codex P1 fix: even LLM [] (noop) must stamp every reflection in the cluster
    (skipping facts), or cron reviews it again next round."""
    engine = _install(str(tmp_path))
    r1 = await _seed_refl(engine, "小天", id='r_a', text='one')
    r2 = await _seed_refl(engine, "小天", id='r_b', text='two')
    cluster = [_annot_refl(r1), _annot_refl(r2), _annot_fact('f_ctx')]
    applied = await engine.apply_refine_actions("小天", "master", cluster, [], 'h_noop')
    assert applied == 0
    refls = await engine.aload_reflections("小天")
    by_id = {r.get('id'): r for r in refls}
    assert by_id['r_a']['last_refine_cluster_hash'] == 'h_noop'
    assert by_id['r_b']['last_refine_cluster_hash'] == 'h_noop'
    assert by_id['r_a']['last_refine_at'] and by_id['r_b']['last_refine_at']


@pytest.mark.asyncio
async def test_split_and_merge_preserve_disputation_sub_zero_days_and_signal_clocks(tmp_path):
    """Split and merge must preserve disputation, sub_zero_days, and signal/increment clocks."""
    engine = _install(str(tmp_path))
    disputed = await _seed_refl(engine, "小天", id='r_disp', text='disputed claim')
    disputed.update(
        reinforcement=1.0,
        disputation=4.0,
        sub_zero_days=5,
        rein_last_signal_at='2026-04-01T10:00:00',
        disp_last_signal_at='2026-04-05T10:00:00',
        sub_zero_last_increment_date='2026-04-06',
    )
    peer = await _seed_refl(engine, "小天", id='r_peer', text='peer claim')
    peer.update(
        reinforcement=2.0,
        disputation=1.0,
        sub_zero_days=2,
        rein_last_signal_at='2026-04-03T10:00:00',
        disp_last_signal_at='2026-04-02T10:00:00',
        sub_zero_last_increment_date='2026-04-04',
    )
    await engine.asave_reflections("小天", [disputed, peer])

    # Split disputed reflection into two pieces.
    split_cluster = [_annot_refl(disputed)]
    split_actions = [{
        'action': 'split',
        'source_id': 'r_disp',
        'produce': [{'text': 'split part 1'}, {'text': 'split part 2'}],
    }]
    assert await engine.apply_refine_actions("小天", "master", split_cluster, split_actions, 'h_split') == 1
    refls = await engine.aload_reflections("小天")
    parts = [r for r in refls if r['text'].startswith('split part')]
    assert len(parts) == 2
    for part in parts:
        assert part['reinforcement'] == pytest.approx(0.5)
        assert part['disputation'] == pytest.approx(2.0)
        assert part['sub_zero_days'] == 5
        assert part['rein_last_signal_at'] == '2026-04-01T10:00:00'
        assert part['disp_last_signal_at'] == '2026-04-05T10:00:00'
        assert part['sub_zero_last_increment_date'] == '2026-04-06'

    # Merge split part 1 with peer.
    p1 = parts[0]
    merge_cluster = [_annot_refl(p1), _annot_refl(peer)]
    merge_actions = [{
        'action': 'merge',
        'source_ids': [p1['id'], 'r_peer'],
        'produce': {'text': 'merged disputed'},
    }]
    assert await engine.apply_refine_actions("小天", "master", merge_cluster, merge_actions, 'h_merge') == 1
    merged = next(r for r in await engine.aload_reflections("小天") if r['text'] == 'merged disputed')
    assert merged['reinforcement'] == pytest.approx(2.0)
    assert merged['disputation'] == pytest.approx(2.0)
    # The archive countdown follows the liveliest source (5 vs 2), so a
    # merge is not archived on the next day by its stalest source.
    assert merged['sub_zero_days'] == 2
    assert merged['rein_last_signal_at'] == '2026-04-03T10:00:00'
    assert merged['disp_last_signal_at'] == '2026-04-05T10:00:00'
    # The countdown's debounce date comes with the count (the peer's).
    assert merged['sub_zero_last_increment_date'] == '2026-04-04'


@pytest.mark.asyncio
async def test_merge_preserves_negative_reinforcement_and_sub_zero_archive_countdown(tmp_path):
    """Merging reflections with negative reinforcement must keep the true max rather than clamping to 0."""
    from memory.evidence import maybe_mark_sub_zero

    engine = _install(str(tmp_path))
    r1 = await _seed_refl(engine, "小天", id='r_neg_1', text='ignored once')
    r1.update(
        reinforcement=-0.4,
        disputation=0.0,
        rein_last_signal_at='2026-04-01T10:00:00',
    )
    r2 = await _seed_refl(engine, "小天", id='r_neg_2', text='ignored less')
    r2.update(
        reinforcement=-0.2,
        disputation=0.0,
        rein_last_signal_at='2026-04-02T10:00:00',
    )
    await engine.asave_reflections("小天", [r1, r2])

    merge_cluster = [_annot_refl(r1), _annot_refl(r2)]
    merge_actions = [{
        'action': 'merge',
        'source_ids': ['r_neg_1', 'r_neg_2'],
        'produce': {'text': 'merged negative'},
    }]
    assert await engine.apply_refine_actions("小天", "master", merge_cluster, merge_actions, 'h_neg') == 1
    merged = next(r for r in await engine.aload_reflections("小天") if r['text'] == 'merged negative')
    assert merged['reinforcement'] == pytest.approx(-0.2)
    assert merged['disputation'] == 0.0
    assert maybe_mark_sub_zero(merged, datetime(2026, 4, 10, 12, 0, 0)) is True
    assert merged['sub_zero_days'] == 1
