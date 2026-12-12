"""Theater stage service: model-call pacing / retry backoff, and the source settings store.

Covers review round 16, T6 (CodeRabbit 4786109810, 4786109823, 4786109829, 4786109840):
the pace must use a monotonic clock, the last 429 must not back off, the sources lock
must cover read → merge → replace, and ``sources_get`` must answer from one snapshot.
"""

import errno
import os
import threading
import time
from pathlib import Path

import pytest

from services.theater.stage_media import scene_media
from services.theater.stage_media import service as stage_service
from services.theater.stage_media import sources as gen_sources
from tests.fake_clock import patch_module_clock
from utils import file_utils


class _NoThreads:
    """threading stand-in whose Thread never starts (a job is recorded, not run)."""

    BoundedSemaphore = threading.BoundedSemaphore
    Lock = threading.Lock
    RLock = threading.RLock

    class Thread:
        def __init__(self, target=None, args=(), daemon=None):
            pass

        def start(self):
            pass


class _Manager:
    """Config manager stand-in: only the storage root matters here."""

    def __init__(self, root):
        self.app_docs_dir = str(root)


def _service(root):
    svc = stage_service.StageMediaService(lambda: _Manager(root))
    svc.log = lambda text: None
    return svc


def _allow_all_sources(svc):
    svc._image_status = lambda: {'available': True, 'provider': 'p', 'model': 'm', 'host': 'h'}
    svc._music_status = lambda: {'available': True, 'plugin': '为她而唱'}


# ---------------------------------------------------------------- model-call pacing

class _PacingClock:
    """time module stand-in: fixed monotonic readings, wall clock recorded, sleeps recorded."""

    def __init__(self, monotonic_values):
        self._values = list(monotonic_values)
        self.sleeps = []
        self.wall_calls = 0

    def monotonic(self):
        return self._values.pop(0)

    def time(self):   # the fix must not pace model calls by the wall clock
        self.wall_calls += 1
        return 0.0

    def sleep(self, seconds):
        self.sleeps.append(seconds)


class _AdvancingClock:
    """Both clocks advance 2 s per reading, so the 1.2 s spacing never has to wait."""

    def __init__(self, start=1000.0):
        self.now = start
        self.sleeps = []

    def _step(self):
        self.now += 2.0
        return self.now

    monotonic = _step
    time = _step

    def sleep(self, seconds):
        self.sleeps.append(seconds)


def test_model_pacing_does_not_use_the_wall_clock(monkeypatch):
    """A system clock that jumps backwards must not turn the 1.2 s spacing into a long wait.

    The service reads the monotonic clock before the sleep (to compute the wait) and again
    after it (to stamp the release); the wall clock is never consulted.
    """
    svc = stage_service.StageMediaService(lambda: None)
    calls = []
    svc._call_real_model_raw = lambda messages, **options: calls.append(1) or 'ok'
    # First call: 1000.0 before, 1000.0 after (no wait). Second: 1000.5 before, 1001.2 after
    # the 0.7 s wait. A wall clock that jumped back 30 s is what the fix must ignore.
    clock = _PacingClock([1000.0, 1000.0, 1000.5, 1001.2])
    monkeypatch.setattr(stage_service, 'time', clock)

    svc._call_real_model([{'role': 'user', 'content': 'hi'}])
    svc._call_real_model([{'role': 'user', 'content': 'hi'}])
    assert len(calls) == 2
    # Neither reading came from time.time(); the spacing is measured on the monotonic clock.
    assert clock.wall_calls == 0
    # The 1.2 s spacing itself is kept: the second call waits 0.7 s, not ~31 s.
    assert clock.sleeps == [0.7000000000000455]


def test_the_last_rate_limit_failure_does_not_back_off(monkeypatch):
    """Four 429s: three backoffs (2.5 / 5 / 7.5) and then the error, with no 10 s wait."""
    svc = stage_service.StageMediaService(lambda: None)
    attempts = []
    clock = _AdvancingClock()

    def rate_limited(messages, **options):
        attempts.append(1)
        raise RuntimeError('model_http_429')

    svc._call_real_model_raw = rate_limited
    monkeypatch.setattr(stage_service, 'time', clock)
    with pytest.raises(RuntimeError, match='model_http_429'):
        svc._call_real_model([{'role': 'user', 'content': 'hi'}])
    assert len(attempts) == 4
    # No 10 s sleep after the last failure: it would only delay the error and the fallback.
    assert clock.sleeps == [2.5, 5.0, 7.5]


class _ReleaseClock:
    """Monotonic clock where sleep really advances it (no real sleeping).

    ``release_times`` records what the service wrote into ``pace['t']`` (the last reading
    before the request went out), so the test can measure the spacing between calls.
    """

    def __init__(self, start=1000.0):
        self.now = start
        self.sleeps = []
        self.readings = []

    def monotonic(self):
        self.readings.append(self.now)
        return self.now

    def time(self):
        raise AssertionError('the pace must use the monotonic clock')

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds      # a real sleep advances the clock by as much


def test_three_calls_are_at_least_1_2_seconds_apart(monkeypatch):
    """Recording the pre-sleep reading loses the spacing between calls.

    Each request takes 0.1 s after its release. With the time stamped before the sleep
    instead of after it, the stamp is stale by however long the wait was, so the third
    call can start only ~0.1 s after the previous one.
    """
    svc = stage_service.StageMediaService(lambda: None)
    released = []
    svc._call_real_model_raw = lambda messages, **options: released.append(clock.now) or 'ok'
    clock = _ReleaseClock()
    monkeypatch.setattr(stage_service, 'time', clock)

    for _ in range(3):
        svc._call_real_model([{'role': 'user', 'content': 'hi'}])
        clock.now += 0.1         # the request itself takes 0.1 s

    # Each call must have been released at least 1.2 s after the previous one.
    gaps = [b - a for a, b in zip(released, released[1:])]
    assert all(gap >= 1.2 for gap in gaps), released


# ---------------------------------------------------------------- sources: the write lock

def test_sources_put_reads_and_writes_inside_the_lock(tmp_path, monkeypatch):
    """The lock must cover the read as well: reading outside it lets a later write restore
    a field an earlier request just cleared."""
    svc = _service(tmp_path)
    _allow_all_sources(svc)
    locked = []
    real = svc._sources_prefs

    def spy():
        locked.append(gen_sources._lock.locked())
        return real()

    monkeypatch.setattr(svc, '_sources_prefs', spy)
    status, _ = svc.sources_put({'image': 'api'})
    assert status == 200
    # The read that the write merges into happened with the lock held. The answer is built
    # after the lock is released (it resolves image settings and looks for the music plugin,
    # which other saves need not wait for), so only the first read is checked.
    assert locked and locked[0] is True, locked


def test_two_tabs_changing_different_sources_keep_both_changes(tmp_path):
    """One tab turns images off, another turns music on: both must survive, in any order."""
    svc = _service(tmp_path)
    _allow_all_sources(svc)
    os.makedirs(svc.data_dir)
    for _ in range(5):
        Path(svc.prefs_file).write_text('{"image": "api", "music": "off"}', encoding='utf-8')
        gate = threading.Barrier(2, timeout=5)
        results = []

        errors = []

        def save(payload):
            try:
                gate.wait()
                results.append(svc.sources_put(payload))
            except BaseException as exc:   # a save that dies must fail the test with its reason
                errors.append(exc)

        threads = [threading.Thread(target=save, args=({'image': 'off'},)),
                   threading.Thread(target=save, args=({'music': 'plugin'},))]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        assert all(not t.is_alive() for t in threads)
        assert errors == []
        assert [state for state, _ in results] == [200, 200]
        # The later write must not put back what the earlier one removed.
        assert svc._sources_prefs() == {'image': 'off', 'music': 'plugin'}


def test_sources_put_changes_only_the_fields_it_is_given(tmp_path):
    svc = _service(tmp_path)
    _allow_all_sources(svc)
    os.makedirs(svc.data_dir)
    Path(svc.prefs_file).write_text('{"image": "api", "music": "off"}', encoding='utf-8')
    status, body = svc.sources_put({'music': 'plugin'})
    assert status == 200 and body['image'] == 'api' and body['music'] == 'plugin'
    assert svc.sources_put({'music': 'loud'})[0] == 400
    assert svc._sources_prefs() == {'image': 'api', 'music': 'plugin'}


def _busy_error():
    """The error Windows raises while another handle holds the target of a replace."""
    exc = PermissionError(errno.EACCES, 'Access is denied')
    exc.winerror = 5
    return exc


def test_sources_put_retries_a_busy_replace_and_answers_from_what_it_saved(tmp_path, monkeypatch):
    """A busy sources.json must not kill the save, and the answer must not reopen the file.

    The reply is built from the merged snapshot after the lock is released: reading the
    file back there would open it while a waiting save is about to replace it.
    """
    svc = _service(tmp_path)
    _allow_all_sources(svc)
    os.makedirs(svc.data_dir)
    Path(svc.prefs_file).write_text('{"image": "api", "music": "off"}', encoding='utf-8')
    prefs_reads, status_reads, sleeps = [], [], []
    real_prefs, real_image_status = svc._sources_prefs, svc._image_status

    def prefs_spy():
        prefs_reads.append(gen_sources._lock.locked())
        return real_prefs()

    def image_status_spy():
        status_reads.append(gen_sources._lock.locked())
        return real_image_status()

    real_replace = os.replace
    replace_calls = []

    def flaky_replace(src, dst):
        replace_calls.append(1)
        if len(replace_calls) == 1:
            raise _busy_error()
        return real_replace(src, dst)

    monkeypatch.setattr(svc, '_sources_prefs', prefs_spy)
    monkeypatch.setattr(svc, '_image_status', image_status_spy)
    monkeypatch.setattr(os, 'replace', flaky_replace)
    patch_module_clock(monkeypatch, file_utils, sleep=sleeps.append)

    status, body = svc.sources_put({'music': 'plugin'})

    assert status == 200
    assert body['image'] == 'api' and body['music'] == 'plugin'
    assert body['effective'] == {'image': True, 'music': True}
    assert len(replace_calls) == 2
    assert sleeps == [file_utils._REPLACE_RETRY_BACKOFF_S[0]]
    # One read, inside the lock, to merge into; the answer does not read the file again.
    assert prefs_reads == [True]
    # The availability checks stay outside the lock.
    assert status_reads == [False]
    monkeypatch.undo()
    assert svc._sources_prefs() == {'image': 'api', 'music': 'plugin'}
    assert [name for name in os.listdir(svc.data_dir) if name != 'sources.json'] == []


def test_sources_put_succeeds_while_a_reader_briefly_holds_the_file(tmp_path, monkeypatch):
    """A reader that has the file open for a moment (Windows refuses the replace then) is waited out."""
    svc = _service(tmp_path)
    _allow_all_sources(svc)
    os.makedirs(svc.data_dir)
    Path(svc.prefs_file).write_text('{"image": "api", "music": "off"}', encoding='utf-8')
    reader_opened, release_reader, reader_closed = (threading.Event() for _ in range(3))
    reader_errors = []
    backoffs = []

    def read_slowly():
        try:
            with open(svc.prefs_file, 'r', encoding='utf-8') as handle:
                reader_opened.set()
                release_reader.wait(5)
                handle.read()
        except BaseException as exc:
            reader_errors.append(exc)
        finally:
            reader_closed.set()

    def release_while_backing_off(seconds):
        # The writer is backing off because the reader still has the file: let it go now.
        backoffs.append(seconds)
        release_reader.set()
        reader_closed.wait(5)

    patch_module_clock(monkeypatch, file_utils, sleep=release_while_backing_off)
    reader = threading.Thread(target=read_slowly)
    reader.start()
    try:
        assert reader_opened.wait(5)
        status, body = svc.sources_put({'image': 'off'})
    finally:
        release_reader.set()
        reader.join(10)
    assert not reader.is_alive()
    assert reader_errors == []
    if os.name == 'nt':
        # Windows refuses the replace while the reader has the file: the wait really happened.
        # Elsewhere the replace goes through at once and this test only checks the save.
        assert backoffs
    assert status == 200
    assert body['image'] == 'off' and body['music'] == 'off'
    monkeypatch.undo()
    assert svc._sources_prefs() == {'image': 'off', 'music': 'off'}


def test_sources_prefs_rides_out_a_busy_read(tmp_path, monkeypatch):
    """A read that hits a replace in progress is retried, not turned into the defaults."""
    svc = _service(tmp_path)
    os.makedirs(svc.data_dir)
    Path(svc.prefs_file).write_text('{"image": "api", "music": "plugin"}', encoding='utf-8')
    real_read = file_utils.read_json
    reads, sleeps = [], []

    def flaky_read(path, **kwargs):
        reads.append(1)
        if len(reads) == 1:
            raise _busy_error()
        return real_read(path, **kwargs)

    monkeypatch.setattr(file_utils, 'read_json', flaky_read)
    patch_module_clock(monkeypatch, file_utils, sleep=sleeps.append)
    assert svc._sources_prefs() == {'image': 'api', 'music': 'plugin'}
    assert len(reads) == 2
    assert sleeps == [file_utils._REPLACE_RETRY_BACKOFF_S[0]]


def test_sources_put_aborts_on_a_persistent_read_error_without_overwriting_the_file(tmp_path, monkeypatch):
    """A read that stays busy must abort the save, not merge into defaults and write back.

    Only a missing or malformed file means "no choices yet"; the read-only answers keep
    falling back to the defaults, but a save that cannot see the stored choices must not
    replace the fields the request did not mention.
    """
    svc = _service(tmp_path)
    _allow_all_sources(svc)
    os.makedirs(svc.data_dir)
    Path(svc.prefs_file).write_text('{"image": "api", "music": "off"}', encoding='utf-8')
    sleeps = []
    warnings = []

    def always_busy(path, **kwargs):
        raise _busy_error()

    monkeypatch.setattr(file_utils, 'read_json', always_busy)
    monkeypatch.setattr(gen_sources.logger, 'warning', lambda msg, *args, **kwargs: warnings.append(msg % args if args else msg))
    patch_module_clock(monkeypatch, file_utils, sleep=sleeps.append)
    with pytest.raises(PermissionError):
        svc.sources_put({'music': 'plugin'})
    assert len(sleeps) == len(file_utils._REPLACE_RETRY_BACKOFF_S)
    # The read-only answers do not fail: they fall back to the defaults, and say so in the log.
    status, body = svc.sources_get()
    assert status == 200 and body['image'] == 'off' and body['music'] == 'off'
    assert svc.source_allows('image') is False
    assert len(warnings) == 2 and all('sources.json unreadable' in line for line in warnings)
    monkeypatch.undo()
    # The stored choices were not replaced by the defaults.
    assert svc._sources_prefs() == {'image': 'api', 'music': 'off'}

    # A malformed file is still "no choices yet": the save goes ahead from the defaults.
    Path(svc.prefs_file).write_text('{not json', encoding='utf-8')
    status, body = svc.sources_put({'music': 'plugin'})
    assert status == 200 and body['image'] == 'off' and body['music'] == 'plugin'
    assert svc._sources_prefs() == {'image': 'off', 'music': 'plugin'}


# ---------------------------------------------------------------- sources: one snapshot

def test_sources_get_computes_effective_from_one_snapshot(tmp_path, monkeypatch):
    """image=api + status.image.available must not come back with effective.image=false
    because source_allows() re-read the file after another request changed it."""
    svc = _service(tmp_path)
    reads = []

    def prefs():
        reads.append(1)
        # A later write would say 'off'; a second read in the same response would see it.
        return {'image': 'off', 'music': 'off'} if reads[0] > 1 else {'image': 'api', 'music': 'off'}

    _allow_all_sources(svc)
    svc._music_status = lambda: {'available': False}
    monkeypatch.setattr(svc, '_sources_prefs', prefs)
    status, body = svc.sources_get()
    assert status == 200
    assert len(reads) == 1   # each choice and each availability is read once
    assert body['image'] == 'api'
    assert body['status']['image'] == {'available': True, 'provider': 'p', 'model': 'm', 'host': 'h'}
    # effective is computed from the same values the response reports.
    assert body['effective'] == {'image': True, 'music': False}


# ---------------------------------------------------------------- prompts stay out of responses
# The stripping lives in scene_media._public_media() and is applied by the entry points
# there; every response that hands a result or an index entry to the page goes through it.

def _media_service(tmp_path):
    svc = _service(tmp_path)
    svc.source_allows = lambda what: True
    return svc


def test_public_media_keeps_callers_fields_and_drops_prompts():
    """The helper itself: prompt / body go at any depth, everything else survives."""
    src = {'key': 'k', 'text': 't', 'state': 'done', 'notes': ['n'],
           'prompt': 'top', 'body': 'top body', 'provider_prompt': 'not a prompt field',
           'bg': {'url': '/bg.png', 'prompt': 'bg', 'summary': 's', 'body': 'bg body'},
           'card': {'title': 't', 'bg': {'summary': 's', 'prompt': 'card bg'}}}
    out = scene_media._public_media(src)
    assert 'prompt' not in out and 'body' not in out
    assert 'prompt' not in out['bg'] and 'body' not in out['bg']
    assert 'prompt' not in out['card']['bg']
    # A similarly named field is not touched, and readable fields survive.
    assert out['provider_prompt'] == 'not a prompt field'
    assert out['bg']['url'] == '/bg.png' and out['key'] == 'k' and out['notes'] == ['n']
    assert out['card']['title'] == 't'


def test_media_status_hides_the_model_prompts(tmp_path):
    """A CG job's result carries ``body`` / ``prompt``; the status response must not."""
    svc = _media_service(tmp_path)
    st = svc._media_state()
    st['jobs']['md-cg'] = {'id': 'md-cg', 'key': 'cg_k', 'state': 'done', 'notes': [],
                           'result': {'key': 'cg_k', 'kind': 'event', 'show': 's', 'because': 'b',
                                      'line': 'l', 'body': 'an English image body',
                                      'prompt': 'a longer prompt', 'check': 'ok',
                                      'quality': 0.8, 'cg': {'url': '/u.png', 'model': 'm', 'bytes': 3}}}
    status, body = svc.media_status('md-cg')
    assert status == 200
    assert 'prompt' not in body['result'] and 'body' not in body['result']
    # What the page needs is still there.
    assert body['result']['cg']['url'] == '/u.png' and body['result']['check'] == 'ok'
    assert body['result']['line'] == 'l' and body['state'] == 'done'


def test_media_status_hides_a_background_prompt(tmp_path):
    """``result.bg`` (written by _media_bg) keeps its url but loses its prompt."""
    svc = _media_service(tmp_path)
    st = svc._media_state()
    st['jobs']['md-bg'] = {'id': 'md-bg', 'key': 'k', 'state': 'bg', 'notes': [],
                           'result': {'key': 'k', 'text': 't',
                                      'bg': {'url': '/bg.png', 'summary': 's', 'prompt': 'p',
                                             'model': 'm', 'bytes': 7, 'style': 'st', 'quality': 0.7}}}
    status, body = svc.media_status('md-bg')
    assert status == 200
    assert 'prompt' not in body['result']['bg'] and body['result']['bg']['url'] == '/bg.png'
    # The job table itself is unchanged: a later regeneration still has the prompt.
    assert st['jobs']['md-bg']['result']['bg']['prompt'] == 'p'


def test_media_list_hides_prompts(tmp_path):
    svc = _media_service(tmp_path)
    st = svc._media_state()
    st['index']['k1'] = {'key': 'k1', 'text': 't',
                         'bg': {'url': '/bg.png', 'prompt': 'bg prompt'},
                         'bgm': {'url': '/m.ogg', 'mood': 'calm', 'prompt': 'bgm prompt'}}
    status, body = svc.media_list()
    assert status == 200
    entry = body['items'][0]
    assert 'prompt' not in entry['bg'] and 'prompt' not in entry['bgm']
    assert entry['bg']['url'] == '/bg.png' and entry['bgm']['mood'] == 'calm'
    # The index still holds them (the page just does not receive them).
    assert st['index']['k1']['bg']['prompt'] == 'bg prompt'


def test_media_status_hides_prompts_inside_the_scene_card(tmp_path):
    """The card (``result.card``) carries bg / bgm prompts two levels down; they must go too."""
    svc = _media_service(tmp_path)
    st = svc._media_state()
    card = {'title': 't', 'bg': {'summary': 's', 'prompt': 'card bg prompt'},
            'bgm': {'mood': 'calm', 'bpm': 80, 'prompt': 'card bgm prompt'}}
    st['jobs']['md-card'] = {'id': 'md-card', 'key': 'k', 'state': 'card', 'notes': [],
                             'result': {'key': 'k', 'text': 't', 'card': card,
                                        'bg': {'url': '/bg.png', 'prompt': 'outer bg prompt'}}}
    status, body = svc.media_status('md-card')
    assert status == 200
    result = body['result']
    assert 'prompt' not in result['card']['bg'] and 'prompt' not in result['card']['bgm']
    assert 'prompt' not in result['bg']
    # The readable card fields survive.
    assert result['card']['title'] == 't' and result['card']['bgm']['bpm'] == 80
    # The job keeps its prompts for a later regeneration.
    assert st['jobs']['md-card']['result']['card']['bg']['prompt'] == 'card bg prompt'


def test_media_status_of_a_missing_job_is_unchanged(tmp_path):
    svc = _media_service(tmp_path)
    assert svc.media_status('md-nope') == (404, {'ok': False, 'reason': 'media_not_found'})


def test_media_start_cache_hit_returns_no_prompt(tmp_path, monkeypatch):
    """The cached media_start return used to hand back the index entry with its prompt."""
    svc = _media_service(tmp_path)
    st = svc._media_state()
    key = scene_media.norm_key('教室')
    st['index'][key] = {'key': key, 'text': '教室',
                        'bg': {'url': '/bg.png', 'prompt': 'a bg prompt'},
                        'bgm': {'url': '/m.ogg', 'prompt': 'a bgm prompt'}}
    monkeypatch.setattr(scene_media, 'threading', _NoThreads())
    status, body = svc.media_start({'text': '教室', 'want': ['bg', 'bgm']})
    assert status == 200 and body['cached'] is True
    assert 'prompt' not in body['result']['bg'] and 'prompt' not in body['result']['bgm']
    assert body['result']['bg']['url'] == '/bg.png'
    # Only the copy sent to the page is cleaned.
    assert st['index'][key]['bg']['prompt'] == 'a bg prompt'


def test_media_start_hit_while_a_background_retry_is_on_hold_returns_no_prompt(tmp_path, monkeypatch):
    """The second cache-hit return (a recent background failure) is cleaned too."""
    svc = _media_service(tmp_path)
    st = svc._media_state()
    key = scene_media.norm_key('教室')
    # No URL on the background: the request really reaches the cooldown branch (with a URL it
    # would return from the ordinary cache hit first).
    st['index'][key] = {'key': key, 'text': '教室', 'bg_failed_at': time.time(),
                        'bg': {'prompt': 'a bg prompt'}}
    monkeypatch.setattr(scene_media, 'threading', _NoThreads())
    status, body = svc.media_start({'text': '教室', 'want': ['bg']})
    assert status == 200 and body['cached'] is True and body['missing'] == {'bg': 'cooldown'}
    assert 'prompt' not in body['result']['bg']
    assert st['index'][key]['bg']['prompt'] == 'a bg prompt'
    assert st['jobs'] == {}, 'no job is started during the cooldown'


def test_cg_start_cache_hit_returns_no_prompt_or_body(tmp_path, monkeypatch):
    """The illustration cache hit used to return the stored prompt and body."""
    svc = _media_service(tmp_path)
    st = svc._media_state()
    key = scene_media.cg_cache_key('classroom', [], 'hello', 'event', 'she waves', 'b', '')
    st['index'][key] = {'key': key, 'kind': 'event', 'show': 's', 'because': 'b', 'line': 'l',
                        'prompt': 'a cg prompt', 'body': 'a cg body', 'check': 'ok',
                        'cg': {'url': '/u.png'}}
    monkeypatch.setattr(scene_media, 'threading', _NoThreads())
    status, body = svc.cg_start({'line': 'hello', 'scene': 'classroom',
                                 'cg': {'kind': 'event', 'show': 'she waves', 'because': 'b'}})
    assert status == 200 and body['cached'] is True
    assert 'prompt' not in body['result'] and 'body' not in body['result']
    assert body['result']['cg']['url'] == '/u.png' and body['result']['check'] == 'ok'
    # The index still holds them for a later reuse.
    assert st['index'][key]['prompt'] == 'a cg prompt' and st['index'][key]['body'] == 'a cg body'
