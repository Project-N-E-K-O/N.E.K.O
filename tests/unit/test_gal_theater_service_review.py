"""Generation-service input checks and job bookkeeping."""

import os
import subprocess
import sys
import threading
import types

import pytest

from services.gal_theater import gal_paths, gen_expr_binding, gen_scene_media, gen_service, gen_sources
from services.gal_theater import gen_image_quality as IQ


# ---------------------------------------------------------------- scene media jobs

class _Media(gen_scene_media.SceneMediaMixin, gen_scene_media.SceneCGMixin):
    allow_model_calls = True
    _model_config = {'model': 'm'}

    def __init__(self):
        self.logs = []

    def log(self, text):
        self.logs.append(text)

    def source_allows(self, what):
        return True


@pytest.fixture
def media(tmp_path, monkeypatch):
    monkeypatch.setattr(gen_scene_media, 'INDEX_FILE', str(tmp_path / 'index.json'))
    monkeypatch.setattr(gen_scene_media, 'GEN_DIR', str(tmp_path / 'gen'))
    monkeypatch.setattr(gen_scene_media, 'threading', types.SimpleNamespace(
        Thread=_NoThread, RLock=threading.RLock, Lock=threading.Lock))
    return _Media()


class _NoThread:
    def __init__(self, target=None, args=(), daemon=None):
        pass

    def start(self):
        pass


def test_active_job_without_the_requested_kind_is_not_reused(media):
    status, first = media.media_start({'text': '教室', 'want': ['bg']})
    assert status == 202
    status, again = media.media_start({'text': '教室', 'want': ['bg']})
    assert again['media_id'] == first['media_id']
    status, music = media.media_start({'text': '教室', 'want': ['bgm']})
    assert status == 202 and music['media_id'] != first['media_id']
    assert media._media_state()['jobs'][music['media_id']]['want'] == ['bgm']


def test_wrong_typed_scene_card_falls_back_to_the_local_card(media, monkeypatch):
    calls = []

    def fake_call(messages, **options):
        calls.append(1)
        return '{"bg": "classroom", "bgm": {}}'

    monkeypatch.setattr(media, '_call_real_model', fake_call, raising=False)
    monkeypatch.setattr(gen_scene_media, 'time', _NoSleepTime())
    card = media._media_card('放学后的教室')
    assert len(calls) == 3
    # The local card, plus why it was used (shown in the job notes and result.card).
    assert card == dict(gen_scene_media.local_card('放学后的教室'), fallback='bad_card')


def test_failed_model_call_reason_reaches_the_job_notes(media, monkeypatch):
    def failing(messages, **options):
        raise RuntimeError('model_http_400')

    monkeypatch.setattr(media, '_call_real_model', failing, raising=False)
    monkeypatch.setattr(gen_scene_media, 'time', _NoSleepTime())
    monkeypatch.setattr(media, '_media_save_index', lambda: None)
    job = {'id': 'md-9', 'key': 'k9', 'text': 'rainy night', 'want': [], 'state': 'queued', 'notes': [],
           'result': {'key': 'k9', 'text': 'rainy night'}}
    media._media_run(job)
    assert job['state'] == 'done'
    assert job['result']['card']['fallback'] == 'model_http_400'
    assert any('model_http_400' in note for note in job['notes'])


def test_scene_card_prompt_is_english_and_names_the_user_language(media, monkeypatch):
    seen = []

    def fake_call(messages, **options):
        seen.append((messages, options))
        return '{"title": "t", "bg": {"prompt": "a room"}, "bgm": {}}'

    monkeypatch.setattr(media, '_call_real_model', fake_call, raising=False)
    media._media_card('教室', lang='ja-JP')
    [(messages, options)] = seen
    system = messages[0]['content']
    assert 'Japanese' in system and not any('\u4e00' <= ch <= '\u9fff' for ch in system)
    # Provider specifics (thinking, response_format) are left to the shared chat client.
    assert set(options) == {'operation', 'max_tokens'}
    for text in (gen_scene_media.CARD_SYSTEM, gen_scene_media.CG_SYSTEM):
        assert 'twin tails' not in text and 'cat ears' not in text and 'boy' not in text


@pytest.mark.parametrize('lang, name', [('zh-CN', 'Simplified Chinese'), ('zh_TW', 'Traditional Chinese'),
                                        ('en-US', 'English'), ('ja', 'Japanese'), ('xx', 'English')])
def test_language_name(lang, name):
    assert gen_scene_media.language_name(lang) == name


class _NoSleepTime:
    def __getattr__(self, name):
        import time as _time
        return getattr(_time, name)

    @staticmethod
    def sleep(seconds):
        pass


def test_job_is_done_only_after_the_index_is_saved(media, monkeypatch):
    monkeypatch.setattr(media, '_media_card', lambda text, lang=None: {'title': 't', 'bg': {}, 'bgm': {}})
    monkeypatch.setattr(media, '_media_bg', lambda key, card: {'url': '/x.png'})
    seen = {}

    def failing_save():
        seen['state_during_save'] = job['state']
        raise OSError('disk full')

    monkeypatch.setattr(media, '_media_save_index', failing_save)
    job = {'id': 'md-1', 'key': 'k1', 'text': 't', 'want': ['bg'], 'state': 'queued', 'notes': [],
           'result': {'key': 'k1', 'text': 't'}}
    media._media_run(job)
    assert seen['state_during_save'] != 'done'
    assert job['state'] == 'failed'
    # The unsaved entry is rolled back, so it is not offered as reusable cache.
    assert 'k1' not in media._media_state()['index']


def test_unknown_free_memory_never_counts_as_enough(media, monkeypatch):
    # No Windows memory API and no psutil: the amount is unknown, not "plenty".
    monkeypatch.setattr(gen_scene_media, '_windows_commit_free_gb', lambda: None)
    monkeypatch.setitem(sys.modules, 'psutil', None)
    assert media._commit_free_gb() is None
    with pytest.raises(RuntimeError, match='memory_unknown'):
        media._wait_for_memory()


def test_windows_memory_api_is_only_used_on_windows(monkeypatch):
    monkeypatch.setattr(gen_scene_media.sys, 'platform', 'linux')
    assert gen_scene_media._windows_commit_free_gb() is None


def test_finished_jobs_are_bounded(media, monkeypatch):
    st = media._media_state()
    now = 10_000.0
    for n in range(gen_scene_media.MAX_FINISHED_JOBS + 20):
        st['jobs']['md-%d' % n] = {'id': 'md-%d' % n, 'key': 'k', 'state': 'done', 'finished_at': now - n}
    st['jobs']['md-old'] = {'id': 'md-old', 'key': 'k', 'state': 'failed',
                            'finished_at': now - gen_scene_media.FINISHED_JOB_TTL - 1}
    st['jobs']['md-run'] = {'id': 'md-run', 'key': 'k', 'state': 'bg'}
    media._media_prune_jobs(st, now=now)
    assert 'md-run' in st['jobs'] and 'md-old' not in st['jobs']
    finished = [j for j in st['jobs'].values() if j['state'] in ('done', 'failed')]
    assert len(finished) == gen_scene_media.MAX_FINISHED_JOBS
    assert 'md-0' in st['jobs']   # the newest are kept


def test_missing_ffmpeg_is_reported_before_the_gpu_run(media, monkeypatch):
    monkeypatch.setattr(gen_scene_media.shutil, 'which', lambda name: None)
    monkeypatch.setattr(gen_scene_media, 'run_child', lambda *a, **k: pytest.fail('ACE must not start'))
    with pytest.raises(RuntimeError, match='ffmpeg_missing'):
        media._media_bgm('k1', {'bgm': {'prompt': 'p', 'bpm': 80}}, 60)


def test_ace_work_files_are_removed_after_a_run(media, tmp_path, monkeypatch):
    work = tmp_path / 'ace'
    work.mkdir()
    monkeypatch.setattr(gen_scene_media, 'ACE_WORK', str(work))
    monkeypatch.setattr(gen_scene_media.shutil, 'which', lambda name: '/usr/bin/ffmpeg')
    monkeypatch.setattr(media, '_wait_for_memory', lambda: 99)
    other = work / 'job_other.json'
    other.write_text('{}', encoding='utf-8')

    def fake_child(cmd, **kwargs):
        if cmd[0] == '/usr/bin/ffmpeg':
            open(cmd[-1], 'wb').close()
            return 0
        wav = work / 'bgm_k1_0.wav'
        wav.write_bytes(b'RIFF')
        (work / 'result_k1.json').write_text('{"ok": true, "wav": "%s"}' % wav.as_posix(), encoding='utf-8')
        return 0

    monkeypatch.setattr(gen_scene_media, 'run_child', fake_child)
    out = media._media_bgm('k1', {'bgm': {'prompt': 'p', 'bpm': 80}}, 60)
    assert out['url'].endswith('bgm_k1.ogg')
    assert sorted(p.name for p in work.iterdir()) == ['job_other.json']


def test_failed_ace_run_keeps_only_its_log(media, tmp_path, monkeypatch):
    work = tmp_path / 'ace'
    work.mkdir()
    monkeypatch.setattr(gen_scene_media, 'ACE_WORK', str(work))
    monkeypatch.setattr(gen_scene_media.shutil, 'which', lambda name: '/usr/bin/ffmpeg')
    monkeypatch.setattr(media, '_wait_for_memory', lambda: 99)
    monkeypatch.setattr(gen_scene_media, 'run_child', lambda cmd, **k: 3)
    with pytest.raises(RuntimeError, match='ace_failed_rc3'):
        media._media_bgm('k1', {'bgm': {'prompt': 'p', 'bpm': 80}}, 60)
    assert sorted(p.name for p in work.iterdir()) == ['last_failed_log.txt']


def test_helper_processes_get_no_console_and_are_killed_with_the_service(monkeypatch):
    seen = {}

    class _Proc:
        pid = 4242

        def wait(self, timeout=None):
            seen['tracked'] = self in gen_scene_media._CHILDREN
            gen_scene_media.kill_children()
            return -9

        def kill(self):
            seen['killed'] = True

    def fake_popen(cmd, **kwargs):
        seen['flags'] = kwargs.get('creationflags')
        return _Proc()

    monkeypatch.setattr(gen_scene_media.subprocess, 'Popen', fake_popen)
    monkeypatch.setitem(sys.modules, 'psutil', None)   # tree lookup unavailable: the child itself is killed
    assert gen_scene_media.run_child(['ace'], timeout=5) == -9
    expected = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if sys.platform == 'win32' else 0
    assert seen == {'flags': expected, 'tracked': True, 'killed': True}
    assert not gen_scene_media._CHILDREN


def test_moods_and_local_cards_understand_other_languages():
    # Chinese results are unchanged; English / Japanese / Traditional Chinese words now count too.
    assert IQ.mood_key('放学后的教室') == 'dusk' and IQ.mood_key('下雨的回忆') == 'memory'
    assert IQ.mood_key('a rainy street') == 'rain' and IQ.mood_key('train station') == 'default'
    assert IQ.mood_key('思い出の公園') == 'memory' and IQ.mood_key('離別的車站') == 'sad'
    assert gen_scene_media.local_card('紧张的追逐')['bgm']['key'] == 'D minor'
    assert gen_scene_media.local_card('a tense chase')['bgm']['key'] == 'D minor'
    assert gen_scene_media.local_card('別れの駅')['bgm']['key'] == 'A minor'
    assert gen_scene_media.local_card('a sunny park')['bgm']['key'] == 'C major'


def test_unknown_names_do_not_become_placeholders():
    svc = gen_service.GenService.__new__(gen_service.GenService)
    svc._user_profile = None
    assert svc.authoring_names() == {'catgirl_name': '', 'player_name': ''}


# ---------------------------------------------------------------- model reply shape

def _svc_with_client(monkeypatch, behave):
    """GenService whose chat client (utils.llm_client.create_chat_llm) is faked."""
    import utils.llm_client as llm
    built = []

    class _Client:
        def __init__(self, **kwargs):
            built.append(kwargs)

        def invoke(self, messages, **overrides):
            return behave(messages, overrides)

        def close(self):
            built.append('closed')

    monkeypatch.setattr(llm, 'create_chat_llm', lambda **kwargs: _Client(**kwargs))
    svc = gen_service.GenService.__new__(gen_service.GenService)
    svc._model_config = {'model': 'm', 'base_url': 'https://model.invalid/v1', 'api_key': 'k',
                         'provider_type': 'openai_compatible'}
    svc.max_output_tokens = 100
    svc.log = lambda text: None
    return svc, built


def test_model_call_goes_through_the_shared_chat_client(monkeypatch):
    from utils.llm_client import LLMResponse
    svc, built = _svc_with_client(monkeypatch, lambda m, o: LLMResponse(
        content='ok', response_metadata={'token_usage': {'total_tokens': 3}, 'finish_reason': 'stop'}))
    reply = svc._call_real_model_raw([{'role': 'user', 'content': 'hi'}], max_tokens=5000)
    assert reply.content == 'ok' and reply.finish_reason == 'stop' and reply.usage == {'total_tokens': 3}
    kwargs = built[0]
    # Budget capped by the service limit, a timeout, no SDK retries; thinking / token field
    # names are resolved by create_chat_llm itself.
    assert kwargs['max_completion_tokens'] == 100 and kwargs['timeout'] == 180 and kwargs['max_retries'] == 0
    assert 'extra_body' not in kwargs and built[-1] == 'closed'


def test_provider_errors_become_stable_codes(monkeypatch):
    class RateLimitError(Exception):
        status_code = 429

    class APITimeoutError(Exception):
        pass

    class APIConnectionError(Exception):
        pass

    for exc, code in ((RateLimitError(), 'model_http_429'), (APITimeoutError(), 'model_timeout'),
                      (APIConnectionError(), 'model_unreachable'), (ValueError('x'), 'model_bad_response')):
        def boom(m, o, exc=exc):
            raise exc
        svc, _ = _svc_with_client(monkeypatch, boom)
        with pytest.raises(RuntimeError, match=code):
            svc._call_real_model_raw([{'role': 'user', 'content': 'hi'}])
    from utils.llm_client import LLMResponse
    svc, _ = _svc_with_client(monkeypatch, lambda m, o: LLMResponse(content=['not', 'text']))
    with pytest.raises(RuntimeError, match='model_bad_response'):
        svc._call_real_model_raw([{'role': 'user', 'content': 'hi'}])


# ---------------------------------------------------------------- system proxy

def test_explicit_proxy_and_direct_hosts_are_kept(monkeypatch):
    import socket
    import urllib.request

    class _Conn:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    for k in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy', 'NO_PROXY', 'no_proxy'):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(urllib.request, 'getproxies_registry', lambda: {'https': 'sys.proxy:8080'}, raising=False)
    monkeypatch.setattr(socket, 'create_connection', lambda addr, timeout=None: _Conn())
    monkeypatch.setenv('HTTP_PROXY', 'http://user.proxy:3128')
    monkeypatch.setenv('NO_PROXY', 'model.internal')
    assert gal_paths.use_system_proxy() == 'http://sys.proxy:8080'
    assert os.environ['HTTP_PROXY'] == 'http://user.proxy:3128'
    assert os.environ['HTTPS_PROXY'] == 'http://sys.proxy:8080'
    assert 'model.internal' in os.environ['NO_PROXY'].split(',')
    assert '127.0.0.1' in os.environ['NO_PROXY'].split(',')
    # Both schemes set explicitly: nothing is touched.
    monkeypatch.setenv('HTTPS_PROXY', 'http://user.proxy:3128')
    assert gal_paths.use_system_proxy() is None


# ---------------------------------------------------------------- stored settings

def test_sources_file_that_is_not_an_object_uses_defaults(tmp_path, monkeypatch):
    prefs = tmp_path / 'sources.json'
    prefs.write_text('[1]', encoding='utf-8')
    monkeypatch.setattr(gen_sources, 'PREFS_FILE', str(prefs))
    out = gen_sources.SourcesMixin()._sources_prefs()
    assert out == gen_sources.DEFAULTS == {'image': 'off', 'music': 'off'}


def test_music_needs_consent_and_old_setup_flag_is_dropped(tmp_path, monkeypatch):
    prefs = tmp_path / 'sources.json'
    prefs.write_text('{"image": "api", "setup_done": true}', encoding='utf-8')
    monkeypatch.setattr(gen_sources, 'PREFS_FILE', str(prefs))
    src = gen_sources.SourcesMixin()
    monkeypatch.setattr(src, '_image_status', lambda: {'available': False}, raising=False)
    assert src._sources_prefs() == {'image': 'api', 'music': 'off'}
    status, body = src.sources_put({'music': 'plugin'})
    assert status == 200 and body['music'] == 'plugin' and 'setup_done' not in body
    assert src.sources_put({'music': 'loud'})[0] == 400


@pytest.fixture
def bindings(tmp_path, monkeypatch):
    monkeypatch.setattr(gen_expr_binding, 'BIND_DIR', str(tmp_path / 'expr'))
    return gen_expr_binding.ExprBindingMixin()


def test_non_list_binding_category_is_skipped(bindings):
    status, rec = bindings.expr_binding_put('mb-abcdef', {
        'bind': {'happy': {'src': 'expr'}, 'sad': [{'src': 'expr', 'id': 'e1'}]}})
    assert status == 200
    assert set(rec['bind']) == {'sad'}


def test_concurrent_saves_do_not_share_a_temp_file_and_keep_manual(bindings, monkeypatch):
    import tempfile
    sources = []
    gate = threading.Barrier(2, timeout=5)

    def spy_mkstemp(**kwargs):
        fd, path = tempfile.mkstemp(**kwargs)
        sources.append(path)
        return fd, path

    monkeypatch.setattr(gen_expr_binding, 'tempfile', types.SimpleNamespace(mkstemp=spy_mkstemp))
    results = []

    def save(payload):
        gate.wait()
        results.append(bindings.expr_binding_put('mb-abcdef', payload))

    threads = [threading.Thread(target=save, args=({'auto': False, 'bind': {}},)) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert [status for status, _ in results] == [200, 200]
    assert len(set(sources)) == 2 and not any(os.path.exists(path) for path in sources)
    # An automatic save after a manual one keeps the manual binding.
    status, rec = bindings.expr_binding_put('mb-abcdef', {'auto': True, 'bind': {}})
    assert rec.get('kept') == 'manual'
