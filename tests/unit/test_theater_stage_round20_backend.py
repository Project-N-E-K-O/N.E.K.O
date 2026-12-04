"""Stage media jobs: input checks, peer waits, partial results and the job-result lock.

  - /stage/media and /stage/cg answer 400 for malformed input instead of failing inside;
  - a background that failed recently is skipped per kind, also when music is asked with it;
  - a peer that timed out is not waited for a second time (one PEER_WAIT_LIMIT, not two);
  - a failed early index save still lets the music run, and the final save retries it;
  - a job that ends without an asked-for kind says so (``complete`` / ``missing``);
  - the scene card's instruments are always a list of strings;
  - the illustration key covers every prompt input and keeps field boundaries;
  - ``cache_only`` must be literally true; the media list holds scene entries only;
  - polling copies the job result under the same lock its writers hold.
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


CARD = {'title': 't', 'bg': {'prompt': 'p', 'summary': 's'},
        'bgm': {'prompt': 'calm', 'bpm': 80, 'instruments': ['piano'], 'key': 'C major'}}


def _job(key='k1', want=('bg', 'bgm'), peers=None, requested=None):
    return {'id': 'md-' + key, 'key': key, 'text': 'classroom', 'want': list(want), 'peers': peers or {},
            'requested': list(requested if requested is not None else want), 'state': 'queued',
            'notes': [], 'result': {'key': key, 'text': 'classroom'}}


# ---------------------------------------------------------------- input checks

@pytest.mark.parametrize('want', [1, 'bg', {'bg': 1}])
def test_media_want_that_is_not_a_list_is_a_400(media, want):
    assert media.media_start({'text': 'classroom', 'want': want}) == (
        400, {'ok': False, 'reason': 'want_must_be_list'})


def test_media_want_with_unhashable_items_is_ignored_not_a_crash(media):
    status, body = media.media_start({'text': 'classroom', 'want': [{'x': 1}, ['bg']]})
    assert (status, body['reason']) == (400, 'want_required')


@pytest.mark.parametrize('payload', [
    {'line': 'l', 'cg': {'kind': ['event'], 'show': 's', 'because': 'b'}},
    {'line': 'l', 'cg': {'kind': {'k': 1}, 'show': 's', 'because': 'b'}},
])
def test_illustration_kind_that_is_not_a_string_is_a_400(media, payload):
    status, body = media.cg_start(payload)
    assert status == 400 and body['reason'] == 'cg_needs_kind_show_because_line'


def test_illustration_before_that_is_not_a_list_is_a_400(media):
    status, body = media.cg_start({'line': 'l', 'before': 1, 'cg': {'kind': 'event', 'show': 's', 'because': 'b'}})
    assert (status, body['reason']) == (400, 'cg_before_must_be_list')


# ---------------------------------------------------------------- cooldown per kind

def test_a_recent_background_failure_skips_only_the_background(media, monkeypatch):
    st = media._media_state()
    key = GSM.norm_key('classroom')
    st['index'][key] = {'key': key, 'bg_failed_at': GSM.time.time() - 30}
    status, body = media.media_start({'text': 'classroom', 'want': ['bg', 'bgm']})
    assert status == 202
    job = st['jobs'][body['media_id']]
    assert job['want'] == ['bgm'], 'the music is still made, the background waits out its cooldown'


def test_background_only_during_the_cooldown_answers_from_the_index(media):
    st = media._media_state()
    key = GSM.norm_key('classroom')
    st['index'][key] = {'key': key, 'bg_failed_at': GSM.time.time() - 30}
    status, body = media.media_start({'text': 'classroom', 'want': ['bg']})
    assert status == 200 and body['cached'] is True and body['media_id'] is None


def test_after_the_cooldown_the_background_is_asked_again(media):
    st = media._media_state()
    key = GSM.norm_key('classroom')
    st['index'][key] = {'key': key, 'bg_failed_at': GSM.time.time() - GSM.BG_RETRY_COOLDOWN - 1}
    status, body = media.media_start({'text': 'classroom', 'want': ['bg', 'bgm']})
    assert status == 202 and st['jobs'][body['media_id']]['want'] == ['bg', 'bgm']


# ---------------------------------------------------------------- peers

class _Clock:
    """time stand-in: sleep only advances a counter."""

    def __init__(self):
        self.slept = 0.0

    def sleep(self, s):
        self.slept += s

    def time(self):
        return 1000.0 + self.slept

    def strftime(self, fmt):
        return '00:00:00'


def test_a_background_peer_that_timed_out_is_not_waited_for_again(media, monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(GSM, 'time', clock)
    monkeypatch.setattr(GSM, 'PEER_WAIT_LIMIT', 5)
    monkeypatch.setattr(media, '_media_card', lambda text, lang=None, **kw: dict(CARD))
    monkeypatch.setattr(media, '_media_bgm', lambda key, card, secs: {'url': GSM.GEN_URL + 'bgm_k1.ogg'})
    monkeypatch.setattr(media, '_media_save_index', lambda: None)
    stuck = {'id': 'md-peer', 'key': 'k1', 'state': 'bg', 'result': {}}
    job = _job(want=('bgm',), peers={'bg': stuck}, requested=('bg', 'bgm'))
    media._media_run(job)
    assert clock.slept == 5, 'one wait of PEER_WAIT_LIMIT, not two'
    assert job['state'] == 'done'
    assert job['missing'] == {'bg': 'peer_timeout'}
    assert any('timed out' in n for n in job['notes'])


def test_a_peer_result_that_arrives_after_the_timeout_is_still_copied(media, monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(GSM, 'time', clock)
    monkeypatch.setattr(GSM, 'PEER_WAIT_LIMIT', 3)
    peer = {'id': 'md-peer', 'key': 'k1', 'state': 'bg', 'result': {}}

    def compose(key, card, secs):
        # The background peer finishes while the music is being made.
        peer['result']['bg'] = {'url': GSM.GEN_URL + 'bg_late.jpg'}
        peer['state'] = 'done'
        return {'url': GSM.GEN_URL + 'bgm_k1.ogg'}

    monkeypatch.setattr(media, '_media_card', lambda text, lang=None, **kw: dict(CARD))
    monkeypatch.setattr(media, '_media_bgm', compose)
    monkeypatch.setattr(media, '_media_save_index', lambda: None)
    job = _job(want=('bgm',), peers={'bg': peer}, requested=('bg', 'bgm'))
    media._media_run(job)
    assert job['result']['bg'] == {'url': GSM.GEN_URL + 'bg_late.jpg'}
    assert 'missing' not in job
    media._media_state()['jobs'][job['id']] = job
    status, body = media.media_status(job['id'])
    assert status == 200 and body['complete'] is True


# ---------------------------------------------------------------- early save

def test_a_failed_early_save_still_composes_and_saves_at_the_end(media, monkeypatch):
    monkeypatch.setattr(media, '_media_card', lambda text, lang=None, **kw: dict(CARD))
    monkeypatch.setattr(media, '_media_bg', lambda key, card: {'url': GSM.GEN_URL + 'bg_k1.jpg'})
    composed = []
    monkeypatch.setattr(media, '_media_bgm', lambda key, card, secs: composed.append(key) or {'url': GSM.GEN_URL + 'bgm_k1.ogg'})
    saves = []

    def flaky_save():
        saves.append(1)
        if len(saves) == 1:
            raise OSError('index.json is locked')

    monkeypatch.setattr(media, '_media_save_index', flaky_save)
    job = _job()
    media._media_run(job)
    assert composed == ['k1'], 'the music still ran'
    assert len(saves) == 2 and job['state'] == 'done'
    entry = media._media_state()['index']['k1']
    assert entry['bg']['url'].endswith('bg_k1.jpg') and entry['bgm']['url'].endswith('bgm_k1.ogg')


# ---------------------------------------------------------------- partial results

def test_a_job_that_ends_without_a_kind_reports_it(media, monkeypatch):
    monkeypatch.setattr(media, '_media_card', lambda text, lang=None, **kw: dict(CARD))
    monkeypatch.setattr(media, '_media_bg', lambda key, card: {'url': GSM.GEN_URL + 'bg_k1.jpg'})

    def no_music(key, card, secs):
        raise RuntimeError('ffmpeg_missing')

    monkeypatch.setattr(media, '_media_bgm', no_music)
    monkeypatch.setattr(media, '_media_save_index', lambda: None)
    job = _job()
    media._media_state()['jobs'][job['id']] = job
    media._media_run(job)
    status, body = media.media_status(job['id'])
    assert body['state'] == 'done' and body['complete'] is False
    assert body['missing'] == {'bgm': 'ffmpeg_missing'}
    assert body['result']['bg']['url'].endswith('bg_k1.jpg'), 'what exists is still returned'


# ---------------------------------------------------------------- scene card

@pytest.mark.parametrize('instruments, expected', [
    ([42], ['piano', 'strings']),
    ('piano', ['piano', 'strings']),
    (None, ['piano', 'strings']),
    (['cello', 7, ' harp '], ['cello', 'harp']),
    (['violin'], ['violin']),
])
def test_scene_card_instruments_are_always_strings(media, monkeypatch, instruments, expected):
    import json
    reply = json.dumps({'title': 't', 'bg': {'prompt': 'a room'},
                        'bgm': {'prompt': 'calm', 'instruments': instruments}})
    monkeypatch.setattr(media, '_call_real_model', lambda messages, **kw: reply, raising=False)
    card = media._media_card('classroom')
    assert card['bgm']['instruments'] == expected
    # The music prompt can always be built from it.
    ', '.join(card['bgm']['instruments'])


# ---------------------------------------------------------------- illustration key

def test_illustration_key_keeps_field_boundaries_and_ignores_the_lines_before():
    base = ('hall', ['x', 'y'], 'line', 'event', 'show', 'because', 'Yui')
    key = GSM.cg_cache_key(*base)
    assert key == GSM.cg_cache_key(*base), 'the same context reuses the picture'
    # A resumed show (no earlier lines) or another branch to the same line reuses the paid picture.
    assert key == GSM.cg_cache_key('hall', [], 'line', 'event', 'show', 'this moment', 'Yui')
    assert key != GSM.cg_cache_key('hall', ['x', 'y'], 'other line', 'event', 'show', 'because', 'Yui')
    assert GSM.cg_cache_key('hall|A', [], 'B', 'event', 's', 'b', '') != GSM.cg_cache_key('hall', [], 'A|B', 'event', 's', 'b', '')

def test_cache_only_must_be_literally_true(media):
    media.source_allows = lambda what: True
    status, body = media.cg_start({'line': 'l', 'cache_only': 'false', 'cg': {'kind': 'event', 'show': 's', 'because': 'b'}})
    assert status == 202, 'a string is not a cache-only request'
    status, body = media.cg_start({'line': 'l2', 'cache_only': True, 'cg': {'kind': 'event', 'show': 's', 'because': 'b'}})
    assert (status, body['reason']) == (409, 'source_disabled')


# ---------------------------------------------------------------- list and status

def test_media_list_holds_scene_entries_only(media):
    st = media._media_state()
    st['index'].update({
        'k1': {'key': 'k1', 'text': 'a', 'bg': {'url': GSM.GEN_URL + 'a.jpg', 'prompt': 'secret'}},
        'k2': {'key': 'k2', 'text': 'b', 'bgm': {'url': GSM.GEN_URL + 'b.ogg'}},
        'cg_x': {'key': 'cg_x', 'cg': {'url': GSM.GEN_URL + 'c.jpg'}},
        'k3': {'key': 'k3', 'bg_failed_at': 1.0},
    })
    _, body = media.media_list()
    assert sorted(item['key'] for item in body['items']) == ['k1', 'k2']
    assert 'prompt' not in body['items'][0].get('bg', {})


def test_status_waits_for_the_writers_lock(media):
    st = media._media_state()
    job = _job()
    st['jobs'][job['id']] = job
    answered = threading.Event()
    with st['lock']:
        t = threading.Thread(target=lambda: (media.media_status(job['id']), answered.set()))
        t.start()
        assert not answered.wait(0.2), 'the poll must not copy the result while a writer holds the lock'
    assert answered.wait(2)
    t.join(2)


# ---------------------------------------------------------------- switched off while queued

def test_media_job_whose_sources_were_switched_off_while_queued_writes_no_card(media, monkeypatch):
    media.source_allows = lambda what: False
    cards = []
    monkeypatch.setattr(media, '_media_card', lambda text, lang=None, **kw: cards.append(text) or dict(CARD))
    job = _job()
    media._media_state()['jobs'][job['id']] = job
    media._media_run(job)
    assert cards == [], 'no scene-card chat call once both sources are off'
    _, body = media.media_status(job['id'])
    assert body['complete'] is False and body['missing'] == {'bg': 'source_disabled', 'bgm': 'source_disabled'}
    assert 'k1' not in media._media_state()['index'], 'no empty index entry'


def test_illustration_job_whose_source_was_switched_off_while_queued_writes_no_prompt(media, monkeypatch):
    media.source_allows = lambda what: False
    calls = []
    monkeypatch.setattr(media, '_call_real_model', lambda messages, **kw: calls.append(1) or '{}', raising=False)
    job = {'id': 'md-cg', 'key': 'cg_k', 'state': 'queued', 'notes': [], 'result': {'key': 'cg_k'}}
    media._cg_run(job, 'scene', [], 'line', 'event', 'show', 'because')
    assert calls == [], 'no illustration-prompt chat call'
    assert job['state'] == 'failed' and job['error'] == 'source_disabled'
