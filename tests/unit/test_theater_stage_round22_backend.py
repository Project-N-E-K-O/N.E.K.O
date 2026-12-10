"""Stage media, maintainer round 21 and CodeRabbit review of 7c6dce91.

  - a kind skipped because its source went off leaves the job's ``want``: a request made
    after the source is back on gets its own job and the kind is made;
  - a running job is shared only with a request asking the same kinds with the same skips;
  - the image consent check runs after the slot is taken (controllable gate double).
"""

import threading
import types

import pytest

from services.theater.stage_media import scene_media as GSM
from services.theater.stage_media import service as stage_service


class _Manager:
    def __init__(self, root):
        self.app_docs_dir = str(root)


class _NoThread:
    def __init__(self, target=None, args=(), daemon=None):
        pass

    def start(self):
        pass


@pytest.fixture
def media(tmp_path, monkeypatch):
    monkeypatch.setattr(GSM, 'threading', types.SimpleNamespace(
        Thread=_NoThread, RLock=threading.RLock, Lock=threading.Lock,
        BoundedSemaphore=threading.BoundedSemaphore))
    svc = stage_service.StageMediaService(lambda: _Manager(tmp_path))
    svc.log = lambda text: None
    svc.chat_model_config = lambda: {'model': 'm'}
    svc.source_allows = lambda what: True
    return svc


def test_images_off_then_on_during_a_job_gets_the_background_made(media, monkeypatch):
    switch = {'image': True}
    media.source_allows = lambda what: switch[what] if what in switch else True
    status, body = media.media_start({'text': 'classroom', 'want': ['bg', 'bgm']})
    a = media._media_state()['jobs'][body['media_id']]
    # The user switches images off while A starts: A skips the background...
    switch['image'] = False
    a['state'] = 'card'
    media._media_source_off(a, 'bg')
    assert a['want'] == ['bgm'] and a['requested'] == ['bg', 'bgm']
    # ...and back on while A is still composing: a new request is not handed A.
    switch['image'] = True
    a['state'] = 'bgm'
    status, body = media.media_start({'text': 'classroom', 'want': ['bg', 'bgm']})
    assert status == 202 and body['media_id'] != a['id']
    b = media._media_state()['jobs'][body['media_id']]
    assert b['want'] == ['bg'], 'the new job makes the background; the music is taken from A'
    assert b['peers'] == {'bgm': a}


def test_a_job_is_shared_only_for_the_same_question(media):
    switch = {'music': False}
    media.source_allows = lambda what: switch.get(what, True)
    # A: asked for bg only.
    _, first = media.media_start({'text': 'classroom', 'want': ['bg']})
    a = media._media_state()['jobs'][first['media_id']]
    a['state'] = 'bg'
    # B asks bg + bgm while music is off: same kinds made, but bgm is reported missing for B.
    status, second = media.media_start({'text': 'classroom', 'want': ['bg', 'bgm']})
    assert status == 202 and second['media_id'] != a['id']
    b = media._media_state()['jobs'][second['media_id']]
    assert b['want'] == [] and b['peers'] == {'bg': a}, 'a dependency job, not a second drawing'
    assert b['requested'] == ['bg', 'bgm'] and b['skipped'] == {'bgm': 'source_disabled'}
    # The very same question is shared.
    status, third = media.media_start({'text': 'classroom', 'want': ['bg']})
    assert third['media_id'] == a['id']


class _Gate:
    """_IMAGE_GATE double: taking the slot runs ``on_enter`` (the user acts while queued)."""

    def __init__(self, on_enter):
        self.on_enter = on_enter

    def __enter__(self):
        self.on_enter()
        return self

    def __exit__(self, *exc):
        return False


@pytest.mark.parametrize('switch_off_in_queue, expected_calls', [(True, 0), (False, 1)])
def test_consent_is_checked_after_the_image_slot_is_taken(monkeypatch, switch_off_in_queue, expected_calls):
    import utils.image_generation as ig
    from utils.image_generation import GeneratedImage, ImageResult
    consent = {'on': True}
    calls = []

    async def fake(request, *, config_manager=None, client=None, timeout=180):
        calls.append(1)
        return ImageResult('custom', 'img-1', GeneratedImage(data=b'\x89PNG\r\n\x1a\n' + b'0' * 16))

    monkeypatch.setattr(ig, 'generate_image', fake)
    monkeypatch.setattr(GSM, '_IMAGE_GATE', _Gate(lambda: consent.__setitem__('on', not switch_off_in_queue)))
    if switch_off_in_queue:
        with pytest.raises(GSM.SourceDisabled):
            GSM.render_image(object(), 'p', '1024x1024', allowed=lambda: consent['on'])
    else:
        GSM.render_image(object(), 'p', '1024x1024', allowed=lambda: consent['on'])
    assert len(calls) == expected_calls
