"""The theater stage's image path goes through the main app's utils.image_generation.

Covers the config gate (same resolution as generate_image, including the custom-API
switch and HTTPS-only endpoints), the bounded number of paid requests per image, the
refusal to store bytes that are not an image, and the consent gates of /media and /cg.
"""

import io
import json
import threading

import pytest

from services.theater.stage_media import scene_media as GSM
from services.theater.stage_media import sources as gen_sources
from services.theater.stage_media.service import StageMediaService
from utils.config_manager.core_config import CoreConfigMixin
from utils.image_generation import GeneratedImage, ImageGenerationError, ImageResult


class _Manager(CoreConfigMixin):
    """ConfigManager stand-in: only the core config snapshot is faked."""

    def __init__(self, raw, enabled=True, root=None):
        self.raw = raw
        self.enabled = enabled
        self.app_docs_dir = str(root) if root else None

    def get_core_config(self):
        return {'ENABLE_CUSTOM_API': self.enabled, 'IMAGE_GENERATION_CONFIG': self.raw}


FULL = {'imageModelProvider': 'custom', 'imageModelUrl': 'https://img.example/v1',
        'imageModelId': 'img-1', 'imageModelApiKey': 'k'}


def _png(size=(64, 48), color=(90, 140, 200)):
    from PIL import Image
    buf = io.BytesIO()
    Image.new('RGB', size, color).save(buf, 'PNG')
    return buf.getvalue()


class _Sources(gen_sources.SourcesMixin):
    def __init__(self, cm, prefs_file='', ace=None):
        self._cm = cm
        self.prefs_file = str(prefs_file)
        self._ace = ace or {}

    def config_manager(self):
        return self._cm

    def ace_settings(self):
        return self._ace


@pytest.fixture
def prefs(tmp_path):
    # Where StageMediaService keeps it: <theater root>/stage/sources.json.
    path = tmp_path / 'theater' / 'stage' / 'sources.json'
    path.parent.mkdir(parents=True)
    return path


# ---------------------------------------------------------------- config resolution

@pytest.mark.parametrize('flag', [False, 'false', 0, None])
def test_stored_image_keys_are_ignored_while_custom_api_is_off(flag, prefs):
    cm = _Manager(dict(FULL), enabled=flag)
    with pytest.raises(GSM.ImageUnavailable) as err:
        GSM.resolve_image_settings(cm)
    assert err.value.code == 'custom_api_disabled'
    prefs.write_text(json.dumps({'image': 'api'}), encoding='utf-8')
    src = _Sources(cm, prefs)
    status = src._image_status()
    assert status['available'] is False and status['reason'] == 'custom_api_disabled' and status['why']
    assert src.source_allows('image') is False


def test_image_config_is_used_when_custom_api_is_on(prefs):
    src = _Sources(_Manager(dict(FULL)), prefs)
    assert src._image_status() == {'available': True, 'provider': 'custom', 'model': 'img-1',
                                   'host': 'img.example'}
    assert src.source_allows('image') is False   # available, but the user has not agreed yet
    prefs.write_text(json.dumps({'image': 'api'}), encoding='utf-8')
    assert src.source_allows('image') is True


def test_plain_http_endpoint_is_refused_so_the_key_never_goes_out_in_clear():
    with pytest.raises(GSM.ImageUnavailable) as err:
        GSM.resolve_image_settings(_Manager(dict(FULL, imageModelUrl='http://img.example/v1')))
    assert err.value.code == 'invalid_configuration'


def test_dashscope_providers_are_supported():
    cfg = GSM.resolve_image_settings(_Manager({'imageModelProvider': 'qwen', 'assistApiKeyQwen': 'qk'}))
    assert cfg['protocol'] == 'dashscope' and cfg['provider'] == 'qwen'


@pytest.mark.parametrize('raw, code', [
    ({'imageModelProvider': ''}, 'not_configured'),
    ({'imageModelProvider': 'openai'}, 'missing_api_key'),
])
def test_incomplete_settings_have_a_reason(raw, code):
    with pytest.raises(GSM.ImageUnavailable) as err:
        GSM.resolve_image_settings(_Manager(raw))
    assert err.value.code == code
    assert gen_sources.GSM.image_why(code) != code


def test_sources_reports_the_documented_shape(prefs, monkeypatch):
    monkeypatch.setattr(gen_sources.SourcesMixin, '_music_status',
                        lambda self: {'available': True, 'plugin': 'p'})
    status, body = _Sources(_Manager(dict(FULL)), prefs).sources_get()
    assert status == 200
    assert set(body) == {'ok', 'image', 'music', 'status', 'effective'}
    assert body['image'] == 'off' and body['music'] == 'off'   # both need consent first
    assert body['effective'] == {'image': False, 'music': False}
    assert set(body['status']) == {'image', 'music'}


# ---------------------------------------------------------------- one image: bounded paid requests

def _fake_generate(monkeypatch, answers):
    """Replace utils.image_generation.generate_image; each call pops one answer."""
    import utils.image_generation as ig
    calls = []

    async def fake(request, *, config_manager=None, client=None, timeout=180):
        calls.append(request.size)
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return ImageResult('custom', 'img-1', answer)

    monkeypatch.setattr(ig, 'generate_image', fake)
    return calls


def test_render_returns_checked_bytes(monkeypatch):
    png = _png()
    calls = _fake_generate(monkeypatch, [GeneratedImage(data=png)])
    assert GSM.render_image(_Manager(dict(FULL)), 'a room', '1536x1024') == (png, 'img-1')
    assert calls == ['1536x1024']


def test_bytes_that_are_not_an_image_are_refused(monkeypatch):
    _fake_generate(monkeypatch, [GeneratedImage(data=b'<html>not an image</html>')])
    with pytest.raises(ImageGenerationError) as err:
        GSM.render_image(_Manager(dict(FULL)), 'a room', '1536x1024')
    assert err.value.code == 'image_not_recognised'


@pytest.mark.parametrize('url', ['http://images.example/a.png', 'https://127.0.0.1/a.png',
                                 'https://localhost/a.png', 'https://10.0.0.5/a.png'])
def test_url_answers_are_fetched_only_from_public_https(monkeypatch, url):
    _fake_generate(monkeypatch, [GeneratedImage(url=url)])
    with pytest.raises(ImageGenerationError) as err:
        GSM.render_image(_Manager(dict(FULL)), 'a room', '1536x1024')
    assert err.value.code == 'invalid_image_url'


class _Gen(GSM.SceneMediaMixin):
    def __init__(self):
        self.notes = []

    def config_manager(self):
        return _Manager(dict(FULL))


def _scores(monkeypatch, *oks):
    seq = list(oks)
    monkeypatch.setattr(GSM.IQ, 'score_image', lambda raw: {'ok': seq.pop(0), 'sharp': 1, 'why': 'x'})


def test_failed_quality_check_redraws_exactly_once(monkeypatch):
    calls = _fake_generate(monkeypatch, [GeneratedImage(data=_png()), GeneratedImage(data=_png())])
    _scores(monkeypatch, False, False)
    img, sc, prompt, model = _Gen()._gen_checked('p, ' + GSM.IQ.STYLE_BASE)
    assert calls == ['1536x1024', '1536x1024']


def test_rejected_wide_size_uses_the_one_extra_request(monkeypatch):
    calls = _fake_generate(monkeypatch, [ImageGenerationError('provider_request_rejected'),
                                         GeneratedImage(data=_png())])
    _scores(monkeypatch, False)   # a failing score must not trigger a third request
    _Gen()._gen_checked('p')
    assert calls == ['1536x1024', '1024x1024']


@pytest.mark.parametrize('code', ['provider_timeout', 'provider_quota_exceeded', 'provider_network_error'])
def test_other_failures_are_never_retried(monkeypatch, code):
    calls = _fake_generate(monkeypatch, [ImageGenerationError(code)])
    with pytest.raises(ImageGenerationError):
        _Gen()._gen_checked('p')
    assert calls == ['1536x1024']


def test_paid_requests_are_capped_at_two_at_once(monkeypatch):
    import asyncio
    import utils.image_generation as ig
    state = {'now': 0, 'peak': 0}
    lock = threading.Lock()
    png = _png()

    async def slow(request, *, config_manager=None, client=None, timeout=180):
        with lock:
            state['now'] += 1
            state['peak'] = max(state['peak'], state['now'])
        await asyncio.sleep(0.15)
        with lock:
            state['now'] -= 1
        return ImageResult('custom', 'img-1', GeneratedImage(data=png))

    monkeypatch.setattr(ig, 'generate_image', slow)
    threads = [threading.Thread(target=GSM.render_image, args=(_Manager(dict(FULL)), 'p', '1024x1024'))
               for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert state['peak'] == 2


# ---------------------------------------------------------------- consent gates over the theater routes

@pytest.fixture
def live(tmp_path, monkeypatch, prefs):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from main_routers import numeric_theater_router, numeric_theater_stage

    monkeypatch.setattr(gen_sources.SourcesMixin, '_music_status',
                        lambda self: {'available': True, 'plugin': 'p'})
    rendered = []
    monkeypatch.setattr(GSM, 'render_image', lambda *a, **k: rendered.append(a) or (_png(), 'img-1'))
    monkeypatch.setattr(GSM.SceneMediaMixin, '_media_bgm',
                        lambda self, *a: rendered.append(('bgm',) + a) or {'url': '/x.ogg'})
    svc = StageMediaService(lambda: _Manager(dict(FULL), root=tmp_path))
    svc.chat_model_config = lambda: None   # no model: a started job fails at once, without any request
    monkeypatch.setattr(numeric_theater_stage, '_service', svc)
    monkeypatch.setattr(numeric_theater_stage, '_validate_local_mutation_request', lambda *a, **k: None)
    app = FastAPI()
    app.include_router(numeric_theater_router.router)
    with TestClient(app) as client:
        def post(path, body):
            resp = client.post('/api/theater-numeric' + path, json=body)
            return resp.status_code, resp.json()
        yield post, rendered


CG = {'line': 'hello', 'scene': 'classroom', 'cg': {'kind': 'event', 'show': 'she waves', 'because': 'first meeting'}}


def test_image_off_refuses_backgrounds_and_illustrations(live):
    post, rendered = live
    assert post('/stage/media', {'text': 'classroom', 'want': ['bg']}) == (
        409, {'ok': False, 'reason': 'source_disabled'})
    assert post('/stage/cg', CG) == (409, {'ok': False, 'reason': 'source_disabled'})
    assert rendered == []


def test_music_defaults_to_off_and_refuses_composing(live):
    post, rendered = live
    assert post('/stage/media', {'text': 'classroom', 'want': ['bgm']}) == (
        409, {'ok': False, 'reason': 'source_disabled'})
    assert rendered == []


def test_consent_opens_the_gate(live, prefs):
    post, rendered = live
    status, body = post('/stage/sources', {'image': 'api', 'music': 'plugin'})
    assert status == 200 and body['effective'] == {'image': True, 'music': True}
    assert json.loads(prefs.read_text(encoding='utf-8')) == {'image': 'api', 'music': 'plugin'}
    status, body = post('/stage/media', {'text': 'classroom', 'want': ['bg', 'bgm']})
    assert status == 202 and body['media_id']
