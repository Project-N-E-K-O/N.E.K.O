"""The /theater-gen/* forwarder only lets local pages modify, and always sends the service token."""

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from main_routers import gal_theater_router as gtr


@pytest.fixture
def client(monkeypatch):
    calls = {'ensure': 0, 'forward': []}

    def fake_ensure():
        calls['ensure'] += 1
        return 4321

    async def fake_forward(method, url, body, headers, timeout):
        calls['forward'].append({'method': method, 'url': url, 'body': body, 'headers': headers})
        return httpx.Response(200, json={'ok': True}, headers={'content-type': 'application/json'})

    monkeypatch.setattr(gtr, 'ensure_service', fake_ensure)
    monkeypatch.setattr(gtr, '_forward', fake_forward)
    monkeypatch.setattr(gtr, '_gen_port', 0)   # the forwarder must use the port ensure_service returned
    app = FastAPI()
    app.include_router(gtr.router)
    with TestClient(app, base_url='http://testserver') as c:
        yield c, calls


@pytest.mark.parametrize('headers', [
    {},                                                    # no Origin / Referer at all
    {'Origin': 'https://evil.example'},                    # foreign page
    {'Referer': 'https://evil.example/page'},
    {'Origin': 'http://127.0.0.1.evil.example'},           # look-alike host
    {'Origin': 'null'},
])
def test_modifying_request_from_a_foreign_page_is_refused(client, headers):
    c, calls = client
    r = c.post('/theater-gen/sources', json={'image': 'api'}, headers=headers)
    assert r.status_code == 403
    assert r.json()['reason'] == 'csrf_validation_failed'
    # Refused before anything starts or is forwarded.
    assert calls['ensure'] == 0
    assert calls['forward'] == []


def test_same_origin_post_is_forwarded_with_the_service_token(client):
    c, calls = client
    r = c.post('/theater-gen/cg?x=1', content=b'{"line": "a"}', headers={
        'Origin': 'http://testserver', 'Content-Type': 'application/json',
        gtr._TOKEN_HEADER: 'forged-by-the-page'})
    assert r.status_code == 200
    assert calls['ensure'] == 1
    [fwd] = calls['forward']
    assert fwd['method'] == 'POST'
    assert fwd['url'] == 'http://127.0.0.1:4321/theater-gen/cg?x=1'
    assert fwd['body'] == b'{"line": "a"}'
    # The token is the router's own secret, never whatever the page sent.
    assert fwd['headers'][gtr._TOKEN_HEADER] == gtr._HOST_TOKEN
    assert gtr._HOST_TOKEN and gtr._HOST_TOKEN != 'forged-by-the-page'


def test_get_is_forwarded_with_the_service_token_without_origin(client):
    c, calls = client
    r = c.get('/theater-gen/media')
    assert r.status_code == 200
    [fwd] = calls['forward']
    assert fwd['method'] == 'GET' and fwd['body'] is None
    assert fwd['headers'][gtr._TOKEN_HEADER] == gtr._HOST_TOKEN


def test_same_origin_page_get_without_origin_is_forwarded(client):
    # A page's fetch() GET carries Sec-Fetch-Site: same-origin and usually no Origin.
    c, calls = client
    r = c.get('/theater-gen/sources', headers={'Sec-Fetch-Site': 'same-origin'})
    assert r.status_code == 200 and calls['ensure'] == 1
    [fwd] = calls['forward']
    # Nothing the page did not send is added: a GET is forwarded without a Content-Type.
    assert 'Content-Type' not in fwd['headers']


@pytest.mark.parametrize('headers', [
    {'Sec-Fetch-Site': 'cross-site'},
    {'Sec-Fetch-Site': 'same-site'},                       # another port on localhost
    {'Origin': 'https://evil.example'},
    {'Referer': 'https://evil.example/page'},
    {'Sec-Fetch-Site': 'cross-site', 'Referer': 'http://testserver/'},
])
def test_get_from_a_foreign_page_cannot_start_the_service(client, headers):
    c, calls = client
    r = c.get('/theater-gen/health', headers=headers)
    assert r.status_code == 403 and r.json()['reason'] == 'csrf_validation_failed'
    assert calls['ensure'] == 0 and calls['forward'] == []


def test_get_fallback_rule_without_the_shared_helper(client, monkeypatch):
    import main_routers.local_access as local_access

    def boom(request, **kwargs):
        raise RuntimeError('unavailable')

    monkeypatch.setattr(local_access, 'validate_local_browser_request', boom)
    c, calls = client
    assert c.get('/theater-gen/sources', headers={'Sec-Fetch-Site': 'same-origin'}).status_code == 200
    assert c.get('/theater-gen/sources', headers={'Sec-Fetch-Site': 'cross-site'}).status_code == 403
    assert c.get('/theater-gen/sources', headers={'Origin': 'https://evil.example'}).status_code == 403
    assert len(calls['forward']) == 1


def test_page_content_type_is_passed_through(client):
    c, calls = client
    r = c.post('/theater-gen/sources', content=b'{}', headers={'Origin': 'http://testserver',
                                                              'Content-Type': 'text/plain'})
    assert r.status_code == 200
    # The service, not the router, decides that text/plain is not JSON.
    assert calls['forward'][0]['headers']['Content-Type'] == 'text/plain'


def test_cast_mount_is_gone(tmp_path, monkeypatch):
    monkeypatch.setattr(gtr, '_data_root', lambda: tmp_path)
    app = FastAPI()
    gtr.register_gal_theater(app)
    paths = {getattr(route, 'path', '') for route in app.routes}
    assert '/static/vn/assets/gen' in paths and '/static/vn/assets/cast' not in paths


def test_music_python_default_is_platform_aware(tmp_path, monkeypatch):
    plugin = tmp_path / '.neko-plugin-installations' / 'plugins' / 'music_synth'
    (plugin / 'workers').mkdir(parents=True)
    (plugin / 'workers' / 'ace_worker.py').write_text('', encoding='utf-8')
    (plugin / 'data').mkdir()
    compute = tmp_path / 'compute'
    (compute / 'acestep').mkdir(parents=True)
    rel = ('Scripts', 'python.exe') if gtr.os.name == 'nt' else ('bin', 'python')
    py = compute / 'envs' / 'ddsp' / rel[0] / rel[1]
    py.parent.mkdir(parents=True)
    py.write_text('', encoding='utf-8')
    (plugin / 'data' / 'config.json').write_text('{"compute_root": "%s"}' % compute.as_posix(), encoding='utf-8')
    monkeypatch.setattr(gtr, '_user_root', lambda: str(tmp_path))
    assert gtr._music_synth_env()['NEKO_GAL_ACE_PY'] == str(py)


def test_path_traversal_is_refused(client):
    c, calls = client
    r = c.get('/theater-gen/%2e%2e/secret')
    assert r.status_code == 400
    assert calls['forward'] == []


def test_fallback_origin_check_accepts_only_loopback(client, monkeypatch):
    # Without the shared allow-list helper the router falls back to a loopback-only rule.
    import main_routers.system_router._shared as shared

    def boom(request):
        raise RuntimeError('unavailable')

    monkeypatch.setattr(shared, '_get_allowed_local_origins', boom)
    c, calls = client
    assert c.post('/theater-gen/sources', json={}, headers={'Origin': 'http://localhost:48911'}).status_code == 200
    assert c.post('/theater-gen/sources', json={}, headers={'Origin': 'http://localhost.evil.example'}).status_code == 403
    assert len(calls['forward']) == 1


def test_unavailable_service_answers_503(client, monkeypatch):
    c, calls = client
    monkeypatch.setattr(gtr, 'ensure_service', lambda: 0)
    r = c.get('/theater-gen/sources')
    assert r.status_code == 503 and r.json()['reason'] == 'gen_unavailable'
    assert calls['forward'] == []


class _Alive:
    pid = 1

    def poll(self):
        return None


def test_live_child_survives_one_failed_probe(monkeypatch):
    probes = iter([False, True])
    monkeypatch.setattr(gtr, '_proc', _Alive())
    monkeypatch.setattr(gtr, '_gen_port', 5555)
    monkeypatch.setattr(gtr, '_port_open', lambda port: next(probes))
    from tests.fake_clock import patch_module_clock
    patch_module_clock(monkeypatch, gtr, sleep=lambda s: None)
    monkeypatch.setattr(gtr, '_stop_service', lambda: pytest.fail('a live child was restarted'))
    assert gtr.ensure_service() == 5555


def test_data_root_fallback_is_absolute(monkeypatch):
    import utils.config_manager as cm

    def boom():
        raise RuntimeError('no config')

    monkeypatch.setattr(cm, 'get_config_manager', boom)
    root = gtr._data_root()
    assert root.is_absolute() and root.parts[-3:] == ('data', 'theater', 'gal')


def test_music_config_that_is_not_an_object_is_skipped(tmp_path, monkeypatch):
    plugin = tmp_path / '.neko-plugin-installations' / 'plugins' / 'music_synth'
    (plugin / 'workers').mkdir(parents=True)
    (plugin / 'workers' / 'ace_worker.py').write_text('', encoding='utf-8')
    (plugin / 'data').mkdir()
    compute = tmp_path / 'compute'
    (compute / 'acestep').mkdir(parents=True)
    py = tmp_path / 'python.exe'
    py.write_text('', encoding='utf-8')
    (plugin / 'data' / 'config.json').write_text(
        '{"compute_root": "%s", "synth_python": "%s"}' % (compute.as_posix(), py.as_posix()), encoding='utf-8')
    preferred = tmp_path / 'plugins' / 'music_synth' / 'data'
    preferred.mkdir(parents=True)
    (preferred / 'config.json').write_text('[1]', encoding='utf-8')
    monkeypatch.setattr(gtr, '_user_root', lambda: str(tmp_path))
    assert gtr._music_synth_env()['NEKO_GAL_ACE_PY'] == str(py)
