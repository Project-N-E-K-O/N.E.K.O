"""No paid request leaves the theater stage before the user agrees.

Every paid path is driven through the real HTTP routes with the two outgoing clients
faked at the lowest level the stage uses:

  - images: ``utils.image_generation.generate_image`` (backgrounds and illustrations);
  - chat model: ``utils.llm_client.create_chat_llm`` (the scene card written before a
    background or a track, and the prompt written for an illustration).

Jobs run inline (the worker thread starts synchronously), so a request that slipped past
a gate would show up in the counters before the response is checked. Each "off" case is
paired with a positive control that proves the fakes are actually reached once the user
agrees, and two cases switch the source off while a job is already running.
"""

import io
import json
import threading
import types

import pytest

from services.theater.stage_media import scene_media as GSM
from services.theater.stage_media import service as svc_module
from services.theater.stage_media import sources as gen_sources
from services.theater.stage_media.service import StageMediaService
from utils.config_manager.core_config import CoreConfigMixin
from utils.image_generation import GeneratedImage, ImageResult

FULL = {'imageModelProvider': 'custom', 'imageModelUrl': 'https://img.example/v1',
        'imageModelId': 'img-1', 'imageModelApiKey': 'k'}
CARD = json.dumps({'title': 't', 'bg': {'summary': 's', 'prompt': 'a quiet classroom'},
                   'bgm': {'mood': 'calm', 'key': 'C major', 'bpm': 80, 'instruments': ['piano'],
                           'prompt': 'calm piano'}})
CG_REPLY = json.dumps({'prompt': 'she waves at the window', 'check': 'line 1'})
CG = {'line': 'hello', 'scene': 'classroom', 'before': ['a', 'b'],
      'cg': {'kind': 'event', 'show': 'she waves', 'because': 'first meeting'}}


class _Manager(CoreConfigMixin):
    """ConfigManager stand-in: an image endpoint is configured (so images are *available*)."""

    def __init__(self, root):
        self.app_docs_dir = str(root)

    def get_core_config(self):
        return {'ENABLE_CUSTOM_API': True, 'IMAGE_GENERATION_CONFIG': dict(FULL)}


def _png():
    from PIL import Image
    buf = io.BytesIO()
    Image.new('RGB', (64, 48), (90, 140, 200)).save(buf, 'PNG')
    return buf.getvalue()


class _InlineThread:
    """threading.Thread stand-in: the job runs inside start(), before the route answers."""

    def __init__(self, target=None, args=(), daemon=None):
        self._target, self._args = target, args

    def start(self):
        self._target(*self._args)


@pytest.fixture
def stage(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import utils.image_generation as ig
    import utils.llm_client as llm
    from main_routers import numeric_theater_router, numeric_theater_stage

    calls = {'image': 0, 'chat': 0, 'compose': 0}
    hooks = {'on_chat': None}

    async def fake_generate(request, *, config_manager=None, client=None, timeout=180):
        calls['image'] += 1
        return ImageResult('custom', 'img-1', GeneratedImage(data=_png()))

    class _Client:
        def invoke(self, payload):
            calls['chat'] += 1
            if hooks['on_chat']:
                hooks['on_chat']()
            system = payload[0]['content']
            content = CG_REPLY if 'illustration director' in system else CARD
            return types.SimpleNamespace(content=content, response_metadata={})

        def close(self):
            pass

    monkeypatch.setattr(ig, 'generate_image', fake_generate)
    monkeypatch.setattr(llm, 'create_chat_llm', lambda **kw: _Client())
    monkeypatch.setattr(GSM.IQ, 'score_image', lambda raw: {'ok': True, 'sharp': 1, 'why': ''})
    # Composing is local, but its scene card is a chat-model call; count the run itself too.
    monkeypatch.setattr(GSM.SceneMediaMixin, '_media_bgm',
                        lambda self, key, card, secs: calls.__setitem__('compose', calls['compose'] + 1)
                        or {'url': GSM.GEN_URL + 'bgm_x.ogg'})
    monkeypatch.setattr(gen_sources.SourcesMixin, '_music_status',
                        lambda self: {'available': True, 'plugin': 'music_synth'})
    monkeypatch.setattr(GSM, 'threading', types.SimpleNamespace(
        Thread=_InlineThread, RLock=threading.RLock, Lock=threading.Lock,
        BoundedSemaphore=threading.BoundedSemaphore))
    # The chat gate's 1.2 s spacing is real time; keep the test fast.
    monkeypatch.setattr(svc_module, 'time', types.SimpleNamespace(monotonic=lambda: 0.0, sleep=lambda s: None))

    svc = StageMediaService(lambda: _Manager(tmp_path))
    svc.chat_model_config = lambda: {'model': 'm', 'base_url': 'https://chat.example/v1',
                                     'api_key': 'k', 'provider_type': 'openai_compatible'}
    monkeypatch.setattr(numeric_theater_stage, '_service', svc)
    monkeypatch.setattr(numeric_theater_stage, '_validate_local_mutation_request', lambda *a, **k: None)
    app = FastAPI()
    app.include_router(numeric_theater_router.router)
    with TestClient(app) as client:
        def post(path, body):
            resp = client.post('/api/theater-numeric' + path, json=body)
            return resp.status_code, resp.json()

        def get(path):
            resp = client.get('/api/theater-numeric' + path)
            return resp.status_code, resp.json()

        yield types.SimpleNamespace(post=post, get=get, calls=calls, hooks=hooks, svc=svc)


def _consent(stage, **sources):
    status, body = stage.post('/stage/sources', sources)
    assert status == 200 and body['ok'] is True


# ---------------------------------------------------------------- nothing agreed yet (the default)

@pytest.mark.parametrize('want', [['bg'], ['bgm'], ['bg', 'bgm'], None])
def test_scene_media_without_consent_sends_no_image_and_no_scene_card(stage, want):
    body = {'text': 'a classroom after school'}
    if want is not None:
        body['want'] = want
    assert stage.post('/stage/media', body) == (409, {'ok': False, 'reason': 'source_disabled'})
    assert stage.calls == {'image': 0, 'chat': 0, 'compose': 0}


@pytest.mark.parametrize('extra', [{}, {'cache_only': True}])
def test_illustration_without_consent_sends_no_image_and_no_prompt_call(stage, extra):
    status, body = stage.post('/stage/cg', dict(CG, **extra))
    assert status == 409 and body['reason'] == 'source_disabled'
    assert stage.calls == {'image': 0, 'chat': 0, 'compose': 0}


def test_music_consent_alone_never_draws_a_background(stage):
    _consent(stage, music='plugin')
    status, body = stage.post('/stage/media', {'text': 'a classroom', 'want': ['bg', 'bgm']})
    assert status == 202
    # The music's scene card is the one chat call it was agreed for; no image request.
    assert stage.calls['image'] == 0
    assert stage.calls['chat'] == 1 and stage.calls['compose'] == 1


def test_image_consent_alone_never_composes(stage):
    _consent(stage, image='api')
    status, _ = stage.post('/stage/media', {'text': 'a classroom', 'want': ['bg', 'bgm']})
    assert status == 202
    assert stage.calls['compose'] == 0
    assert stage.calls['image'] == 1 and stage.calls['chat'] == 1


# ---------------------------------------------------------------- positive controls

def test_with_consent_the_fakes_are_reached(stage):
    """Proves the counters above would move: the same requests after agreeing do call out."""
    _consent(stage, image='api', music='plugin')
    status, body = stage.post('/stage/media', {'text': 'a classroom', 'want': ['bg', 'bgm']})
    assert status == 202
    assert stage.calls == {'image': 1, 'chat': 1, 'compose': 1}
    status, body = stage.post('/stage/cg', CG)
    assert status == 202
    assert stage.calls == {'image': 2, 'chat': 2, 'compose': 1}


# ---------------------------------------------------------------- switched off while a job runs

def test_images_switched_off_during_the_scene_card_send_no_image(stage):
    _consent(stage, image='api')
    stage.hooks['on_chat'] = lambda: stage.svc.sources_put({'image': 'off'})
    status, body = stage.post('/stage/media', {'text': 'a classroom', 'want': ['bg']})
    assert status == 202
    assert stage.calls['chat'] == 1 and stage.calls['image'] == 0
    _, polled = stage.get('/stage/media/' + body['media_id'])
    assert polled['result']['bg'] == {'error': 'source_disabled'}
    assert polled['complete'] is False and polled['missing'] == {'bg': 'source_disabled'}
    # No retry cooldown was written: turning images back on draws the background at once.
    assert 'bg_failed_at' not in polled['result']
    _consent(stage, image='api')
    stage.hooks['on_chat'] = None
    status, _ = stage.post('/stage/media', {'text': 'a classroom', 'want': ['bg']})
    assert status == 202 and stage.calls['image'] == 1


def test_images_switched_off_during_the_illustration_prompt_send_no_image(stage):
    _consent(stage, image='api')
    stage.hooks['on_chat'] = lambda: stage.svc.sources_put({'image': 'off'})
    status, body = stage.post('/stage/cg', CG)
    assert status == 202
    assert stage.calls['chat'] == 1 and stage.calls['image'] == 0
    _, polled = stage.get('/stage/media/' + body['media_id'])
    assert polled['state'] == 'failed' and polled['error'] == 'source_disabled'


def test_music_switched_off_during_the_scene_card_does_not_compose(stage):
    _consent(stage, music='plugin')
    stage.hooks['on_chat'] = lambda: stage.svc.sources_put({'music': 'off'})
    status, _ = stage.post('/stage/media', {'text': 'a classroom', 'want': ['bgm']})
    assert status == 202
    assert stage.calls['chat'] == 1 and stage.calls['compose'] == 0
