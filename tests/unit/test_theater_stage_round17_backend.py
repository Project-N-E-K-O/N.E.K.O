"""Theater stage backend, round 17 (package B1).

Review items covered here:
  C  backend diagnostics are English technical text or error codes (the curtain shows
     its own localized text keyed by the code and never reads these strings);
  local_card feeds an English mood word into the music prompt;
  L4 the stage's model calls are tagged with a token-accounting call type;
  L5 cg_start looks up the cache before the source switch, and ``cache_only`` asks
     for a cached illustration only;
  L6 the media state is created under a lock;
  B  media_list returns the whole index instead of the latest 50 entries.
"""

import io
import re
import threading
import time
import types

import pytest

from services.theater.stage_media import image_quality as IQ
from services.theater.stage_media import scene_media as GSM
from services.theater.stage_media import service as stage_service
from services.theater.stage_media import sources as gen_sources

_ASCII = re.compile(r'[^\x00-\x7f]')


def _ascii_only(value, what):
    text = value if isinstance(value, str) else ' '.join(str(x) for x in value)
    match = _ASCII.search(text)
    assert match is None, '%s is not ASCII (U+%04X at %r): %r' % (what, ord(match.group()), match.group(), text)


class _Manager:
    def __init__(self, root):
        self.app_docs_dir = str(root)


class _NoThread:
    def __init__(self, target=None, args=(), daemon=None):
        pass

    def start(self):
        pass


def _service(root):
    svc = stage_service.StageMediaService(lambda: _Manager(root))
    svc.log = lambda text: None
    return svc


# ---------------------------------------------------------------- C: English diagnostics

def test_image_why_values_are_ascii_and_still_explain_the_code():
    for code, text in GSM.IMAGE_WHY.items():
        _ascii_only(text, 'IMAGE_WHY[%r]' % code)
        assert text.strip(), 'IMAGE_WHY[%r] is empty' % code
        # The old contract: a known code never comes back as the bare code.
        assert GSM.image_why(code) != code
    assert GSM.image_why('something_unknown') == 'something_unknown'


def test_music_source_status_is_english(tmp_path):
    svc = _service(tmp_path)
    status = svc._music_status()          # no music_synth plugin installed: unavailable
    assert status['available'] is False
    _ascii_only(status['plugin'], '_music_status()["plugin"]')
    _ascii_only(status['why'], '_music_status()["why"]')
    assert status['plugin'] == 'music_synth'


def _blurry_image():
    from PIL import Image
    im = Image.new('RGB', (768, 512), (128, 128, 128))
    buf = io.BytesIO()
    im.save(buf, 'PNG')
    return buf.getvalue()


def test_quality_reasons_use_english_codes_for_a_flat_image():
    """A flat grey image is blurry and colourless: the reasons are English codes joined by commas."""
    sc = IQ.score_image(_blurry_image())
    assert sc['ok'] is False
    _ascii_only(sc['why'], 'score_image()["why"]')
    reasons = [r.strip() for r in sc['why'].split(',')]
    assert 'blurry' in reasons
    # The exact vocabulary the plan names.
    assert set(reasons) <= {'blurry', 'too_many_highlights', 'colors_merged'}


def test_no_pil_reason_is_unchanged(monkeypatch):
    monkeypatch.setitem(__import__('sys').modules, 'PIL', None)
    monkeypatch.setitem(__import__('sys').modules, 'PIL.Image', None)
    sc = IQ.score_image(b'x')
    assert sc['why'] == 'no_pil'


def test_local_card_music_prompt_uses_an_english_mood_word():
    card = GSM.local_card('放学后的教室')
    _ascii_only(card['bgm']['prompt'], "local_card()['bgm']['prompt']")
    # The matching / library fields keep their Chinese values (the front end indexes by them).
    assert card['bgm']['mood']
    # Each branch feeds its own English word into the prompt, not the Chinese mood.
    assert card['bgm']['mood'] not in card['bgm']['prompt'] or _ASCII.search(card['bgm']['mood']) is None
    for text in ('紧张的追逐', '甜蜜的告白', '伤感的离别', '下雨的街道', '安静的夜晚'):
        prompt = GSM.local_card(text)['bgm']['prompt']
        _ascii_only(prompt, "local_card(%r)['bgm']['prompt']" % text)


def test_local_card_arc_stays_ascii_too():
    """The arc is readable text the page may show; it must not be Chinese backend copy."""
    card = GSM.local_card('教室')
    _ascii_only(card['bgm']['arc'], "local_card()['bgm']['arc']")


# ---------------------------------------------------------------- job notes are English

@pytest.fixture
def media(tmp_path, monkeypatch):
    """The real service, with scene_media's threads replaced so a job runs inline."""
    monkeypatch.setattr(GSM, 'threading', types.SimpleNamespace(
        Thread=_NoThread, RLock=threading.RLock, Lock=threading.Lock,
        BoundedSemaphore=threading.BoundedSemaphore))
    svc = _service(tmp_path)
    svc.chat_model_config = lambda: {'model': 'm'}
    svc.source_allows = lambda what: True
    return svc


def test_job_notes_are_english(media, monkeypatch):
    """A full run's notes (scene card, background, music) carry no Chinese copy."""
    monkeypatch.setattr(media, '_media_card', lambda text, lang=None, **kw: GSM.local_card(text))
    monkeypatch.setattr(media, '_media_bg', lambda key, card: {'url': GSM.GEN_URL + 'bg.png'})
    monkeypatch.setattr(media, '_media_bgm', lambda key, card, secs: {'url': GSM.GEN_URL + 'm.ogg'})
    job = {'id': 'md-1', 'key': 'k1', 'text': '教室', 'want': ['bg', 'bgm'], 'peers': {},
           'state': 'queued', 'notes': [], 'result': {'key': 'k1', 'text': '教室'}}
    media._media_run(job)
    assert job['state'] == 'done'
    for note in job['notes']:
        _ascii_only(note, 'job note')


def test_failed_job_notes_are_english(media, monkeypatch):
    monkeypatch.setattr(media, '_media_card', lambda text, lang=None, **kw: GSM.local_card(text))

    def boom(key, card):
        raise RuntimeError('provider_quota_exceeded')

    monkeypatch.setattr(media, '_media_bg', boom)
    monkeypatch.setattr(media, '_media_bgm', boom)
    job = {'id': 'md-2', 'key': 'k2', 'text': '教室', 'want': ['bg', 'bgm'], 'peers': {},
           'state': 'queued', 'notes': [], 'result': {'key': 'k2', 'text': '教室'}}
    media._media_run(job)
    # A failed background does not stop the music, and the music failure ends the job.
    assert any('background failed' in n or 'failed' in n for n in job['notes'])
    for note in job['notes']:
        _ascii_only(note, 'job note')


def test_peer_timeout_note_is_english(monkeypatch):
    monkeypatch.setattr(GSM, 'PEER_WAIT_LIMIT', 0.05)
    monkeypatch.setattr(GSM, '_peer_wait_poll', 0.01)
    svc = stage_service.StageMediaService(lambda: None)
    st = svc._media_state()
    peer = {'id': 'md-stuck', 'key': 'k1', 'want': ['bg'], 'peers': {}, 'state': 'bg', 'notes': [],
            'result': {'key': 'k1', 'text': 't'}}
    st['jobs']['md-stuck'] = peer
    job = {'id': 'md-wait', 'key': 'k1', 'text': 't', 'want': ['bgm'], 'peers': {'bg': peer},
           'state': 'queued', 'notes': [], 'result': {'key': 'k1', 'text': 't'}}
    st['jobs']['md-wait'] = job
    svc._media_take_from_peers(job)
    assert job['notes']
    for note in job['notes']:
        _ascii_only(note, 'peer timeout note')


# ---------------------------------------------------------------- L4: the stage's call type

def test_stage_model_calls_are_tagged_with_a_call_type(monkeypatch):
    import utils.llm_client as llm
    import utils.token_tracker as tracker
    seen = []

    class _Client:
        def __init__(self, **kwargs):
            pass

        def invoke(self, messages, **overrides):
            return llm.LLMResponse(content='ok')

        def close(self):
            pass

    monkeypatch.setattr(llm, 'create_chat_llm', lambda **kw: _Client())
    monkeypatch.setattr(tracker, 'set_call_type', lambda name: seen.append(name))
    svc = stage_service.StageMediaService(lambda: None, max_output_tokens=100)
    svc.chat_model_config = lambda: {'model': 'm', 'base_url': 'https://model.invalid/v1',
                                     'api_key': 'k', 'provider_type': 'openai_compatible'}
    svc.log = lambda text: None
    svc._call_real_model_raw([{'role': 'user', 'content': 'hi'}])
    assert seen == ['theater_stage_media']


# ---------------------------------------------------------------- L5: cache before the switch

def _cg_payload(**extra):
    payload = {'line': 'hello', 'scene': 'classroom',
               'cg': {'kind': 'event', 'show': 'she waves', 'because': 'b'}}
    payload.update(extra)
    return payload


def test_cached_illustration_is_returned_when_images_are_switched_off(tmp_path, monkeypatch):
    svc = _service(tmp_path)
    svc.source_allows = lambda what: False       # the user turned images off
    monkeypatch.setattr(GSM, 'threading', types.SimpleNamespace(
        Thread=_NoThread, RLock=threading.RLock, Lock=threading.Lock,
        BoundedSemaphore=threading.BoundedSemaphore))
    key = GSM.cg_cache_key('classroom', [], 'hello', 'event', 'she waves', 'b', '')
    st = svc._media_state()
    st['index'][key] = {'key': key, 'kind': 'event', 'show': 's', 'because': 'b', 'line': 'l',
                        'prompt': 'p', 'body': 'b', 'cg': {'url': '/u.png'}}
    status, body = svc.cg_start(_cg_payload())
    assert status == 200 and body['cached'] is True
    assert body['result']['cg']['url'] == '/u.png'
    assert 'prompt' not in body['result'] and 'body' not in body['result']


def test_uncached_illustration_is_refused_when_images_are_switched_off(tmp_path, monkeypatch):
    svc = _service(tmp_path)
    svc.source_allows = lambda what: False
    monkeypatch.setattr(GSM, 'threading', types.SimpleNamespace(
        Thread=_NoThread, RLock=threading.RLock, Lock=threading.Lock,
        BoundedSemaphore=threading.BoundedSemaphore))
    status, body = svc.cg_start(_cg_payload())
    assert status == 409 and body['reason'] == 'source_disabled'
    assert not svc._media_state()['jobs']      # no job was started


def test_cache_only_never_starts_a_job_even_with_images_on(tmp_path, monkeypatch):
    svc = _service(tmp_path)
    svc.source_allows = lambda what: True
    started = []
    monkeypatch.setattr(GSM, 'threading', types.SimpleNamespace(
        Thread=_NoThread, RLock=threading.RLock, Lock=threading.Lock,
        BoundedSemaphore=threading.BoundedSemaphore))
    status, body = svc.cg_start(_cg_payload(cache_only=True))
    assert status == 409 and body['reason'] == 'source_disabled'
    assert svc._media_state()['jobs'] == {}
    assert started == []


def test_a_miss_with_images_on_starts_a_job_as_before(tmp_path, monkeypatch):
    svc = _service(tmp_path)
    svc.source_allows = lambda what: True
    monkeypatch.setattr(GSM, 'threading', types.SimpleNamespace(
        Thread=_NoThread, RLock=threading.RLock, Lock=threading.Lock,
        BoundedSemaphore=threading.BoundedSemaphore))
    status, body = svc.cg_start(_cg_payload())
    assert status == 202 and body['media_id']
    assert body['media_id'] in svc._media_state()['jobs']


def test_an_in_progress_illustration_is_still_shared(tmp_path, monkeypatch):
    svc = _service(tmp_path)
    svc.source_allows = lambda what: True
    monkeypatch.setattr(GSM, 'threading', types.SimpleNamespace(
        Thread=_NoThread, RLock=threading.RLock, Lock=threading.Lock,
        BoundedSemaphore=threading.BoundedSemaphore))
    key = GSM.cg_cache_key('classroom', [], 'hello', 'event', 'she waves', 'b', '')
    st = svc._media_state()
    running = {'id': 'md-run', 'key': key, 'state': 'cg', 'notes': [], 'result': {'key': key}}
    st['jobs']['md-run'] = running
    status, body = svc.cg_start(_cg_payload())
    assert status == 200 and body['cached'] is False and body['media_id'] == 'md-run'


def test_an_illustration_indexed_between_the_two_locks_is_not_generated_again(tmp_path, monkeypatch):
    """B1R: the source-settings read sits between the two lock regions, so a same-key job can
    finish and write its index entry in that gap. The second region must see it, or the same
    illustration is generated (and paid for) twice."""
    svc = _service(tmp_path)
    monkeypatch.setattr(GSM, 'threading', types.SimpleNamespace(
        Thread=_NoThread, RLock=threading.RLock, Lock=threading.Lock,
        BoundedSemaphore=threading.BoundedSemaphore))
    key = GSM.cg_cache_key('classroom', [], 'hello', 'event', 'she waves', 'b', '')
    st = svc._media_state()
    runs = []
    monkeypatch.setattr(svc, '_cg_run', lambda *a, **k: runs.append(1))

    def allows(what):
        # Simulate the peer job finishing right here, between the cache check and the job start.
        if what == 'image' and not st['index'].get(key):
            st['index'][key] = {'key': key, 'kind': 'event', 'show': 's', 'because': 'b', 'line': 'l',
                                'prompt': 'p', 'body': 'b', 'cg': {'url': '/u.png'}}
        return True

    svc.source_allows = allows
    status, body = svc.cg_start(_cg_payload())
    assert status == 200 and body['cached'] is True
    assert body['result']['cg']['url'] == '/u.png'
    assert 'prompt' not in body['result'] and 'body' not in body['result']
    assert st['jobs'] == {}       # no new job for this key
    assert runs == []             # the illustration was not generated a second time


def test_an_illustration_indexed_between_the_two_locks_is_not_generated_again_cache_only(tmp_path, monkeypatch):
    """The same gap matters for ``cache_only``: a job that finishes while we do not hold the
    lock (here: right as the first check releases it) must be served, not refused as a miss."""
    svc = _service(tmp_path)
    monkeypatch.setattr(GSM, 'threading', types.SimpleNamespace(
        Thread=_NoThread, RLock=threading.RLock, Lock=threading.Lock,
        BoundedSemaphore=threading.BoundedSemaphore))
    key = GSM.cg_cache_key('classroom', [], 'hello', 'event', 'she waves', 'b', '')
    st = svc._media_state()
    entry = {'key': key, 'kind': 'event', 'show': 's', 'because': 'b', 'line': 'l',
             'prompt': 'p', 'body': 'b', 'cg': {'url': '/u.png'}}

    class _Lock:
        """Writes the finished job's index entry as the first lock region is released."""

        def __init__(self, inner, on_first_exit):
            self._inner = inner
            self._once = on_first_exit

        def __enter__(self):
            return self._inner.__enter__()

        def __exit__(self, *exc):
            result = self._inner.__exit__(*exc)
            if self._once is not None:
                action, self._once = self._once, None
                action()
            return result

        def __getattr__(self, name):
            return getattr(self._inner, name)

    st['lock'] = _Lock(st['lock'], lambda: dict.__setitem__(st['index'], key, entry))
    status, body = svc.cg_start(_cg_payload(cache_only=True))
    assert status == 200 and body['cached'] is True
    assert body['result']['cg']['url'] == '/u.png'
    assert st['jobs'] == {}


# ---------------------------------------------------------------- L6: the state is created once

def test_media_state_is_created_once_under_concurrency(tmp_path, monkeypatch):
    svc = _service(tmp_path)
    loads = []
    real_load = svc._media_load_index

    def slow_load():
        loads.append(1)
        time.sleep(0.05)   # widen the window so an unlocked first use is hit by every thread
        return real_load()

    monkeypatch.setattr(svc, '_media_load_index', slow_load)
    barrier = threading.Barrier(8, timeout=10)
    results = []

    def get():
        barrier.wait()
        results.append(svc._media_state())

    monkeypatch.setattr(GSM, '_MEDIA_STATE_LOCK', threading.Lock(), raising=False)
    threads = [threading.Thread(target=get) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert all(not t.is_alive() for t in threads)
    assert len(loads) == 1, loads            # the index is read once
    assert len({id(st) for st in results}) == 1   # everyone shares one state object


# ---------------------------------------------------------------- B: the whole index

def test_media_list_returns_the_whole_index(tmp_path):
    svc = _service(tmp_path)
    st = svc._media_state()
    for n in range(60):
        st['index']['k%02d' % n] = {'key': 'k%02d' % n, 'text': 't%d' % n,
                                    'bg': {'url': GSM.GEN_URL + 'bg%d.png' % n, 'prompt': 'p'}}
    status, body = svc.media_list()
    assert status == 200
    assert len(body['items']) == 60
    # Order is unchanged, and the prompts are still stripped.
    assert body['items'][0]['key'] == 'k00' and body['items'][-1]['key'] == 'k59'
    for item in body['items']:
        assert 'prompt' not in item['bg']
    # The index itself still holds them.
    assert st['index']['k00']['bg']['prompt'] == 'p'


def test_the_curtain_can_still_reuse_media_from_a_long_list(tmp_path):
    """Sanity: what the page actually reads (url + text/mood) survives the whole-list response."""
    svc = _service(tmp_path)
    st = svc._media_state()
    st['index']['k1'] = {'key': 'k1', 'text': '教室',
                         'bg': {'url': GSM.GEN_URL + 'bg.png', 'prompt': 'p'},
                         'bgm': {'url': GSM.GEN_URL + 'm.ogg', 'mood': 'calm', 'prompt': 'p'}}
    _, body = svc.media_list()
    item = body['items'][0]
    assert item['bg']['url'] and item['bgm']['url'] and item['bgm']['mood'] == 'calm'
    assert item['text'] == '教室'
