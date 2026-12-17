"""Theater stage routes (/api/theater-numeric/stage/*): CSRF, bounded bodies, file serving, shutdown.

The routes are part of the Numeric v2 theater router; the service runs in process.
"""

import os

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import main_routers.system_router._shared as system_shared
from main_routers import numeric_theater_router, numeric_theater_stage
from services.theater.stage_media import scene_media
from services.theater.stage_media.service import StageMediaService

CSRF = 'stage-test-csrf-token'
LOCAL = {'Origin': 'http://testserver', 'X-CSRF-Token': CSRF}
PREFIX = '/api/theater-numeric/stage'


class _Manager:
    def __init__(self, root):
        self.app_docs_dir = str(root)


class _Spy(StageMediaService):
    """The real service, recording which entry points the routes reached."""

    def __init__(self, root):
        super().__init__(lambda: _Manager(root))
        self.calls = []

    def sources_put(self, payload):
        self.calls.append(('sources_put', payload))
        return super().sources_put(payload)

    def cg_start(self, payload, default_heroine=''):
        self.calls.append(('cg_start', default_heroine))
        return 409, {'ok': False, 'reason': 'source_disabled'}

    def media_start(self, payload):
        # Recorded only: a refused request must never reach this entry point, and
        # a real job would start worker threads.
        self.calls.append(('media_start', payload))
        return 202, {'ok': True, 'media_id': 'md-0123456789', 'state': 'queued'}

    def expr_binding_put(self, key, payload):
        self.calls.append(('expr_binding_put', key, payload))
        return super().expr_binding_put(key, payload)


@pytest.fixture
def stage(tmp_path, monkeypatch):
    svc = _Spy(tmp_path)
    monkeypatch.setattr(numeric_theater_stage, '_service', svc)
    monkeypatch.setattr(system_shared, 'AUTOSTART_CSRF_TOKEN', CSRF)
    app = FastAPI()
    app.include_router(numeric_theater_router.router)
    with TestClient(app, base_url='http://testserver') as client:
        yield client, svc


def test_stage_routes_are_part_of_the_theater_router():
    app = FastAPI()
    app.include_router(numeric_theater_router.router)
    paths = app.openapi()['paths']
    assert {p for p in paths if p.startswith(PREFIX)} == {
        PREFIX + '/sources', PREFIX + '/media', PREFIX + '/media/{media_id}', PREFIX + '/cg',
        PREFIX + '/expr-binding/{key}', PREFIX + '/files/{name}'}


@pytest.mark.parametrize('headers', [
    {},                                                        # no Origin, no token
    {'Origin': 'https://evil.example', 'X-CSRF-Token': CSRF},  # foreign page, even with a token
    {'Origin': 'http://testserver.evil.example'},              # look-alike host
    {'Origin': 'null'},
    {'Origin': 'http://testserver', 'X-CSRF-Token': 'wrong'},  # own page, wrong token
])
@pytest.mark.parametrize('path', ['/sources', '/media', '/cg', '/expr-binding/mb-abcdef'])
def test_mutation_from_a_foreign_page_is_refused(stage, headers, path):
    client, svc = stage
    r = client.post(PREFIX + path, json={'image': 'api', 'text': 'x'}, headers=headers)
    assert r.status_code == 403
    assert r.json()['reason'] == 'csrf_validation_failed'
    assert svc.calls == []   # refused before the service is reached


def test_local_page_with_the_token_can_change_sources(stage):
    client, svc = stage
    r = client.post(PREFIX + '/sources', json={'image': 'api', '_csrf_token': 'ignored'}, headers=LOCAL)
    assert r.status_code == 200 and r.json()['image'] == 'api'
    assert r.headers['cache-control'] == 'no-store'
    assert svc.calls == [('sources_put', {'image': 'api'})]   # the token never reaches the service
    assert client.post(PREFIX + '/sources', json={'image': 'loud'}, headers=LOCAL).status_code == 400


def test_oversized_body_is_refused(stage):
    client, svc = stage
    body = b'{"text": "' + b'a' * (numeric_theater_stage.MAX_STAGE_BODY_BYTES + 1) + b'"}'
    r = client.post(PREFIX + '/media', content=body, headers=dict(LOCAL, **{'Content-Type': 'application/json'}))
    assert r.status_code == 413 and r.json() == {'ok': False, 'reason': 'stage_payload_too_large'}
    assert svc.calls == []


def test_gets_answer_like_the_other_theater_reads(stage):
    client, _ = stage
    body = client.get(PREFIX + '/sources').json()
    assert set(body) == {'ok', 'image', 'music', 'status', 'effective'}
    assert body['image'] == 'off' and body['music'] == 'off'
    assert client.get(PREFIX + '/media').json() == {'ok': True, 'items': []}
    r = client.get(PREFIX + '/media/md-0123456789')
    assert r.status_code == 404 and r.json()['reason'] == 'media_not_found'
    assert client.get(PREFIX + '/expr-binding/not-a-key').status_code == 400
    assert client.get(PREFIX + '/expr-binding/mb-abcdef').status_code == 404


def test_expression_binding_round_trip(stage):
    client, _ = stage
    r = client.post(PREFIX + '/expr-binding/mb-abcdef', headers=LOCAL,
                    json={'model': 'm.model3.json', 'auto': False, 'bind': {'happy': [{'src': 'expr', 'id': 'e'}]}})
    assert r.status_code == 200
    got = client.get(PREFIX + '/expr-binding/mb-abcdef').json()
    assert got['ok'] and got['bind']['happy'][0]['id'] == 'e' and got['auto'] is False


def _raw_json(body):
    return dict(LOCAL, **{'Content-Type': 'application/json'})


def test_truncated_json_is_refused_and_the_binding_is_kept(stage):
    client, svc = stage
    assert client.post(PREFIX + '/expr-binding/mb-abcdef', headers=LOCAL, json={
        'model': 'm.model3.json', 'auto': False, 'bind': {'happy': [{'src': 'expr', 'id': 'e'}]},
    }).status_code == 200
    svc.calls.clear()   # the save above did reach the service; only what follows must not
    # A body cut off mid-object parses to nothing; it must not be saved as an empty update.
    r = client.post(PREFIX + '/expr-binding/mb-abcdef',
                    content=b'{"model": "m.model3.json", "bind": {"happy"', headers=_raw_json(None))
    assert r.status_code == 400 and r.json() == {'ok': False, 'reason': 'invalid_json'}
    assert svc.calls == []
    got = client.get(PREFIX + '/expr-binding/mb-abcdef').json()
    assert got['bind']['happy'][0]['id'] == 'e'


@pytest.mark.parametrize('path, body', [
    ('/expr-binding/mb-abcdef', b'[]'),        # valid JSON, not an object
    ('/sources', b'"image"'),
    ('/media', b'{"text": '),                  # truncated
    ('/cg', b''),                              # nothing at all
])
def test_body_that_is_not_a_json_object_is_refused(stage, path, body):
    client, svc = stage
    r = client.post(PREFIX + path, content=body, headers=_raw_json(None))
    assert r.status_code == 400 and r.json() == {'ok': False, 'reason': 'invalid_json'}
    assert svc.calls == []


def test_non_finite_binding_value_is_refused_and_the_old_record_stays(stage):
    client, _ = stage
    assert client.post(PREFIX + '/expr-binding/mb-abcdef', headers=LOCAL, json={
        'model': 'm.model3.json', 'auto': False, 'bind': {'happy': [{'src': 'expr', 'id': 'e'}]},
        'verify': {'happy': 0.25},
    }).status_code == 200
    # 1e1000 becomes inf: it would be written to disk and then break every later read.
    r = client.post(PREFIX + '/expr-binding/mb-abcdef', headers=_raw_json(None),
                    content=b'{"model": "m.model3.json", "auto": false, "verify": {"happy": 1e1000}}')
    assert r.status_code == 400 and r.json() == {'ok': False, 'reason': 'bad_verify'}
    got = client.get(PREFIX + '/expr-binding/mb-abcdef')
    assert got.status_code == 200
    assert got.json()['verify']['happy'] == 0.25 and got.json()['bind']['happy'][0]['id'] == 'e'


def test_a_finite_binding_value_is_still_rounded(stage):
    client, _ = stage
    r = client.post(PREFIX + '/expr-binding/mb-abcdef', headers=LOCAL,
                    json={'model': 'm.model3.json', 'verify': {'happy': 0.123456}})
    assert r.status_code == 200 and r.json()['verify']['happy'] == 0.1235


def test_illustration_without_a_name_uses_the_theater_binding(stage, monkeypatch):
    client, svc = stage
    monkeypatch.setattr(numeric_theater_stage, '_current_catgirl_name', lambda: 'Yui')
    client.post(PREFIX + '/cg', json={'line': 'a'}, headers=LOCAL)
    client.post(PREFIX + '/cg', json={'line': 'a', 'heroine': 'Mio'}, headers=LOCAL)
    assert svc.calls == [('cg_start', 'Yui'), ('cg_start', '')]


def test_unavailable_service_answers_503(stage, monkeypatch):
    client, _ = stage

    def boom():
        raise RuntimeError('config manager not initialised')

    monkeypatch.setattr(numeric_theater_stage, '_stage_service', boom)
    r = client.get(PREFIX + '/sources')
    assert r.status_code == 503 and r.json() == {'ok': False, 'reason': 'stage_unavailable'}
    assert client.get(PREFIX + '/files/bg_a.png').status_code == 503


# ---------------------------------------------------------------- generated files

def _media_file(svc, name, data=b'\x89PNG\r\n\x1a\n' + b'0' * 16):
    os.makedirs(svc.media_dir, exist_ok=True)
    path = os.path.join(svc.media_dir, name)
    with open(path, 'wb') as f:
        f.write(data)
    return path


@pytest.mark.parametrize('name, media_type', [('bg_k1_abc123.png', 'image/png'), ('cg_k_1.jpg', 'image/jpeg'),
                                               ('x.webp', 'image/webp'), ('bgm_k1.ogg', 'audio/ogg')])
def test_generated_file_is_served_with_its_media_type(stage, name, media_type):
    client, svc = stage
    _media_file(svc, name)
    r = client.get(PREFIX + '/files/' + name)
    assert r.status_code == 200
    assert r.headers['content-type'] == media_type
    assert r.headers['x-content-type-options'] == 'nosniff'
    assert r.content.startswith(b'\x89PNG')


def test_every_generated_url_points_at_the_files_route(stage):
    _, svc = stage
    assert scene_media.GEN_URL == PREFIX + '/files/'
    name, _ = svc._save_image('bg_k1', b'\x89PNG\r\n\x1a\n' + b'0' * 16)
    assert os.path.isfile(os.path.join(svc.media_dir, name))


@pytest.mark.parametrize('path', [
    '/files/index.json',              # the index (prompts) is not a media file
    '/files/sources.json',
    '/files/.hidden.png',
    '/files/%2e%2e%2fsources.json',   # encoded traversal
    '/files/..%5Csources.json',
    '/files/a%20b.png',               # outside the name pattern
    '/files/missing.png',
    '/files/sub%2Fx.png',
])
def test_files_route_refuses_anything_but_a_generated_file(stage, path):
    client, svc = stage
    _media_file(svc, 'index.json', b'{}')
    _media_file(svc, '.hidden.png')
    os.makedirs(os.path.join(svc.media_dir, 'sub'), exist_ok=True)
    _media_file(svc, os.path.join('sub', 'x.png'))
    with open(os.path.join(svc.data_dir, 'sources.json'), 'w', encoding='utf-8') as f:
        f.write('{}')
    r = client.get(PREFIX + path)
    assert r.status_code == 404


def test_traversal_never_leaves_the_media_dir(stage):
    _, svc = stage
    os.makedirs(svc.media_dir, exist_ok=True)
    for name in ('..', '../x.png', '..\\x.png', 'x.png/..', ''):
        assert numeric_theater_stage._media_file(name) is None


# ---------------------------------------------------------------- shutdown

def test_app_shutdown_takes_down_helper_processes(tmp_path, monkeypatch):
    killed = []
    monkeypatch.setattr(scene_media, 'kill_children', lambda: killed.append(True))
    monkeypatch.setattr(numeric_theater_stage, '_service', _Spy(tmp_path))
    app = FastAPI()
    app.include_router(numeric_theater_router.router)
    with TestClient(app):
        assert killed == []
    # FastAPI may run an included router's handler once per router level; the cleanup is idempotent.
    assert killed and set(killed) == {True}
