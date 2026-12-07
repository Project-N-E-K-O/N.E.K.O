"""Stage media, CodeRabbit full review of 60c5340d.

  - consent is asked again before every chat retry, after the image slot wait and after
    the GPU / memory wait (nothing is sent once the user switched the source off);
  - completeness is judged against the kinds the page asked for (source off / cooldown);
  - explicit falsy ``want`` is not turned into "both"; a non-finite BPM falls back;
  - a worker that cannot start fails its job instead of leaving it 'queued';
  - a copied peer result never replaces a newer index entry;
  - music is unavailable without ffmpeg.
"""

import threading
import types

import pytest

from services.theater.stage_media import scene_media as GSM
from services.theater.stage_media import service as stage_service
from services.theater.stage_media import sources as gen_sources


class _Manager:
    def __init__(self, root):
        self.app_docs_dir = str(root)


class _NoThread:
    def __init__(self, target=None, args=(), daemon=None):
        pass

    def start(self):
        pass


def _svc(tmp_path):
    svc = stage_service.StageMediaService(lambda: _Manager(tmp_path))
    svc.log = lambda text: None
    svc.chat_model_config = lambda: {'model': 'm'}
    svc.source_allows = lambda what: True
    return svc


@pytest.fixture
def media(tmp_path, monkeypatch):
    monkeypatch.setattr(GSM, 'threading', types.SimpleNamespace(
        Thread=_NoThread, RLock=threading.RLock, Lock=threading.Lock,
        BoundedSemaphore=threading.BoundedSemaphore))
    return _svc(tmp_path)


# ---------------------------------------------------------------- consent at every request

def test_a_chat_retry_after_a_429_is_not_sent_once_the_source_is_off(tmp_path, monkeypatch):
    svc = _svc(tmp_path)
    monkeypatch.setattr(stage_service, 'time', types.SimpleNamespace(monotonic=lambda: 0.0, sleep=lambda s: None))
    sent = []
    switch = {'on': True}

    def raw(messages, **options):
        sent.append(1)
        switch['on'] = False          # the user switches images off during the backoff
        raise RuntimeError('model_http_429')

    monkeypatch.setattr(svc, '_call_real_model_raw', raw)
    with pytest.raises(GSM.SourceDisabled):
        svc._call_real_model([{'role': 'user', 'content': 'x'}], allowed=lambda: switch['on'])
    assert sent == [1], 'the retry is never sent'


def test_scene_card_stops_retrying_when_the_source_goes_off(media, monkeypatch):
    calls = []
    switch = {'on': True}

    def call(messages, allowed=None, **kw):
        calls.append(1)
        switch['on'] = False
        return 'not json'

    monkeypatch.setattr(media, '_call_real_model', call)
    monkeypatch.setattr(GSM, 'time', types.SimpleNamespace(sleep=lambda s: None, time=lambda: 0.0,
                                                           strftime=lambda f: '00:00:00'))
    with pytest.raises(GSM.SourceDisabled):
        media._media_card('classroom', allowed=lambda: switch['on'])
    assert calls == [1]


def test_card_turned_off_mid_job_ends_the_job_without_a_local_card(media, monkeypatch):
    def card(text, lang=None, allowed=None):
        raise GSM.SourceDisabled()

    monkeypatch.setattr(media, '_media_card', card)
    bg = []
    monkeypatch.setattr(media, '_media_bg', lambda key, c: bg.append(1) or {'url': GSM.GEN_URL + 'x.jpg'})
    job = {'id': 'md-1', 'key': 'k', 'text': 't', 'want': ['bg'], 'requested': ['bg'], 'peers': {},
           'state': 'queued', 'notes': [], 'result': {'key': 'k'}}
    media._media_run(job)
    assert job.get('error') is None, job.get('error')
    assert bg == [] and job['state'] == 'done' and job['missing'] == {'bg': 'source_disabled'}
    assert 'bg_failed_at' not in job['result']


def test_image_request_waiting_for_a_slot_is_dropped_if_images_go_off(monkeypatch):
    import utils.image_generation as ig
    called = []

    async def fake(*a, **k):
        called.append(1)

    monkeypatch.setattr(ig, 'generate_image', fake)
    with pytest.raises(GSM.SourceDisabled):
        GSM.render_image(object(), 'p', '1024x1024', allowed=lambda: False)
    assert called == []


def test_music_is_not_started_if_switched_off_during_the_gpu_wait(media, tmp_path, monkeypatch):
    monkeypatch.setattr(GSM.shutil, 'which', lambda name: '/usr/bin/ffmpeg')
    media.ace_settings = lambda: {'plugin_dir': 'p', 'root': 'r', 'python': 'py', 'worker': 'w'}
    switch = {'on': True}
    monkeypatch.setattr(media, '_wait_for_memory', lambda: switch.__setitem__('on', False))
    media.source_allows = lambda what: switch['on']
    started = []
    monkeypatch.setattr(GSM, 'run_child', lambda *a, **k: started.append(a) or 0)
    card = {'bgm': {'prompt': 'calm', 'bpm': 80, 'instruments': ['piano'], 'key': 'C'}}
    with pytest.raises(GSM.SourceDisabled):
        media._media_bgm('k', card, 60)
    assert started == []


# ---------------------------------------------------------------- completeness vs. what was asked

def test_a_kind_left_out_because_its_source_is_off_is_reported_missing(media, monkeypatch):
    media.source_allows = lambda what: what == 'image'
    status, body = media.media_start({'text': 'classroom', 'want': ['bg', 'bgm']})
    assert status == 202
    job = media._media_state()['jobs'][body['media_id']]
    assert job['requested'] == ['bg', 'bgm'] and job['want'] == ['bg']
    monkeypatch.setattr(media, '_media_card', lambda text, lang=None, **kw: {'title': 't', 'bg': {'prompt': 'p'}, 'bgm': {}})
    monkeypatch.setattr(media, '_media_bg', lambda key, card: {'url': GSM.GEN_URL + 'bg.jpg'})
    monkeypatch.setattr(media, '_media_save_index', lambda: None)
    media._media_run(job)
    _, polled = media.media_status(job['id'])
    assert polled['complete'] is False and polled['missing'] == {'bgm': 'source_disabled'}


def test_an_answer_from_the_index_names_what_it_lacks(media):
    media.source_allows = lambda what: False
    key = GSM.norm_key('classroom')
    media._media_state()['index'][key] = {'key': key, 'bg': {'url': GSM.GEN_URL + 'a.jpg'}}
    status, body = media.media_start({'text': 'classroom', 'want': ['bg', 'bgm']})
    assert status == 200 and body['cached'] is True
    assert body['complete'] is False and body['missing'] == {'bgm': 'source_disabled'}
    status, body = media.media_start({'text': 'classroom', 'want': ['bg']})
    assert body['complete'] is True and 'missing' not in body


def test_a_background_in_cooldown_is_reported_missing(media, monkeypatch):
    key = GSM.norm_key('classroom')
    media._media_state()['index'][key] = {'key': key, 'bg_failed_at': GSM.time.time()}
    status, body = media.media_start({'text': 'classroom', 'want': ['bg', 'bgm']})
    job = media._media_state()['jobs'][body['media_id']]
    assert job['skipped'] == {'bg': 'cooldown'}
    status, body = media.media_start({'text': 'classroom', 'want': ['bg']})
    assert status == 200 and body['missing'] == {'bg': 'cooldown'}


# ---------------------------------------------------------------- input

@pytest.mark.parametrize('want, reason', [(False, 'want_must_be_list'), (0, 'want_must_be_list'), ([], 'want_required')])
def test_explicit_falsy_want_is_not_both(media, want, reason):
    assert media.media_start({'text': 'classroom', 'want': want}) == (400, {'ok': False, 'reason': reason})


def test_missing_or_null_want_means_both(media):
    for payload in ({'text': 'a'}, {'text': 'b', 'want': None}):
        status, body = media.media_start(payload)
        assert status == 202
        assert media._media_state()['jobs'][body['media_id']]['want'] == ['bg', 'bgm']


@pytest.mark.parametrize('bpm', ['1e400', '"fast"', 'null', '-1e400'])
def test_non_finite_bpm_falls_back(media, monkeypatch, bpm):
    reply = '{"bg": {"prompt": "room"}, "bgm": {"prompt": "calm", "bpm": %s}}' % bpm
    monkeypatch.setattr(media, '_call_real_model', lambda messages, **kw: reply)
    card = media._media_card('classroom')
    assert 55 <= card['bgm']['bpm'] <= 140


# ---------------------------------------------------------------- worker start

class _NoStart:
    def __init__(self, target=None, args=(), daemon=None):
        pass

    def start(self):
        raise RuntimeError("can't start new thread")


def test_a_worker_that_cannot_start_fails_its_job(tmp_path, monkeypatch):
    monkeypatch.setattr(GSM, 'threading', types.SimpleNamespace(
        Thread=_NoStart, RLock=threading.RLock, Lock=threading.Lock,
        BoundedSemaphore=threading.BoundedSemaphore))
    svc = _svc(tmp_path)
    assert svc.media_start({'text': 'classroom', 'want': ['bg']}) == (503, {'ok': False, 'reason': 'worker_unavailable'})
    jobs = list(svc._media_state()['jobs'].values())
    assert [j['state'] for j in jobs] == ['failed']
    status, _ = svc.cg_start({'line': 'l', 'cg': {'kind': 'event', 'show': 's', 'because': 'b'}})
    assert status == 503
    # A retry is not handed the dead job.
    monkeypatch.setattr(GSM, 'threading', types.SimpleNamespace(
        Thread=_NoThread, RLock=threading.RLock, Lock=threading.Lock,
        BoundedSemaphore=threading.BoundedSemaphore))
    status, body = svc.media_start({'text': 'classroom', 'want': ['bg']})
    assert status == 202 and body['media_id'] != jobs[0]['id']


# ---------------------------------------------------------------- peer merge

def test_a_copied_peer_background_does_not_replace_a_newer_one(media, monkeypatch):
    monkeypatch.setattr(media, '_media_save_index', lambda: None)
    st = media._media_state()
    st['index']['k1'] = {'key': 'k1', 'bg': {'url': GSM.GEN_URL + 'bg_new.jpg'}}
    job = {'id': 'md-b', 'key': 'k1', 'want': [], 'requested': ['bg'], 'peers': {}, 'notes': [],
           'from_peer': {'bg'}, 'result': {'key': 'k1', 'bg': {'url': GSM.GEN_URL + 'bg_old.jpg'}}}
    media._media_merge_index(job)
    assert st['index']['k1']['bg']['url'].endswith('bg_new.jpg')
    assert job['result']['bg']['url'].endswith('bg_new.jpg'), 'the answer matches the index'
    # Without an entry the copied result is still saved.
    job2 = dict(job, key='k2', result={'key': 'k2', 'bg': {'url': GSM.GEN_URL + 'bg_old.jpg'}})
    media._media_merge_index(job2)
    assert st['index']['k2']['bg']['url'].endswith('bg_old.jpg')


# ---------------------------------------------------------------- ffmpeg

def test_music_is_unavailable_without_ffmpeg(tmp_path, monkeypatch):
    svc = _svc(tmp_path)
    worker = tmp_path / 'w.py'
    worker.write_text('', encoding='utf-8')
    svc.ace_settings = lambda: {'worker': str(worker), 'python': str(worker)}
    monkeypatch.setattr(gen_sources.shutil, 'which', lambda name: None)
    assert svc._music_status()['available'] is False
    monkeypatch.setattr(gen_sources.shutil, 'which', lambda name: '/usr/bin/ffmpeg')
    assert svc._music_status()['available'] is True
