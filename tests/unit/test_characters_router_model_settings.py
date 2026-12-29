import asyncio
import copy
import importlib
import json

import pytest

from config import CHARACTER_RESERVED_FIELDS

characters_router_module = importlib.import_module('main_routers.characters_router.live2d_models')
characters_crud_module = importlib.import_module('main_routers.characters_router.crud')
from main_routers.config_router import _get_live3d_sub_type
from utils.config_manager import delete_reserved, flatten_reserved, get_reserved, migrate_catgirl_reserved, set_reserved


def _single_saved_catgirl(saved):
    catgirl_group = next(value for value in saved.values() if isinstance(value, dict) and value)
    return next(iter(catgirl_group.values()))


class DummyRequest:
    def __init__(self, payload):
        self._payload = payload

    async def json(self):
        return self._payload


class DummyConfigManager:
    def __init__(self, characters):
        self.characters = copy.deepcopy(characters)
        self.saved_characters = None

    def load_characters(self):
        return copy.deepcopy(self.characters)

    async def aload_characters(self, character_json_path=None):
        return copy.deepcopy(self.characters)

    def save_characters(self, characters, character_json_path=None):
        self.saved_characters = copy.deepcopy(characters)
        self.characters = copy.deepcopy(characters)

    async def asave_characters(self, characters, character_json_path=None):
        self.save_characters(characters, character_json_path)


@pytest.mark.asyncio
async def test_pngtuber_retry_uses_save_root_and_file_priority(monkeypatch, tmp_path):
    idle = '/workshop/123/images/idle.png'
    cfg = DummyConfigManager({'猫娘': {'B': {'_reserved': {'avatar': {'pngtuber': {'idle_image': idle}}}}}})
    cfg.workshop_dir = tmp_path / 'primary'
    extra = tmp_path / 'extra' / '123'
    extra.mkdir(parents=True)
    (extra / 'metadata.json').write_text('{}')
    monkeypatch.setattr(characters_router_module, 'get_config_manager', lambda: cfg)

    async def probe():
        response = await characters_router_module.get_pngtuber_metadata_for_retry('B')
        assert response.status_code == 200
        return json.loads(response.body)['metadata']

    assert await probe() == ''
    cfg.characters['猫娘']['B'] = {}
    response = await characters_router_module.get_pngtuber_metadata_for_retry('B', idle)
    assert json.loads(response.body) == {'success': True, 'idle_image': idle, 'metadata': ''}
    cfg.characters['猫娘']['B'] = {'pngtuber': {'idle_image': idle}}
    root = cfg.workshop_dir / '123'
    root.mkdir(parents=True)
    for filename in ('metadata.json', 'metadata.pngtuber-plus.json', 'metadata.pngtube-remix.json'):
        (root / filename).write_text('{}')
        assert await probe() == '/workshop/123/' + filename
        assert await probe() == characters_router_module._infer_pngtuber_metadata_from_idle(idle)


@pytest.mark.asyncio
@pytest.mark.parametrize('source', ['user_pngtuber', 'static', 'workshop'])
@pytest.mark.parametrize('redirect', ['folder', 'metadata'])
async def test_pngtuber_inference_stays_in_asset_library(monkeypatch, tmp_path, source, redirect):
    cfg = DummyConfigManager({'猫娘': {'B': {}}})
    cfg.project_root = tmp_path
    cfg.workshop_dir = tmp_path / 'workshop'
    cfg.pngtuber_dir = tmp_path / 'user_pngtuber'
    monkeypatch.setattr(characters_router_module, 'get_config_manager', lambda: cfg)
    folder = tmp_path / source / '123'
    folder.mkdir(parents=True)
    outside = tmp_path / (source + '-other')
    outside.mkdir()
    filename = 'metadata.pngtube-remix.json'
    (outside / filename).write_text('{}')
    (folder / filename).write_text('{}')
    (folder / 'metadata.json').write_text('{}')
    redirected = folder if redirect == 'folder' else folder / filename
    target = outside if redirect == 'folder' else outside / filename
    # Simulate resolved links/junctions even on Windows hosts without symlink privileges.
    resolve = type(tmp_path).resolve

    def resolve_link(path, *args, **kwargs):
        if path == redirected:
            return target
        return resolve(path, *args, **kwargs)

    monkeypatch.setattr(type(tmp_path), 'resolve', resolve_link)
    idle = f'/{source}/123/idle.png'
    expected = '' if redirect == 'folder' else f'/{source}/123/metadata.json'
    response = await characters_router_module.get_pngtuber_metadata_for_retry('B', idle)
    assert response.status_code == 200
    assert json.loads(response.body)['metadata'] == expected
    assert characters_router_module._infer_pngtuber_metadata_from_idle(idle) == expected


def test_live2d_idle_animation_is_reserved_and_hidden_from_editable_fields():
    assert 'live2d_idle_animation' in CHARACTER_RESERVED_FIELDS

    catgirl = {
        '性格': '开朗',
        'live2d_idle_animation': 'surprised1.motion3.json',
    }

    assert migrate_catgirl_reserved(catgirl) is True
    assert 'live2d_idle_animation' not in catgirl
    assert get_reserved(catgirl, 'avatar', 'live2d', 'idle_animation') == 'surprised1.motion3.json'

    flattened = flatten_reserved(catgirl)
    assert flattened['live2d_idle_animation'] == 'surprised1.motion3.json'
    editable_keys = [k for k in flattened if k not in CHARACTER_RESERVED_FIELDS]
    assert 'live2d_idle_animation' not in editable_keys


def test_pngtuber_flat_legacy_fields_survive_create_filter_and_migrate():
    pngtuber_config = {
        'idle_image': '/user_pngtuber/avatar/idle.png',
        'talking_image': '/user_pngtuber/avatar/talking.png',
        'happy_image': '/user_pngtuber/avatar/happy.png',
        'sad_image': '/user_pngtuber/avatar/sad.png',
        'angry_image': '/user_pngtuber/avatar/angry.png',
        'surprised_image': '/user_pngtuber/avatar/surprised.png',
    }
    legacy_fields = {
        f'pngtuber_{key}': value
        for key, value in pngtuber_config.items()
    }
    assert characters_crud_module._filter_mutable_catgirl_fields(legacy_fields) == legacy_fields
    assert characters_crud_module._filter_mutable_catgirl_fields(
        {'pngtuber': dict(pngtuber_config)}
    ) == {'pngtuber': pngtuber_config}

    catgirl = dict(legacy_fields)
    assert migrate_catgirl_reserved(catgirl) is True
    assert all(field not in catgirl for field in legacy_fields)
    assert get_reserved(catgirl, 'avatar', 'pngtuber') == pngtuber_config

    flattened = flatten_reserved(catgirl)
    assert flattened['pngtuber'] == pngtuber_config
    assert all(flattened[f'pngtuber_{key}'] == value for key, value in pngtuber_config.items())


def _build_characters_fixture():
    return {
        '猫娘': {
            '测试角色': {
                '_reserved': {
                    'avatar': {
                        'model_type': 'live3d',
                        'live3d_sub_type': 'vrm',
                        'live2d': {
                            'model_path': 'mao_pro/mao_pro.model3.json',
                        },
                        'asset_source_id': '114514',
                        'asset_source': 'steam_workshop',
                        'vrm': {
                            'model_path': '/user_vrm/models/hero.vrm',
                            'animation': '/user_vrm/animation/pose.vrma',
                            'idle_animation': ['/user_vrm/animation/wait1.vrma'],
                            'lighting': {'ambient': 0.8},
                        },
                        'mmd': {
                            'model_path': '/user_mmd/models/dancer.pmx',
                            'animation': '/user_mmd/animation/dance.vmd',
                            'idle_animation': ['/user_mmd/animation/wait1.vmd'],
                        },
                    }
                }
            }
        }
    }


async def _call_update(monkeypatch, payload, characters=None, init_calls=None):
    config_manager = DummyConfigManager(characters or _build_characters_fixture())

    async def _noop_initialize():
        return None

    async def _noop_init_one(name, *, is_new=False):
        if init_calls is not None:
            init_calls.append((name, is_new))
        return None

    monkeypatch.setattr(characters_router_module, 'get_config_manager', lambda: config_manager)
    monkeypatch.setattr(characters_crud_module, 'get_initialize_character_data', lambda: _noop_initialize)
    monkeypatch.setattr(characters_router_module, 'get_init_one_catgirl', lambda: _noop_init_one)

    response = await characters_router_module.update_catgirl_l2d(
        '测试角色',
        DummyRequest(payload),
    )
    body = json.loads(response.body)
    return response, body, config_manager.saved_characters


@pytest.mark.asyncio
async def test_model_selection_waits_for_character_config_transaction(monkeypatch):
    config_manager = DummyConfigManager(_build_characters_fixture())
    lock = asyncio.Lock()
    request_parsed = asyncio.Event()
    name = '测试角色'

    class ObservedRequest(DummyRequest):
        async def json(self):
            request_parsed.set()
            return await super().json()

    monkeypatch.setattr(characters_router_module, 'character_config_mutation_lock', lock)
    monkeypatch.setattr(characters_router_module, 'get_config_manager', lambda: config_manager)
    monkeypatch.setattr(characters_router_module, 'get_init_one_catgirl', lambda: None)
    request = ObservedRequest({
        'model_type': 'live3d',
        'vrm': '/user_vrm/manual.vrm',
        'apply_runtime': False,
    })

    async with lock:
        selection = asyncio.create_task(characters_router_module.update_catgirl_l2d(name, request))
        await request_parsed.wait()
        assert not selection.done()
        characters = config_manager.load_characters()
        origin_ref = '/workshop/114514/hero.vrm'
        set_reserved(characters['猫娘'][name], 'character_origin', 'model_ref', origin_ref)
        await config_manager.asave_characters(characters)

    response = await selection
    assert response.status_code == 200
    saved = config_manager.load_characters()['猫娘'][name]
    assert get_reserved(saved, 'character_origin', 'model_ref') == origin_ref
    assert get_reserved(saved, 'avatar', 'vrm', 'model_path') == '/user_vrm/manual.vrm'


@pytest.mark.asyncio
async def test_live2d_idle_only_update_preserves_current_builtin_model_binding(monkeypatch):
    characters = _build_characters_fixture()
    init_calls = []
    catgirl = characters['猫娘']['测试角色']
    set_reserved(catgirl, 'avatar', 'model_type', 'live2d')
    set_reserved(
        catgirl,
        'avatar',
        'live2d',
        'model_path',
        '/static/another_builtin/another_builtin.model3.json',
    )
    set_reserved(catgirl, 'avatar', 'asset_source', 'builtin')
    set_reserved(catgirl, 'avatar', 'asset_source_id', '')

    response, body, saved = await _call_update(
        monkeypatch,
        {
            'live2d_idle_animation': 'motions/wait.motion3.json',
            'apply_runtime': False,
        },
        characters=characters,
        init_calls=init_calls,
    )

    assert response.status_code == 200
    assert body['success'] is True
    assert body['idle_animation_updated'] is True
    saved_catgirl = saved['猫娘']['测试角色']
    assert get_reserved(saved_catgirl, 'avatar', 'model_type') == 'live2d'
    assert get_reserved(saved_catgirl, 'avatar', 'live2d', 'model_path') == (
        '/static/another_builtin/another_builtin.model3.json'
    )
    assert get_reserved(saved_catgirl, 'avatar', 'asset_source') == 'builtin'
    assert get_reserved(saved_catgirl, 'avatar', 'asset_source_id') == ''
    assert get_reserved(saved_catgirl, 'avatar', 'live2d', 'idle_animation') == (
        'motions/wait.motion3.json'
    )
    assert init_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'idle_animation',
    [
        'https:host/motion.motion3.json',
        'file:motion.motion3.json',
        'motions/%2e%2e/other.motion3.json',
        'motions/%252e%252e/other.motion3.json',
        '..\\other.motion3.json',
    ],
)
async def test_live2d_idle_only_update_rejects_uri_and_encoded_traversal(
    monkeypatch,
    idle_animation,
):
    response, body, saved = await _call_update(
        monkeypatch,
        {'live2d_idle_animation': idle_animation},
    )

    assert response.status_code == 400
    assert body['success'] is False
    assert saved is None


def test_shared_idle_motion_accepts_uppercase_suffix(tmp_path, monkeypatch):
    item = tmp_path / '200'
    model_dir = item / 'Nested'
    model_dir.mkdir(parents=True)
    (model_dir / 'mao.model3.json').write_text('{}')
    shared = item / 'Shared' / 'Idle.MOTION3.JSON'
    shared.parent.mkdir()
    shared.write_text('{}')
    monkeypatch.setattr(
        characters_router_module,
        'find_workshop_directory_for_entry',
        lambda item_id, entry: str(item),
    )

    value, error = characters_router_module._normalize_live2d_idle_animation(
        '../Shared/Idle.MOTION3.JSON',
        workshop_id='200',
        model_entry='Nested/mao.model3.json',
    )

    assert error is None
    assert value == '../Shared/Idle.MOTION3.JSON'


def test_shared_idle_motion_still_rejects_missing_uppercase_file(tmp_path, monkeypatch):
    item = tmp_path / '200'
    model_dir = item / 'Nested'
    model_dir.mkdir(parents=True)
    (model_dir / 'mao.model3.json').write_text('{}')
    monkeypatch.setattr(
        characters_router_module,
        'find_workshop_directory_for_entry',
        lambda item_id, entry: str(item),
    )

    value, error = characters_router_module._normalize_live2d_idle_animation(
        '../Shared/Missing.MOTION3.JSON',
        workshop_id='200',
        model_entry='Nested/mao.model3.json',
    )

    assert value is None
    assert error == 'Live2D待机动作路径不能包含路径遍历（..）'


@pytest.mark.asyncio
async def test_live2d_idle_only_update_canonicalizes_safe_url_encoding(monkeypatch):
    characters = _build_characters_fixture()
    catgirl = characters['猫娘']['测试角色']
    set_reserved(catgirl, 'avatar', 'model_type', 'live2d')

    response, body, saved = await _call_update(
        monkeypatch,
        {
            'live2d_idle_animation': 'motions/wait%20pose.motion3.json',
            'apply_runtime': False,
        },
        characters=characters,
    )

    assert response.status_code == 200
    assert body['success'] is True
    saved_catgirl = saved['猫娘']['测试角色']
    assert get_reserved(saved_catgirl, 'avatar', 'live2d', 'idle_animation') == (
        'motions/wait pose.motion3.json'
    )


@pytest.mark.asyncio
async def test_live2d_idle_only_update_skips_current_live3d_model(monkeypatch):
    init_calls = []

    response, body, saved = await _call_update(
        monkeypatch,
        {'live2d_idle_animation': 'motions/wait.motion3.json'},
        init_calls=init_calls,
    )

    assert response.status_code == 200
    assert body == {
        'success': True,
        'idle_animation_updated': False,
        'skipped': 'current_model_is_not_live2d',
        'applied_runtime': False,
    }
    assert saved is None
    assert init_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize('replaced', [False, True])
@pytest.mark.parametrize('legacy', [False, True])
async def test_linked_card_face_checks_uid_after_image_decode(monkeypatch, replaced, legacy):
    import io
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from fastapi import UploadFile
    from PIL import Image
    from starlette.datastructures import Headers

    from utils import screenshot_utils
    from utils.config_manager import assign_new_character_uid

    cards = importlib.import_module('main_routers.characters_router.cards')
    original = _build_characters_fixture()
    uid = None if legacy else assign_new_character_uid(original['猫娘']['测试角色'])
    validate = screenshot_utils._validate_image_data
    decoded = False

    def decode(image):
        nonlocal decoded
        result = validate(image)
        if replaced:
            assign_new_character_uid(original['猫娘']['测试角色'])
        decoded = True
        return result

    reads = []

    async def read_characters():
        reads.append((decoded, cards.character_config_mutation_lock.locked()))
        return copy.deepcopy(original)

    async def store_face(*args):
        assert decoded and cards.character_config_mutation_lock.locked()
        return SimpleNamespace(status_code=200)

    manager = SimpleNamespace(aload_characters=read_characters)
    monkeypatch.setattr(screenshot_utils, '_validate_image_data', decode)
    monkeypatch.setattr(cards, 'get_config_manager', lambda: manager)
    store = AsyncMock(side_effect=store_face)
    monkeypatch.setattr(cards, '_store_card_face', store)
    data = io.BytesIO()
    Image.new('RGB', (16, 16)).save(data, format='PNG')
    data.seek(0)
    image = UploadFile(data, headers=Headers({'content-type': 'image/png'}))
    response = await cards.put_card_face(
        '测试角色', image, expected_character_uid=uid, expect_missing_character_uid=legacy,
    )
    assert response.status_code == (409 if replaced else 200)
    assert reads == [(False, False), (True, True)]
    assert store.await_count == (0 if replaced else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['image', 'metadata'])
async def test_cancelled_card_face_waits_for_active_write(monkeypatch, tmp_path, stage):
    from threading import Event
    from types import SimpleNamespace

    cards = importlib.import_module('main_routers.characters_router.cards')
    started = asyncio.Event()
    release = Event()
    loop = asyncio.get_running_loop()
    lock = asyncio.Lock()

    def block_write(*args):
        loop.call_soon_threadsafe(started.set)
        assert release.wait(5)

    manager = SimpleNamespace(
        ensure_card_faces_directory=lambda: None,
        card_faces_dir=tmp_path,
        card_face_meta_path=lambda name: tmp_path / 'face.json',
    )
    write_bytes = type(tmp_path).write_bytes
    write_meta = cards._write_card_meta

    def write_image(path, content):
        if stage == 'image':
            block_write()
        return write_bytes(path, content)

    def write_metadata(path, meta):
        if stage == 'metadata':
            block_write()
        return write_meta(path, meta)

    monkeypatch.setattr(type(tmp_path), 'write_bytes', write_image)
    monkeypatch.setattr(cards, '_write_card_meta', write_metadata)

    async def store():
        async with lock:
            await cards._store_card_face(manager, 'A', b'image', ['A'])

    task = asyncio.create_task(store())
    try:
        await asyncio.wait_for(started.wait(), 5)
        task.cancel()
        await asyncio.sleep(0)
        assert lock.locked()
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert not lock.locked()
    assert (tmp_path / 'A.png').read_bytes() == b'image'
    meta = json.loads((tmp_path / 'face.json').read_text(encoding='utf-8'))
    assert meta['origin'] == 'self' and meta['created_at'] and meta['updated_at']


@pytest.mark.asyncio
async def test_link_pins_inferred_metadata_including_empty_path(monkeypatch):
    idle = '/user_pngtuber/cat/idle.png'
    metadata = '/user_pngtuber/cat/metadata.json'
    payload = {'model_type': 'pngtuber', 'pngtuber': {'idle_image': idle},
               'preserve_pngtuber_placement': True, 'expected_pngtuber_metadata': ''}
    monkeypatch.setattr(characters_router_module, '_infer_pngtuber_metadata_from_idle',
                        lambda path, *, strict: metadata)
    response, _, saved = await _call_update(monkeypatch, payload)
    assert response.status_code == 409 and saved is None
    payload['expected_pngtuber_metadata'] = metadata
    response, body, saved = await _call_update(monkeypatch, payload)
    assert response.status_code == 200
    assert body['pngtuber_layered_metadata'] == metadata
    assert get_reserved(_single_saved_catgirl(saved), 'avatar', 'pngtuber')['layered_metadata'] == metadata


@pytest.mark.asyncio
async def test_same_card_lighting_rejects_a_replacement_between_writes(monkeypatch):
    from utils.config_manager import assign_new_character_uid

    characters = _build_characters_fixture()
    card = characters['猫娘']['测试角色']
    uid = assign_new_character_uid(card)
    assign_new_character_uid(card)
    cfg = DummyConfigManager(characters)
    monkeypatch.setattr(characters_router_module, 'get_config_manager', lambda: cfg)
    request = DummyRequest({'expected_character_uid': uid, 'lighting': {'ambient': 0.4}})
    request.query_params = {}
    response = await characters_router_module.update_catgirl_lighting('测试角色', request)
    assert response.status_code == 409
    assert cfg.saved_characters is None


@pytest.mark.asyncio
async def test_link_only_preserves_latest_placement_and_checks_card_uid(monkeypatch):
    from utils.config_manager import assign_new_character_uid

    characters = _build_characters_fixture()
    card = characters['猫娘']['测试角色']
    uid = assign_new_character_uid(card)
    set_reserved(card, 'avatar', 'pngtuber', {'scale': 0.6, 'offset_x': 17, 'mirror': True})
    payload = {
        'model_type': 'pngtuber',
        'pngtuber': {'idle_image': '/static/pngtuber/default/idle.png', 'scale': 3},
        'preserve_pngtuber_placement': True,
        'expected_character_uid': uid,
    }
    payload['pngtuber']['metadata'] = '/static/pngtuber/default/metadata.json'
    response, body, saved = await _call_update(monkeypatch, payload, characters)
    assert response.status_code == 200
    png = get_reserved(_single_saved_catgirl(saved), 'avatar', 'pngtuber')
    assert body['pngtuber_layered_metadata'] == png['layered_metadata'] == payload['pngtuber']['metadata']
    assert (png['scale'], png['offset_x'], png['mirror']) == (0.6, 17, True)
    assert 'mobile_scale' not in png  # Runtime derives min(desktop scale, 1).
    assert 'position_anchor' not in png
    assert png['idle_image'] == payload['pngtuber']['idle_image']

    assign_new_character_uid(card)
    response, _, saved = await _call_update(monkeypatch, payload, characters)
    assert response.status_code == 409
    assert saved is None


@pytest.mark.asyncio
@pytest.mark.parametrize('legacy', [False, True])
@pytest.mark.parametrize('model', [
    {'model_type': 'live2d', 'live2d': 'mao_pro'},
    {'model_type': 'pngtuber', 'pngtuber': {'idle_image': '/static/pngtuber/default/idle.png'}},
    {'model_type': 'live3d', 'vrm': '/user_vrm/models/hero.vrm'},
    {'model_type': 'live3d', 'mmd': '/user_mmd/models/cat.pmx'},
], ids=['live2d', 'pngtuber', 'vrm', 'mmd'])
async def test_model_save_rejects_recreated_card_after_confirmation(monkeypatch, legacy, model):
    from utils.config_manager import assign_new_character_uid

    characters = _build_characters_fixture()
    card = characters['猫娘']['测试角色']
    checked_uid = None if legacy else assign_new_character_uid(card)
    assign_new_character_uid(card)
    response, _, saved = await _call_update(monkeypatch, {
        **model, 'expected_character_uid': checked_uid,
    }, characters)
    assert response.status_code == 409
    assert saved is None


@pytest.mark.asyncio
async def test_legacy_link_rejects_a_new_uid_under_the_same_name(monkeypatch):
    from utils.config_manager import assign_new_character_uid

    characters = _build_characters_fixture()
    payload = {
        'model_type': 'pngtuber',
        'pngtuber': {'idle_image': '/static/pngtuber/default/idle.png'},
        'expected_character_uid': None,
    }
    response, _, saved = await _call_update(monkeypatch, payload, characters)
    assert response.status_code == 200
    assert saved is not None

    assign_new_character_uid(characters['猫娘']['测试角色'])
    response, _, saved = await _call_update(monkeypatch, payload, characters)
    assert response.status_code == 409
    assert saved is None

    # An ordinary model save with no precondition still works.
    del payload['expected_character_uid']
    response, _, saved = await _call_update(monkeypatch, payload, characters)
    assert response.status_code == 200
    assert saved is not None


@pytest.mark.asyncio
async def test_pngtuber_save_preserves_and_bounds_mobile_layout_fields(monkeypatch):
    response, body, saved = await _call_update(
        monkeypatch,
        {
            'model_type': 'pngtuber',
            'pngtuber': {
                'idle_image': '/static/pngtuber/default/idle.png',
                'talking_image': '/static/pngtuber/default/talking.png',
                'scale': 1.4,
                'offset_x': -42,
                'offset_y': 84,
                'mobile_scale': 9,
                'mobile_offset_x': -7000,
                'mobile_offset_y': 7000,
            },
        },
    )

    assert response.status_code == 200
    assert body['success'] is True
    catgirl = _single_saved_catgirl(saved)
    pngtuber = get_reserved(catgirl, 'avatar', 'pngtuber')

    assert body['saved_appearance']['fields'] == pngtuber
    assert pngtuber['scale'] == 1.4
    assert pngtuber['offset_x'] == -42
    assert pngtuber['offset_y'] == 84
    assert pngtuber['mobile_scale'] == 5
    assert pngtuber['mobile_offset_x'] == -5000
    assert pngtuber['mobile_offset_y'] == 5000


@pytest.mark.asyncio
async def test_pngtuber_save_defaults_missing_mobile_layout_fields(monkeypatch):
    response, body, saved = await _call_update(
        monkeypatch,
        {
            'model_type': 'pngtuber',
            'pngtuber': {
                'idle_image': '/static/pngtuber/default/idle.png',
                'scale': 2,
                'offset_x': 12,
                'offset_y': -34,
            },
        },
    )

    assert response.status_code == 200
    assert body['success'] is True
    catgirl = _single_saved_catgirl(saved)
    pngtuber = get_reserved(catgirl, 'avatar', 'pngtuber')

    assert pngtuber['mobile_scale'] == 1
    assert pngtuber['mobile_offset_x'] == 0
    assert pngtuber['mobile_offset_y'] == 0


@pytest.mark.asyncio
async def test_pngtuber_position_save_can_skip_runtime_refresh(monkeypatch):
    init_calls = []
    response, body, saved = await _call_update(
        monkeypatch,
        {
            'model_type': 'pngtuber',
            'pngtuber': {
                'idle_image': '/static/pngtuber/default/idle.png',
                'scale': 1.5,
                'offset_x': 24,
                'offset_y': -36,
            },
            'apply_runtime': False,
        },
        init_calls=init_calls,
    )

    assert response.status_code == 200
    assert body['success'] is True
    assert body['applied_runtime'] is False
    assert init_calls == []
    catgirl = _single_saved_catgirl(saved)
    assert get_reserved(catgirl, 'avatar', 'pngtuber', 'offset_x') == 24
    assert get_reserved(catgirl, 'avatar', 'pngtuber', 'offset_y') == -36


@pytest.mark.asyncio
async def test_model_update_refreshes_runtime_by_default(monkeypatch):
    init_calls = []
    response, body, _saved = await _call_update(
        monkeypatch,
        {
            'model_type': 'pngtuber',
            'pngtuber': {
                'idle_image': '/static/pngtuber/default/idle.png',
            },
        },
        init_calls=init_calls,
    )

    assert response.status_code == 200
    assert body['success'] is True
    assert body['applied_runtime'] is True
    assert len(init_calls) == 1
    assert init_calls[0][1] is False


@pytest.mark.asyncio
async def test_switching_back_to_live2d_preserves_saved_live3d_configs(monkeypatch):
    response, body, saved = await _call_update(
        monkeypatch,
        {
            'model_type': 'live2d',
            'live2d': 'mao_pro',
        },
    )

    assert response.status_code == 200
    assert body['success'] is True
    catgirl = saved['猫娘']['测试角色']

    assert get_reserved(catgirl, 'avatar', 'model_type') == 'live2d'
    assert get_reserved(catgirl, 'avatar', 'live3d_sub_type') == 'vrm'
    assert get_reserved(catgirl, 'avatar', 'vrm', 'model_path') == '/user_vrm/models/hero.vrm'
    assert get_reserved(catgirl, 'avatar', 'vrm', 'animation') == '/user_vrm/animation/pose.vrma'
    assert get_reserved(catgirl, 'avatar', 'vrm', 'idle_animation') == ['/user_vrm/animation/wait1.vrma']
    assert get_reserved(catgirl, 'avatar', 'mmd', 'model_path') == '/user_mmd/models/dancer.pmx'
    assert get_reserved(catgirl, 'avatar', 'mmd', 'animation') == '/user_mmd/animation/dance.vmd'
    assert get_reserved(catgirl, 'avatar', 'mmd', 'idle_animation') == ['/user_mmd/animation/wait1.vmd']


@pytest.mark.asyncio
@pytest.mark.parametrize(('payload', 'checked'), [
    ({'model_type': 'live2d', 'live2d': 'mao_pro', 'vrm': '/user_vrm/old.vrm'}, []),
    ({'model_type': 'live3d', 'vrm': '/user_vrm/hero.vrm'}, ['/user_vrm/hero.vrm']),
    ({'model_type': 'live3d', 'mmd': '/user_mmd/new.pmx'}, ['/user_mmd/new.pmx']),
])
async def test_model_save_checks_only_the_active_3d_binding(monkeypatch, payload, checked):
    references = []
    original = characters_router_module.require_url

    def observe(config, ref, **kwargs):
        if ref.endswith(('.vrm', '.pmx')):
            references.append(ref)
        return original(config, ref, **kwargs)

    monkeypatch.setattr(characters_router_module, 'require_url', observe)
    response, body, _ = await _call_update(monkeypatch, payload)
    assert response.status_code == 200 and body['success']
    assert references == checked


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('payload', 'expected_sub_type', 'preserved_path_key', 'preserved_path'),
    [
        (
            {
                'model_type': 'live3d',
                'vrm': '/user_vrm/models/updated.vrm',
                'vrm_animation': '/user_vrm/animation/new_pose.vrma',
                'idle_animation': ['/user_vrm/animation/new_wait.vrma'],
            },
            'vrm',
            ('avatar', 'mmd', 'model_path'),
            '/user_mmd/models/dancer.pmx',
        ),
        (
            {
                'model_type': 'live3d',
                'mmd': '/user_mmd/models/updated.pmx',
                'mmd_animation': '/user_mmd/animation/new_dance.vmd',
                'mmd_idle_animation': ['/user_mmd/animation/new_wait.vmd'],
            },
            'mmd',
            ('avatar', 'vrm', 'model_path'),
            '/user_vrm/models/hero.vrm',
        ),
    ],
)
async def test_switching_live3d_subtypes_preserves_inactive_model_config(
    monkeypatch,
    payload,
    expected_sub_type,
    preserved_path_key,
    preserved_path,
):
    response, body, saved = await _call_update(monkeypatch, payload)

    assert response.status_code == 200
    assert body['success'] is True
    catgirl = saved['猫娘']['测试角色']

    assert get_reserved(catgirl, 'avatar', 'model_type') == 'live3d'
    assert get_reserved(catgirl, 'avatar', 'live3d_sub_type') == expected_sub_type
    assert get_reserved(catgirl, *preserved_path_key) == preserved_path
    receipt = body['saved_appearance']
    assert receipt['kind'] == expected_sub_type
    assert receipt['fields'] == {
        key: get_reserved(catgirl, 'avatar', expected_sub_type, key)
        for key in ('model_path', 'animation', 'idle_animation')
    }
    if expected_sub_type == 'vrm':
        assert get_reserved(catgirl, 'avatar', 'vrm', 'model_path') == payload['vrm']
        assert get_reserved(catgirl, 'avatar', 'vrm', 'animation') == payload['vrm_animation']
        assert get_reserved(catgirl, 'avatar', 'vrm', 'idle_animation') == payload['idle_animation']
    else:
        assert get_reserved(catgirl, 'avatar', 'mmd', 'model_path') == payload['mmd']
        assert get_reserved(catgirl, 'avatar', 'mmd', 'animation') == payload['mmd_animation']
        assert get_reserved(catgirl, 'avatar', 'mmd', 'idle_animation') == payload['mmd_idle_animation']


@pytest.mark.asyncio
async def test_vrm_save_omitting_animation_preserves_saved_animation(monkeypatch):
    # Saving without vrm_animation must not alter an existing single action.
    # The frontend dropdown restoration contract depends on this: restore -> show saved action -> save original value.
    # Breaking it would silently clear the saved action during unrelated saves.
    response, body, saved = await _call_update(
        monkeypatch,
        {
            'model_type': 'live3d',
            'vrm': '/user_vrm/models/hero.vrm',
        },
    )

    assert response.status_code == 200
    assert body['success'] is True
    catgirl = _single_saved_catgirl(saved)
    assert get_reserved(catgirl, 'avatar', 'vrm', 'animation') == '/user_vrm/animation/pose.vrma'
    assert body['saved_appearance']['fields'] == {'model_path': '/user_vrm/models/hero.vrm'}


@pytest.mark.asyncio
async def test_vrm_save_empty_animation_clears_saved_animation(monkeypatch):
    # Clear only with explicit vrm_animation='', matching the user's no-action choice (_no_motion_).
    response, body, saved = await _call_update(
        monkeypatch,
        {
            'model_type': 'live3d',
            'vrm': '/user_vrm/models/hero.vrm',
            'vrm_animation': '',
        },
    )

    assert response.status_code == 200
    assert body['success'] is True
    catgirl = _single_saved_catgirl(saved)
    assert get_reserved(catgirl, 'avatar', 'vrm', 'animation') is None


@pytest.mark.asyncio
async def test_switching_workshop_origin_character_to_local_live3d_model_updates_current_asset_source_only(monkeypatch):
    characters = _build_characters_fixture()
    catgirl = characters['猫娘']['测试角色']
    set_reserved(catgirl, 'character_origin', 'source', 'steam_workshop')
    set_reserved(catgirl, 'character_origin', 'source_id', '114514')
    set_reserved(catgirl, 'character_origin', 'display_name', '工坊原始角色')
    set_reserved(catgirl, 'character_origin', 'model_ref', '/workshop/114514/hero.vrm')

    response, body, saved = await _call_update(
        monkeypatch,
        {
            'model_type': 'live3d',
            'vrm': '/user_vrm/models/local-override.vrm',
        },
        characters=characters,
    )

    assert response.status_code == 200
    assert body['success'] is True
    saved_catgirl = saved['猫娘']['测试角色']
    assert get_reserved(saved_catgirl, 'avatar', 'asset_source') == 'local_imported'
    assert get_reserved(saved_catgirl, 'avatar', 'asset_source_id') == ''
    assert get_reserved(saved_catgirl, 'character_origin', 'source') == 'steam_workshop'
    assert get_reserved(saved_catgirl, 'character_origin', 'source_id') == '114514'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('payload', 'expected_source_id'),
    [
        ({'model_type': 'live3d', 'vrm': '/workshop/998877/local/hero.vrm'}, '998877'),
        ({'model_type': 'live3d', 'mmd': '/workshop/998877/local/dancer.pmx'}, '998877'),
    ],
)
async def test_switching_self_created_character_to_workshop_model_marks_current_asset_as_workshop_without_overwriting_origin(
    monkeypatch,
    payload,
    expected_source_id,
):
    characters = _build_characters_fixture()
    catgirl = characters['猫娘']['测试角色']
    delete_reserved(catgirl, 'character_origin', 'source')
    delete_reserved(catgirl, 'character_origin', 'source_id')
    delete_reserved(catgirl, 'character_origin', 'display_name')
    delete_reserved(catgirl, 'character_origin', 'model_ref')
    set_reserved(catgirl, 'avatar', 'asset_source', 'local_imported')
    set_reserved(catgirl, 'avatar', 'asset_source_id', '')

    response, body, saved = await _call_update(
        monkeypatch,
        payload,
        characters=characters,
    )

    assert response.status_code == 200
    assert body['success'] is True
    saved_catgirl = saved['猫娘']['测试角色']
    assert get_reserved(saved_catgirl, 'avatar', 'asset_source') == 'steam_workshop'
    assert get_reserved(saved_catgirl, 'avatar', 'asset_source_id') == expected_source_id
    assert get_reserved(saved_catgirl, 'character_origin', 'source', default='') == ''
    assert get_reserved(saved_catgirl, 'character_origin', 'source_id', default='') == ''


@pytest.mark.asyncio
@pytest.mark.parametrize('model_type', ['live2d', 'live3d'])
async def test_live2d_path_and_owner_come_from_one_snapshot(monkeypatch, model_type):
    from main_routers import workshop_router
    from utils.config_manager import assign_new_character_uid

    name = '测试角色'
    path = '/static/mao_pro/mao_pro.model3.json'
    profile = {'_reserved': {'avatar': {
        'model_type': model_type,
        'live2d': {'model_path': 'mao_pro/mao_pro.model3.json'},
    }}}
    uid = assign_new_character_uid(profile)
    manager = DummyConfigManager({'猫娘': {name: profile}})

    async def replace_during_resolution():
        # A different owner now has the same name and model path.
        replacement = manager.characters['猫娘'][name]
        assign_new_character_uid(replacement)
        replacement['_reserved']['avatar']['model_type'] = 'pngtuber'
        return {'success': True, 'items': []}

    monkeypatch.setattr(characters_router_module, 'get_config_manager', lambda: manager)
    monkeypatch.setattr(characters_router_module, 'find_models', lambda: [
        {'name': 'mao_pro', 'source': 'static', 'path': path},
    ])
    monkeypatch.setattr(workshop_router, 'get_subscribed_workshop_items', replace_during_resolution)
    body = json.loads((await characters_router_module.get_current_live2d_model(name)).body)

    assert manager.characters['猫娘'][name]['_reserved']['character_uid'] != uid
    assert body['success'] is True
    assert body['character_uid'] == uid
    assert body['model_type'] == model_type
    assert body['model_info']['path'] == path
    assert not body['model_info'].get('is_fallback')


@pytest.mark.asyncio
async def test_current_live2d_model_reports_failure_when_default_fallback_is_missing(monkeypatch):
    characters = {
        '当前猫娘': '测试角色',
        '猫娘': {
            '测试角色': {
                '_reserved': {
                    'avatar': {
                        'live2d': {
                            'model_path': '',
                        },
                    },
                },
            },
        },
    }
    config_manager = DummyConfigManager(characters)

    monkeypatch.setattr(characters_router_module, 'get_config_manager', lambda: config_manager)
    monkeypatch.setattr(characters_router_module, 'find_models', lambda: [])
    monkeypatch.setattr(characters_router_module, 'find_model_directory', lambda _name: (None, ''))

    response = await characters_router_module.get_current_live2d_model('测试角色')
    body = json.loads(response.body)

    assert body['success'] is False
    assert body['model_name'] == characters_router_module.DEFAULT_LIVE2D_MODEL_NAME
    assert body['model_info'] is None
    assert '默认Live2D模型' in body['error']


def test_live3d_sub_type_prefers_persisted_active_sub_type_when_both_paths_exist():
    catgirl = _build_characters_fixture()['猫娘']['测试角色']

    assert _get_live3d_sub_type(catgirl) == 'vrm'

    set_reserved_target = catgirl['_reserved']['avatar']
    set_reserved_target['live3d_sub_type'] = 'mmd'
    assert _get_live3d_sub_type(catgirl) == 'mmd'


def test_live3d_sub_type_does_not_fallback_when_persisted_value_is_present():
    catgirl = _build_characters_fixture()['猫娘']['测试角色']

    catgirl['_reserved']['avatar']['live3d_sub_type'] = 'vrm'
    catgirl['_reserved']['avatar']['vrm']['model_path'] = ''
    assert _get_live3d_sub_type(catgirl) == 'vrm'

    catgirl['_reserved']['avatar']['live3d_sub_type'] = 'mmd'
    catgirl['_reserved']['avatar']['mmd']['model_path'] = ''
    assert _get_live3d_sub_type(catgirl) == 'mmd'


def test_flatten_reserved_exposes_live3d_sub_type_for_frontend_consumers():
    catgirl = _build_characters_fixture()['猫娘']['测试角色']

    flattened = flatten_reserved(catgirl)

    assert flattened['model_type'] == 'live3d'
    assert flattened['live3d_sub_type'] == 'vrm'


def test_flatten_catgirl_for_response_preserves_numeric_field_creation_order():
    catgirl = {
        '喵喵喵': '文字字段',
        '1': '数字字段',
    }

    flattened = characters_crud_module._flatten_catgirl_for_response(catgirl)

    assert get_reserved(flattened, 'field_order') == ['喵喵喵', '1']
    assert '_reserved' not in catgirl


def test_sync_catgirl_field_order_honors_top_level_payload():
    # Uploaded workshop cards store order in top-level _field_order (_reserved is stripped on upload). List/read entry points call _sync
    # without payload; honor the top-level field or JSON enumeration moves numeric keys first.
    catgirl = {
        '1': '数字字段',
        '喵喵喵': '文字字段',
        '_field_order': ['喵喵喵', '1'],
    }

    characters_crud_module._sync_catgirl_field_order(catgirl)

    assert get_reserved(catgirl, 'field_order') == ['喵喵喵', '1']


def test_migrate_catgirl_reserved_does_not_persist_empty_live3d_sub_type():
    catgirl = _build_characters_fixture()['猫娘']['测试角色']
    avatar = catgirl['_reserved']['avatar']
    avatar['model_type'] = 'live2d'
    avatar['vrm']['model_path'] = ''
    avatar['mmd']['model_path'] = ''
    avatar.pop('live3d_sub_type', None)

    migrate_catgirl_reserved(catgirl)

    assert get_reserved(catgirl, 'avatar', 'live3d_sub_type', default='') == ''
    assert 'live3d_sub_type' not in catgirl['_reserved']['avatar']


def test_delete_reserved_prunes_empty_parent_nodes():
    catgirl = {'_reserved': {'avatar': {'live3d_sub_type': 'vrm'}}}

    deleted = delete_reserved(catgirl, 'avatar', 'live3d_sub_type')

    assert deleted is True
    assert '_reserved' not in catgirl


@pytest.mark.asyncio
async def test_profile_update_waits_for_theater_commit_lock_and_loads_latest(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock
    lock = asyncio.Lock()
    manager = DummyConfigManager({'猫娘': {'小葵': {'性格': '开朗'}}, '当前猫娘': '小葵'})
    reads = []

    async def load():
        assert lock.locked()
        reads.append(True)
        return copy.deepcopy(manager.characters)

    async def save(characters):
        assert lock.locked()
        manager.save_characters(characters)

    async def refresh(*args, **kwargs):
        assert not lock.locked()
        return {"session_restarted": False}

    monkeypatch.setattr(manager, 'aload_characters', load)
    monkeypatch.setattr(manager, 'asave_characters', save)
    monkeypatch.setattr(characters_crud_module, 'character_config_mutation_lock', lock)
    monkeypatch.setattr(characters_crud_module, 'get_config_manager', lambda: manager)
    monkeypatch.setattr(characters_crud_module, '_refresh_catgirl_context_after_profile_change', refresh)
    monkeypatch.setattr(characters_crud_module, 'get_init_one_catgirl', lambda: AsyncMock())
    async with lock:
        task = asyncio.create_task(characters_crud_module.update_catgirl('小葵', DummyRequest({'性格': '认真'})))
        await asyncio.sleep(0)
        assert not task.done()
        assert reads == []
        manager.characters['猫娘']['另一位'] = {'性格': '安静'}
    result = await task
    assert result['success'] is True
    assert manager.saved_characters['猫娘']['小葵']['性格'] == '认真'
    assert manager.saved_characters['猫娘']['另一位'] == {'性格': '安静'}
