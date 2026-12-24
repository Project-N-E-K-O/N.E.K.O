"""Focused page-config / renderer snapshot ordering regressions."""

import asyncio
import copy
import importlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from main_routers.characters_router import crud
from utils.character_memory import _CharacterConfigMutationLock
from utils.cloudsave_runtime import MaintenanceModeError, bootstrap_local_cloudsave_environment
from utils.config_manager import ConfigManager


async def _wait_for_test_start(started: asyncio.Event, task: asyncio.Task, timeout: float = 1.0):
    try:
        await asyncio.wait_for(started.wait(), timeout=timeout)
    except asyncio.TimeoutError:
        if task.done():
            await task
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        raise



@pytest.mark.asyncio
async def test_revision_zero_snapshot_crossing_mutation_never_publishes_provisional_name(monkeypatch):
    lock = _CharacterConfigMutationLock()
    monkeypatch.setattr(crud, 'character_config_mutation_lock', lock)
    monkeypatch.setattr(crud, '_catgirl_switch_revision', 0)
    monkeypatch.setattr(crud, '_catgirl_switch_revision_target', '')

    await lock.acquire()
    try:
        data, name, revision, generation = await crud.read_current_catgirl_snapshot(
            AsyncMock(return_value=('payload', 'Provisional')), lambda value: value[1],
        )
    finally:
        lock.release()

    assert data is None
    assert (name, revision) == ('', 0)
    assert generation == 0
    assert crud._catgirl_switch_revision == 0
    assert crud._catgirl_switch_revision_target == ''


@pytest.mark.asyncio
async def test_snapshot_reports_generation_of_writer_that_caused_final_inconsistent_read(monkeypatch):
    lock = _CharacterConfigMutationLock()
    monkeypatch.setattr(crud, 'character_config_mutation_lock', lock)
    monkeypatch.setattr(crud, '_catgirl_switch_revision', 71)
    monkeypatch.setattr(crud, '_catgirl_switch_revision_target', 'A')
    reads = 0

    async def read():
        nonlocal reads
        reads += 1
        if reads == 1:
            await lock.acquire()
            crud._advance_current_catgirl_switch_revision('B')
            lock.release()  # generation 0 -> 1
            return ('payload', 'B')
        await lock.acquire()  # a later writer now owns generation 1
        return ('payload', 'C')

    try:
        data, name, revision, generation = await crud.read_current_catgirl_snapshot(
            read, lambda value: value[1],
        )
        assert data == ('payload', 'C')
        assert name == 'B'
        assert revision == crud._catgirl_switch_revision > 71
        assert generation == 1
        entered_wait = asyncio.Event()
        original_wait_for_release = lock.wait_for_release

        async def observed_wait_for_release(expected_generation):
            entered_wait.set()
            return await original_wait_for_release(expected_generation)

        monkeypatch.setattr(lock, 'wait_for_release', observed_wait_for_release)
        waiter = asyncio.create_task(crud.wait_for_current_catgirl_snapshot_settlement(generation))
        await asyncio.wait_for(entered_wait.wait(), timeout=1)
        await asyncio.sleep(0)
        assert waiter.done() is False
    finally:
        if lock.locked():
            lock.release()
    await asyncio.wait_for(waiter, timeout=1)


@pytest.mark.asyncio
async def test_page_config_only_model_boot_waits_for_snapshot_settlement_and_failure_keeps_defaults(monkeypatch):
    page_config = importlib.import_module('main_routers.config_router.page_config')
    manager = SimpleNamespace(aget_character_data=AsyncMock())
    snapshot = AsyncMock(return_value=(None, 'A', 0, 7))
    settlement = AsyncMock()
    monkeypatch.setattr(page_config, 'get_config_manager', lambda: manager)
    monkeypatch.setattr(page_config, 'read_current_catgirl_snapshot', snapshot)
    monkeypatch.setattr(page_config, 'wait_for_current_catgirl_snapshot_settlement', settlement)

    fast = await page_config.get_page_config(SimpleNamespace(headers={}))
    settlement.assert_not_awaited()
    assert fast['success'] is False
    assert fast['lanlan_name'] == 'A'
    assert fast['switch_revision'] == 0
    assert fast['autostart_csrf_token']
    assert fast['model_path'] == '' and fast['model_type'] == ''
    assert fast['master_name'] == '' and fast['master_display_name'] == ''

    snapshot.reset_mock()
    settlement.reset_mock()
    boot = await page_config.get_page_config(SimpleNamespace(headers={}), model_boot=True)
    assert boot['success'] is False
    settlement.assert_awaited_once_with(7)


@pytest.mark.asyncio
async def test_page_config_returns_committed_identity_while_lifecycle_mutation_is_suspended(monkeypatch):
    page_config = importlib.import_module('main_routers.config_router.page_config')
    lock = asyncio.Lock()
    # Simulate a saved, provisional B while a rename/delete waits on its memory service.
    manager = SimpleNamespace(
        aload_characters=AsyncMock(return_value={'当前猫娘': 'B'}),
        aget_character_data=AsyncMock(return_value=('master', 'B', {}, {'C': {}, 'B': {}}, {}, {}, {}, {}, {})),
    )
    monkeypatch.setattr(crud, 'character_config_mutation_lock', lock)
    monkeypatch.setattr(crud, '_catgirl_switch_revision', 7654)
    monkeypatch.setattr(crud, '_catgirl_switch_revision_target', 'C')
    monkeypatch.setattr(page_config, 'get_config_manager', lambda: manager)

    async def model(name, _item, _characters):
        return SimpleNamespace(body=json.dumps({'model_info': {'path': '/' + name}}).encode())

    monkeypatch.setattr(page_config, 'resolve_live2d_model_snapshot', model)
    async with lock:
        page = await asyncio.wait_for(page_config.get_page_config(SimpleNamespace(headers={})), timeout=1)

    assert (page['lanlan_name'], page['switch_revision'], page['model_path']) == ('C', 7654, '/C')
    assert crud._catgirl_switch_revision_target == 'C'


@pytest.mark.asyncio
@pytest.mark.parametrize("commit_rename", [False, True])
async def test_named_page_preview_reads_only_settled_registry(monkeypatch, commit_rename):
    page = importlib.import_module('main_routers.config_router.page_config')
    lock = _CharacterConfigMutationLock()
    waiting = asyncio.Event()
    active_name = 'A'
    profiles = {'A': {}, 'Preview': {}}
    monkeypatch.setattr(crud, 'character_config_mutation_lock', lock)
    monkeypatch.setattr(crud, '_catgirl_switch_revision', 82)
    monkeypatch.setattr(crud, '_catgirl_switch_revision_target', 'A')

    async def read(**_kwargs):
        return ('master', active_name, {}, copy.deepcopy(profiles), {}, {}, {}, {}, {})

    async def wait_for_release(generation):
        waiting.set()
        await original_wait(generation)

    async def model(name, _item, _characters):
        return SimpleNamespace(body=json.dumps({'model_info': {'path': '/' + name}}).encode())

    original_wait = lock.wait_for_release
    monkeypatch.setattr(lock, 'wait_for_release', wait_for_release)
    monkeypatch.setattr(page, 'get_config_manager', lambda: SimpleNamespace(aget_character_data=read))
    monkeypatch.setattr(page, 'resolve_live2d_model_snapshot', model)

    async with lock:
        # Renaming a non-current profile does not advance the global switch revision.
        profiles['Renamed'] = profiles.pop('Preview')
        preview = asyncio.create_task(page.get_page_config(SimpleNamespace(headers={}), lanlan_name='Renamed'))
        await _wait_for_test_start(waiting, preview)
        assert not preview.done(), 'an unsaved rename cannot bind a named preview'
        if not commit_rename:
            profiles['Preview'] = profiles.pop('Renamed')

    result = await asyncio.wait_for(preview, timeout=1)
    assert result['success'] is commit_rename
    assert result['model_path'] == ('/Renamed' if commit_rename else '')
    if commit_rename:
        assert (result['lanlan_name'], result['switch_revision']) == ('Renamed', 0)
    else:
        valid = await page.get_page_config(SimpleNamespace(headers={}), lanlan_name='Preview')
        assert (valid['success'], valid['lanlan_name'], valid['switch_revision'], valid['model_path']) == (True, 'Preview', 0, '/Preview')
    assert crud._catgirl_switch_revision == 82


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_read", ["[]", '{"猫娘": {}, "当前猫娘": "A"}', "missing"])
async def test_default_read_cannot_publish_switch_revision(tmp_path, monkeypatch, bad_read):
    page = importlib.import_module('main_routers.config_router.page_config')
    monkeypatch.setattr(ConfigManager, "_get_documents_directory", lambda *_: tmp_path)
    monkeypatch.setattr(ConfigManager, "_get_standard_data_directory_candidates", lambda *_: [tmp_path])
    monkeypatch.setattr(ConfigManager, "get_legacy_app_root_candidates", lambda *_: [])
    monkeypatch.setattr(ConfigManager, "_get_project_root", lambda *_: tmp_path)
    manager = ConfigManager("N.E.K.O")
    bootstrap_local_cloudsave_environment(manager)
    path = Path(manager.get_runtime_config_path("characters.json"))
    path.parent.mkdir(parents=True, exist_ok=True)
    source = json.dumps({'当前猫娘': 'A', '猫娘': {'A': {'_reserved': {'character_uid': 'a' * 32}}}}, ensure_ascii=False)
    path.write_text(source, encoding="utf-8")
    monkeypatch.setattr(page, 'get_config_manager', lambda: manager)
    monkeypatch.setattr(crud, 'character_config_mutation_lock', _CharacterConfigMutationLock())
    monkeypatch.setattr(crud, '_catgirl_switch_revision', 0)
    monkeypatch.setattr(crud, '_catgirl_switch_revision_target', '')
    monkeypatch.setattr(page, 'resolve_live2d_model_snapshot', AsyncMock(return_value=SimpleNamespace(
        body=b'{"model_info":{"path":"/A.model3.json"}}',
    )))

    first = await page.get_page_config(SimpleNamespace(headers={}))
    prior = first['switch_revision']
    assert first['success'] and first['lanlan_name'] == 'A' and prior > 0
    if bad_read == 'missing':
        path.unlink()
    else:
        path.write_text(bad_read, encoding='utf-8')

    failed = await page.get_page_config(SimpleNamespace(headers={}), model_boot=True)
    assert (failed['success'], failed['lanlan_name'], failed['switch_revision'], failed['model_path']) == (False, 'A', prior, '')
    assert failed['autostart_csrf_token']
    assert (crud._catgirl_switch_revision_target, crud._catgirl_switch_revision) == ('A', prior)
    if bad_read == 'missing':
        assert not path.exists()
    else:
        assert path.read_text(encoding='utf-8') == bad_read

    path.write_text(source, encoding='utf-8')
    restored = await page.get_page_config(SimpleNamespace(headers={}))
    assert (restored['success'], restored['lanlan_name'], restored['switch_revision'], restored['model_path']) == (
        True, 'A', prior, '/A.model3.json',
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(('settings', 'legacy', 'expected'), [
    ({'idle_animation': [None, 42, '  ', '/first.vmd', '/second.vmd']}, {}, '/first.vmd'),
    ({'idle_animation': '/single.vmd'}, {}, '/single.vmd'),
    ({'idle_animation': None}, {'mmd_idle_animation': '/stale.vmd'}, ''),
    ({}, {'mmd_idle_animations': ['/list.vmd'], 'mmd_idle_animation': '/old.vmd'}, '/list.vmd'),
    ({}, {'mmd_idle_animation': '/old.vmd'}, '/old.vmd'),
    ({}, {}, ''),
])
async def test_named_mmd_page_returns_only_the_requested_models_first_idle(monkeypatch, settings, legacy, expected):
    page = importlib.import_module('main_routers.config_router.page_config')
    roles = {
        'A': {'model_type': 'live3d', '_reserved': {'avatar': {
            'mmd': {'model_path': '/A.pmx', 'idle_animation': ['/A.vmd']},
        }}},
        'B': {'model_type': 'live3d', **legacy, '_reserved': {'avatar': {
            'mmd': {'model_path': '/B.pmx', **settings},
        }}},
        'C': {'model_type': 'live3d', 'live3d_sub_type': 'vrm', 'vrm': '/C.vrm',
              'mmd_idle_animation': '/stale.vmd'},
    }
    snapshot = (('master', 'A', {}, roles), 'A', 5, 0)
    monkeypatch.setattr(page, 'get_config_manager', lambda: SimpleNamespace())
    monkeypatch.setattr(page, 'read_current_catgirl_snapshot', AsyncMock(return_value=snapshot))
    monkeypatch.setattr(page, '_resolve_mmd_path', lambda path, *_args: path)
    monkeypatch.setattr(page, '_resolve_vrm_path', lambda path, *_args: path)

    named = await page.get_page_config(SimpleNamespace(headers={}), lanlan_name='B')
    assert (named['model_path'], named['mmd_idle_animation']) == ('/B.pmx', expected)
    assert 'mmd_idle_animations' not in named
    assert '/A.vmd' not in json.dumps(named)
    for name, path in [('', '/A.pmx'), ('C', '/C.vrm')]:
        other = await page.get_page_config(SimpleNamespace(headers={}), lanlan_name=name)
        assert other['model_path'] == path
        assert 'mmd_idle_animation' not in other


@pytest.mark.asyncio
async def test_page_snapshot_rereads_config_after_revision_changes_during_read(monkeypatch):
    page_config = importlib.import_module('main_routers.config_router.page_config')
    lock = asyncio.Lock()
    first_started, release_first = asyncio.Event(), asyncio.Event()
    reads = 0

    def payload(path):
        role = {
            'model_type': 'live3d',
            'live3d_sub_type': 'mmd',
            '_reserved': {'avatar': {'model_type': 'live3d', 'live3d_sub_type': 'mmd', 'mmd': {'model_path': path}}},
        }
        return ('master', 'B', {}, {'B': role}, {}, {}, {}, {}, {})

    async def character_data(**_kwargs):
        nonlocal reads
        reads += 1
        if reads == 1:
            first_started.set()
            await release_first.wait()
            return payload('/old-B.pmx')
        return payload('/new-B.pmx')

    manager = SimpleNamespace(aget_character_data=character_data)
    monkeypatch.setattr(crud, 'character_config_mutation_lock', lock)
    monkeypatch.setattr(crud, '_catgirl_switch_revision', 71)
    monkeypatch.setattr(crud, '_catgirl_switch_revision_target', 'A')
    monkeypatch.setattr(page_config, 'get_config_manager', lambda: manager)
    monkeypatch.setattr(page_config, '_resolve_mmd_path', lambda path, *_args: path)

    job = asyncio.create_task(page_config.get_page_config(SimpleNamespace(headers={})))
    await _wait_for_test_start(first_started, job)
    async with lock:
        revision = crud._advance_current_catgirl_switch_revision('B')
        release_first.set()
        await asyncio.sleep(0)
    page = await job

    assert reads >= 2
    assert (page['lanlan_name'], page['switch_revision'], page['model_path']) == ('B', revision, '/new-B.pmx')


@pytest.mark.asyncio
async def test_snapshot_settlement_does_not_wait_for_a_later_unrelated_writer(monkeypatch):
    lock = _CharacterConfigMutationLock()
    monkeypatch.setattr(crud, 'character_config_mutation_lock', lock)

    await lock.acquire()
    observed_generation = lock.generation
    lock.release()
    await lock.acquire()  # unrelated writer acquired after the observed mutation settled
    try:
        await asyncio.wait_for(
            crud.wait_for_current_catgirl_snapshot_settlement(observed_generation),
            timeout=2.0,
        )
    finally:
        lock.release()


@pytest.mark.asyncio
async def test_page_config_uses_the_live2d_asset_from_its_committed_identity_snapshot(monkeypatch):
    page = importlib.import_module('main_routers.config_router.page_config')
    model = importlib.import_module('main_routers.characters_router.live2d_models')
    workshop = importlib.import_module('main_routers.workshop_router')
    lock = asyncio.Lock()
    monkeypatch.setattr(crud, 'character_config_mutation_lock', lock)
    monkeypatch.setattr(crud, '_catgirl_switch_revision', 71)
    monkeypatch.setattr(crud, '_catgirl_switch_revision_target', 'A')
    paths = {name: f'/static/{name}/{name}.model3.json' for name in ('oldcard', 'newcard')}
    registry = {'A': {'model_type': 'live2d', 'live2d': paths['oldcard']},
                'D': {'model_type': 'live2d', 'live2d': paths['newcard']}}

    async def page_read(**_kwargs):
        return ('master', 'A', {}, copy.deepcopy(registry), {}, {}, {}, {}, {})

    async def model_read():
        # An independently read registry may already have committed A -> C
        # and reused the name A for another profile. Both paths are real.
        async with lock:
            registry['C'] = registry.pop('A')
            crud._advance_current_catgirl_switch_revision('C')
            registry['A'] = registry.pop('D')
            crud._advance_current_catgirl_switch_revision('A')
        return {'当前猫娘': 'A', '猫娘': copy.deepcopy(registry)}

    manager = SimpleNamespace(aget_character_data=page_read, aload_characters=model_read)
    monkeypatch.setattr(page, 'get_config_manager', lambda: manager)
    monkeypatch.setattr(model, 'get_config_manager', lambda: manager)
    monkeypatch.setattr(model, 'find_models', lambda: [
        {'name': name, 'path': path, 'source': 'static'} for name, path in paths.items()
    ])
    monkeypatch.setattr(workshop, 'get_subscribed_workshop_items', AsyncMock(return_value={'success': True, 'items': []}))

    result = await page.get_page_config(SimpleNamespace(headers={}))
    assert result['success'] is True
    assert (result['lanlan_name'], result['switch_revision'], result['model_path']) == ('A', 71, paths['oldcard'])


@pytest.mark.asyncio
@pytest.mark.parametrize('scenario', ['invalid_current', 'unrelated_legacy', 'selected_legacy', 'unknown_preview'])
async def test_page_snapshot_requires_only_its_selected_persisted_card(tmp_path, monkeypatch, scenario):
    page = importlib.import_module('main_routers.config_router.page_config')
    monkeypatch.setattr(ConfigManager, '_get_documents_directory', lambda *_: tmp_path)
    monkeypatch.setattr(ConfigManager, '_get_standard_data_directory_candidates', lambda *_: [tmp_path])
    monkeypatch.setattr(ConfigManager, 'get_legacy_app_root_candidates', lambda *_: [])
    monkeypatch.setattr(ConfigManager, '_get_project_root', lambda *_: tmp_path)
    manager = ConfigManager("N.E.K.O")
    bootstrap_local_cloudsave_environment(manager)
    path = Path(manager.get_runtime_config_path('characters.json'))
    path.parent.mkdir(parents=True, exist_ok=True)

    def card(name, identity):
        return {'_reserved': {'character_id': identity, 'avatar': {
            'model_type': 'live2d', 'live2d': {'model_path': f'/static/{name}/{name}.model3.json'},
        }}}

    current = 'No longer registered' if scenario == 'invalid_current' else 'A'
    a, b = card('A', 'character_' + 'a' * 32), card('B', 'character_' + 'b' * 32)
    if scenario == 'unrelated_legacy':
        b['_reserved'].pop('character_id')
    elif scenario == 'selected_legacy':
        a['_reserved'].pop('character_id')
    raw = json.dumps({'当前猫娘': current, '猫娘': {'A': a, 'B': b}}, ensure_ascii=False)
    path.write_text(raw, encoding='utf-8')
    def refuse_save(*_args, **_kwargs):
        raise OSError('registry is currently read only')
    # save_characters is synchronous; do not substitute an async success.
    writes = []
    def checked_save(*args, **kwargs):
        writes.append(True)
        refuse_save(*args, **kwargs)
    monkeypatch.setattr(manager, 'save_characters', checked_save)
    monkeypatch.setattr(page, 'get_config_manager', lambda: manager)
    monkeypatch.setattr(crud, 'character_config_mutation_lock', _CharacterConfigMutationLock())
    monkeypatch.setattr(crud, '_catgirl_switch_revision', 0)
    monkeypatch.setattr(crud, '_catgirl_switch_revision_target', '')

    async def resolve(name, _item, registry):
        model = registry['猫娘'][name]['_reserved']['avatar']['live2d']['model_path']
        return SimpleNamespace(body=json.dumps({'model_info': {'path': model}}).encode())
    monkeypatch.setattr(page, 'resolve_live2d_model_snapshot', resolve)
    awaitable = page.get_page_config(SimpleNamespace(headers={}), lanlan_name={
        'invalid_current': 'B', 'unknown_preview': 'Missing',
    }.get(scenario, ''), model_boot=True)
    payload = await awaitable
    assert path.read_text(encoding='utf-8') == raw
    if scenario == 'invalid_current':
        assert (payload['success'], payload['lanlan_name'], payload['switch_revision'], payload['model_path']) == (
            True, 'B', 0, '/static/B/B.model3.json',
        )
        assert (crud._catgirl_switch_revision_target, crud._catgirl_switch_revision) == ('', 0)
        assert not writes
    elif scenario == 'unrelated_legacy':
        assert (payload['success'], payload['lanlan_name'], payload['model_path']) == (
            True, 'A', '/static/A/A.model3.json',
        )
        assert payload['switch_revision'] > 0
        assert not writes
    else:
        assert payload['success'] is False and payload['model_path'] == ''
        assert crud._catgirl_switch_revision == 0
        assert bool(writes) == (scenario == 'selected_legacy')


@pytest.mark.asyncio
@pytest.mark.parametrize('allow_write', [True, False])
async def test_unnamed_page_repairs_settled_invalid_current_without_replacing_registry(
    tmp_path, monkeypatch, allow_write,
):
    page = importlib.import_module('main_routers.config_router.page_config')
    monkeypatch.setattr(ConfigManager, '_get_documents_directory', lambda *_: tmp_path)
    monkeypatch.setattr(ConfigManager, '_get_standard_data_directory_candidates', lambda *_: [tmp_path])
    monkeypatch.setattr(ConfigManager, 'get_legacy_app_root_candidates', lambda *_: [])
    monkeypatch.setattr(ConfigManager, '_get_project_root', lambda *_: tmp_path)
    manager = ConfigManager("N.E.K.O")
    bootstrap_local_cloudsave_environment(manager)
    path = Path(manager.get_runtime_config_path('characters.json'))
    path.parent.mkdir(parents=True, exist_ok=True)

    def card(name, identity=None):
        reserved = {'avatar': {'model_type': 'live2d', 'live2d': {'model_path': f'/static/{name}.model3.json'}}}
        if identity:
            reserved['character_id'] = identity
        return {'_reserved': reserved}

    original = {
        '当前猫娘': 'Deleted',
        '猫娘': {
            'Legacy': card('Legacy'),
            'Duplicate1': card('Duplicate1', 'character_' + 'd' * 32),
            'Duplicate2': card('Duplicate2', 'character_' + 'd' * 32),
            'A': card('A', 'character_' + 'a' * 32),
            'B': card('B', 'character_' + 'b' * 32),
        },
    }
    raw = json.dumps(original, ensure_ascii=False)
    path.write_text(raw, encoding='utf-8')
    lock = _CharacterConfigMutationLock()
    monkeypatch.setattr(crud, 'character_config_mutation_lock', lock)
    monkeypatch.setattr(crud, '_catgirl_switch_revision', 0)
    monkeypatch.setattr(crud, '_catgirl_switch_revision_target', '')
    monkeypatch.setattr(page, 'get_config_manager', lambda: manager)
    writes = []
    save = manager.save_characters

    def observe_save(data, *args, **kwargs):
        assert lock.locked(), 'a GET cannot repair a registry during a lifecycle write'
        assert not crud._catgirl_switch_revision, 'the fallback is not committed before saving it'
        writes.append(copy.deepcopy(data))
        if not allow_write:
            raise MaintenanceModeError('read_only', operation='save', target='characters.json')
        return save(data, *args, **kwargs)

    async def resolve(name, _item, registry):
        model = registry['猫娘'][name]['_reserved']['avatar']['live2d']['model_path']
        return SimpleNamespace(body=json.dumps({'model_info': {'path': model}}).encode())

    monkeypatch.setattr(manager, 'save_characters', observe_save)
    monkeypatch.setattr(page, 'resolve_live2d_model_snapshot', resolve)
    named = await page.get_page_config(SimpleNamespace(headers={}), lanlan_name='B', model_boot=True)
    assert (named['success'], named['lanlan_name'], named['switch_revision']) == (True, 'B', 0)
    token = await page.get_page_config(SimpleNamespace(headers={}))
    assert not token['success'] and token['autostart_csrf_token']
    assert not writes and path.read_text(encoding='utf-8') == raw

    async with lock:
        observed = await asyncio.wait_for(page.get_page_config(SimpleNamespace(headers={})), timeout=1)
        assert not observed['success'] and not observed['model_path']
        assert not writes and path.read_text(encoding='utf-8') == raw

    home = await page.get_page_config(SimpleNamespace(headers={}), model_boot=True)
    expected = {**original, '当前猫娘': 'A'}
    assert writes == [expected], 'skip unverified cards without discarding them'
    if allow_write:
        assert (home['success'], home['lanlan_name'], home['model_path']) == (True, 'A', '/static/A.model3.json')
        assert home['switch_revision'] == crud._catgirl_switch_revision > 0
        assert json.loads(path.read_text(encoding='utf-8')) == expected
        # The pointer repair must not prime the full validation cache with raw cards.
        monkeypatch.setattr(manager, 'save_characters', save)
        profiles = manager.load_characters(require_authoritative=True)['猫娘']
        assert profiles['Legacy']['_reserved']['character_id']
        assert profiles['Duplicate1']['_reserved']['character_id'] != profiles['Duplicate2']['_reserved']['character_id']
    else:
        assert (home['success'], home['switch_revision'], home['model_path']) == (False, 0, '')
        assert not crud._catgirl_switch_revision and path.read_text(encoding='utf-8') == raw


@pytest.mark.asyncio
async def test_current_pointer_repair_does_not_release_lifecycle_lock_on_request_cancellation(monkeypatch):
    lock = _CharacterConfigMutationLock()
    monkeypatch.setattr(crud, 'character_config_mutation_lock', lock)
    monkeypatch.setattr(crud, '_catgirl_switch_revision', 0)
    monkeypatch.setattr(crud, '_catgirl_switch_revision_target', '')
    entered, finish = asyncio.Event(), asyncio.Event()

    async def repair():
        entered.set()
        await finish.wait()
        return 'A'

    manager = SimpleNamespace(arepair_invalid_page_current=repair)
    request = asyncio.create_task(crud.try_repair_page_current_catgirl(manager))
    await _wait_for_test_start(entered, request)
    try:
        request.cancel()
        await asyncio.sleep(0)
        assert lock.locked() and not request.done()
        assert await crud.try_repair_page_current_catgirl(manager) is False
        assert crud._catgirl_switch_revision == 0
    finally:
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await request
    assert not lock.locked()
    assert crud._catgirl_switch_revision_target == 'A' and crud._catgirl_switch_revision > 0
