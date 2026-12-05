"""Theater stage media service: input checks, job bookkeeping, helper processes, bindings."""

import json
import os
import subprocess
import sys
import threading
import types
from pathlib import Path

import pytest

from services.theater.stage_media import expr_binding as gen_expr_binding
from services.theater.stage_media import scene_media as gen_scene_media
from services.theater.stage_media import service as stage_service
from services.theater.stage_media import sources as gen_sources
from services.theater.stage_media import image_quality as IQ


class _Manager:
    """Config manager stand-in: only the storage root matters here."""

    def __init__(self, root):
        self.app_docs_dir = str(root)


def _service(root):
    svc = stage_service.StageMediaService(lambda: _Manager(root))
    svc.logs = []
    svc.log = svc.logs.append
    return svc


# ---------------------------------------------------------------- scene media jobs

@pytest.fixture
def media(tmp_path, monkeypatch):
    monkeypatch.setattr(gen_scene_media, 'threading', types.SimpleNamespace(
        Thread=_NoThread, RLock=threading.RLock, Lock=threading.Lock))
    svc = _service(tmp_path)
    svc.chat_model_config = lambda: {'model': 'm'}
    svc.source_allows = lambda what: True
    svc._test_root = tmp_path
    return svc


def test_data_lives_under_the_theater_root(media, tmp_path):
    stage = tmp_path / 'theater' / 'stage'
    assert Path(media.data_dir) == stage
    assert Path(media.media_dir) == stage / 'media'
    assert Path(media.index_file) == stage / 'media' / 'index.json'
    assert Path(media.prefs_file) == stage / 'sources.json'
    assert Path(media.bind_dir) == stage / 'expr_bindings'
    assert Path(media.ace_work) == stage / 'scene_bgm'


def test_index_entries_with_unserved_urls_are_dropped_on_load(media):
    os.makedirs(media.media_dir)
    with open(media.index_file, 'w', encoding='utf-8') as f:
        json.dump({'k1': {'key': 'k1', 'bg': {'url': '/static/elsewhere/bg_k1.jpg'},
                          'bgm': {'url': gen_scene_media.GEN_URL + 'bgm_k1.ogg'}},
                   'k2': 'not an entry'}, f)
    index = media._media_state()['index']
    # A URL /stage/files does not serve points at nothing: that kind is generated again; the served one is kept.
    assert index == {'k1': {'key': 'k1', 'bgm': {'url': '/api/theater-numeric/stage/files/bgm_k1.ogg'}}}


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


def test_music_already_in_progress_is_not_made_twice_for_the_same_scene(media, monkeypatch):
    # Music first (pictures still off), then the player allows pictures and the scene is
    # asked for again with both kinds: the second job draws only the background and takes
    # the music from the first, so ACE runs once and never loses its job file to the other run.
    monkeypatch.setattr(media, '_media_card', lambda text, lang=None, **kw: {'title': 't', 'bg': {}, 'bgm': {}})
    monkeypatch.setattr(media, '_media_bg', lambda key, card: {'url': '/bg.jpg'})
    ace_runs = []
    monkeypatch.setattr(media, '_media_bgm', lambda key, card, secs: ace_runs.append(key) or {'url': '/m.ogg'})
    _, first = media.media_start({'text': '教室', 'want': ['bgm']})
    _, second = media.media_start({'text': '教室', 'want': ['bg', 'bgm']})
    jobs = media._media_state()['jobs']
    a, b = jobs[first['media_id']], jobs[second['media_id']]
    assert b['want'] == ['bg']
    runner = threading.Thread(target=media._media_run, args=(b,))
    runner.start()
    media._media_run(a)
    runner.join(10)
    assert not runner.is_alive()
    assert ace_runs == [a['key']]
    assert b['state'] == 'done'
    assert b['result']['bg'] == {'url': '/bg.jpg'} and b['result']['bgm'] == {'url': '/m.ogg'}


def test_job_whose_kinds_are_all_made_elsewhere_makes_no_model_call(media, monkeypatch):
    calls = []
    monkeypatch.setattr(media, '_media_card', lambda text, lang=None, **kw: calls.append(text))
    _, pic = media.media_start({'text': '教室', 'want': ['bg']})
    _, music = media.media_start({'text': '教室', 'want': ['bgm']})
    _, both = media.media_start({'text': '教室', 'want': ['bg', 'bgm']})
    jobs = media._media_state()['jobs']
    for mid, kind in ((pic['media_id'], 'bg'), (music['media_id'], 'bgm')):
        jobs[mid]['result'][kind] = {'url': '/%s' % kind}
        jobs[mid]['state'] = 'done'
    job = jobs[both['media_id']]
    assert job['want'] == []
    media._media_run(job)
    assert calls == []
    assert job['state'] == 'done' and job['result']['bg'] == {'url': '/bg'} and job['result']['bgm'] == {'url': '/bgm'}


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

    def no_image(key, card):
        raise RuntimeError('provider_unavailable')

    monkeypatch.setattr(media, '_media_bg', no_image)
    job = {'id': 'md-9', 'key': 'k9', 'text': 'rainy night', 'want': ['bg'], 'state': 'queued', 'notes': [],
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
    # The scene text reaches the model only as a framed data block.
    from services.theater.prompt_data import prompt_data_block_payload
    assert prompt_data_block_payload(messages[1]['content'], 'scene_description') == {'scene': '教室'}
    assert 'Japanese' in system and not any('\u4e00' <= ch <= '\u9fff' for ch in system)
    # Provider specifics (thinking, response_format) are left to the shared chat client.
    assert set(options) == {'operation', 'max_tokens', 'allowed'}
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
    monkeypatch.setattr(media, '_media_card', lambda text, lang=None, **kw: {'title': 't', 'bg': {}, 'bgm': {}})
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


def _fake_ace(media, monkeypatch, work):
    monkeypatch.setattr(type(media), 'ace_work', property(lambda self: str(work)))
    media.ace_settings = lambda: {'plugin_dir': 'p', 'worker': 'w.py', 'python': 'py', 'root': 'r'}
    monkeypatch.setattr(gen_scene_media.shutil, 'which', lambda name: '/usr/bin/ffmpeg')
    monkeypatch.setattr(media, '_wait_for_memory', lambda: 99)


def test_missing_music_plugin_is_reported_before_the_gpu_run(media, monkeypatch):
    monkeypatch.setattr(gen_scene_media.shutil, 'which', lambda name: '/usr/bin/ffmpeg')
    media.ace_settings = lambda: {}
    monkeypatch.setattr(gen_scene_media, 'run_child', lambda *a, **k: pytest.fail('ACE must not start'))
    with pytest.raises(RuntimeError, match='music_synth_missing'):
        media._media_bgm('k1', {'bgm': {'prompt': 'p', 'bpm': 80}}, 60)


def test_ace_work_files_are_removed_after_a_run(media, tmp_path, monkeypatch):
    work = tmp_path / 'ace'
    work.mkdir()
    _fake_ace(media, monkeypatch, work)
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
    assert out['url'] == '/api/theater-numeric/stage/files/bgm_k1.ogg'
    assert os.path.isfile(os.path.join(media.media_dir, 'bgm_k1.ogg'))
    assert sorted(p.name for p in work.iterdir()) == ['job_other.json']


def test_failed_ace_run_keeps_only_its_log(media, tmp_path, monkeypatch):
    work = tmp_path / 'ace'
    work.mkdir()
    _fake_ace(media, monkeypatch, work)
    monkeypatch.setattr(gen_scene_media, 'run_child', lambda cmd, **k: 3)
    with pytest.raises(RuntimeError, match='ace_failed_rc3'):
        media._media_bgm('k1', {'bgm': {'prompt': 'p', 'bpm': 80}}, 60)
    assert sorted(p.name for p in work.iterdir()) == ['last_failed_log.txt']


def test_helper_processes_get_no_console_and_are_killed_on_app_shutdown(monkeypatch):
    seen = {}
    monkeypatch.setitem(gen_scene_media._SHUTTING_DOWN, 'on', False)

    class _Proc:
        pid = 4242

        def wait(self, timeout=None):
            seen['tracked'] = self in gen_scene_media._CHILDREN
            stage_service.shutdown()   # what the app's shutdown hook runs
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
    # After shutdown no helper may start (a music job that waited for the GPU meanwhile).
    started = []
    monkeypatch.setattr(gen_scene_media.subprocess, 'Popen', lambda *a, **k: started.append(1) or _Proc())
    with pytest.raises(RuntimeError, match='app_shutting_down'):
        gen_scene_media.run_child(['ffmpeg'], timeout=5)
    assert started == []
    # The app started again in the same process: helpers may run again.
    stage_service.startup()
    assert gen_scene_media.run_child(['ffmpeg'], timeout=5) == -9 and started == [1]
    gen_scene_media._CHILDREN.clear()


def test_router_startup_undoes_a_previous_shutdown(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from main_routers import numeric_theater_stage

    monkeypatch.setitem(gen_scene_media._SHUTTING_DOWN, 'on', False)
    monkeypatch.setattr(numeric_theater_stage, '_service', object())
    app = FastAPI()
    app.include_router(numeric_theater_stage.router)
    with TestClient(app):
        pass
    assert gen_scene_media._SHUTTING_DOWN['on'] is True     # shutdown hook ran
    with TestClient(app):
        assert gen_scene_media._SHUTTING_DOWN['on'] is False  # the next startup reset it


def test_moods_and_local_cards_understand_other_languages():
    # Chinese results are unchanged; English / Japanese / Traditional Chinese words now count too.
    assert IQ.mood_key('放学后的教室') == 'dusk' and IQ.mood_key('下雨的回忆') == 'memory'
    assert IQ.mood_key('a rainy street') == 'rain' and IQ.mood_key('train station') == 'default'
    assert IQ.mood_key('思い出の公園') == 'memory' and IQ.mood_key('離別的車站') == 'sad'
    assert gen_scene_media.local_card('紧张的追逐')['bgm']['key'] == 'D minor'
    assert gen_scene_media.local_card('a tense chase')['bgm']['key'] == 'D minor'
    assert gen_scene_media.local_card('別れの駅')['bgm']['key'] == 'A minor'
    assert gen_scene_media.local_card('a sunny park')['bgm']['key'] == 'C major'


def test_illustration_uses_the_theater_name_and_never_a_placeholder(media):
    cg = {'line': 'hello', 'scene': 'classroom', 'cg': {'kind': 'event', 'show': 'she waves', 'because': 'b'}}
    _, named = media.cg_start(dict(cg), default_heroine='Yui')
    _, explicit = media.cg_start(dict(cg, heroine='Yui'))
    assert named['key'] == explicit['key']   # playback without a name shares pre-generation's key
    _, unknown = media.cg_start(dict(cg))
    # An unknown name stays empty in the cache key.
    assert unknown['key'] == gen_scene_media.cg_cache_key('classroom', [], 'hello', 'event', 'she waves', 'b', '')


# ---------------------------------------------------------------- model reply shape

def _svc_with_client(monkeypatch, behave):
    """StageMediaService whose chat client (utils.llm_client.create_chat_llm) is faked."""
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
    svc = stage_service.StageMediaService(lambda: None, max_output_tokens=100)
    svc.chat_model_config = lambda: {'model': 'm', 'base_url': 'https://model.invalid/v1', 'api_key': 'k',
                                     'provider_type': 'openai_compatible'}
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


def test_unconfigured_chat_model_is_reported_without_a_request(monkeypatch):
    import utils.llm_client as llm
    monkeypatch.setattr(llm, 'create_chat_llm', lambda **kw: pytest.fail('no request without a model'))

    class _NoModel:
        def get_model_api_config(self, slot):
            assert slot == 'conversation'
            return {'model': '', 'base_url': ''}

    svc = stage_service.StageMediaService(lambda: _NoModel())
    assert svc.chat_model_config() is None
    with pytest.raises(RuntimeError, match='model_not_configured'):
        svc._call_real_model_raw([{'role': 'user', 'content': 'hi'}])


# ---------------------------------------------------------------- stored settings

def test_sources_file_that_is_not_an_object_uses_defaults(tmp_path):
    svc = _service(tmp_path)
    os.makedirs(svc.data_dir)
    Path(svc.prefs_file).write_text('[1]', encoding='utf-8')
    out = svc._sources_prefs()
    assert out == gen_sources.DEFAULTS == {'image': 'off', 'music': 'off'}


def test_music_needs_consent_and_old_setup_flag_is_dropped(tmp_path, monkeypatch):
    src = _service(tmp_path)
    os.makedirs(src.data_dir)
    Path(src.prefs_file).write_text('{"image": "api", "setup_done": true}', encoding='utf-8')
    monkeypatch.setattr(src, '_image_status', lambda: {'available': False}, raising=False)
    assert src._sources_prefs() == {'image': 'api', 'music': 'off'}
    status, body = src.sources_put({'music': 'plugin'})
    assert status == 200 and body['music'] == 'plugin' and 'setup_done' not in body
    assert src.sources_put({'music': 'loud'})[0] == 400


@pytest.fixture
def bindings(tmp_path):
    return _service(tmp_path)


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


# ---------------------------------------------------------------- music_synth discovery

def _music_plugin(tmp_path, config):
    plugin = tmp_path / '.neko-plugin-installations' / 'plugins' / 'music_synth'
    (plugin / 'workers').mkdir(parents=True)
    (plugin / 'workers' / 'ace_worker.py').write_text('', encoding='utf-8')
    (plugin / 'data').mkdir()
    (plugin / 'data' / 'config.json').write_text(config, encoding='utf-8')
    return plugin


def test_music_python_default_is_platform_aware(tmp_path, monkeypatch):
    monkeypatch.setattr(gen_sources.shutil, 'which', lambda name: '/usr/bin/' + name)
    compute = tmp_path / 'compute'
    (compute / 'acestep').mkdir(parents=True)
    rel = ('Scripts', 'python.exe') if os.name == 'nt' else ('bin', 'python')
    py = compute / 'envs' / 'ddsp' / rel[0] / rel[1]
    py.parent.mkdir(parents=True)
    py.write_text('', encoding='utf-8')
    plugin = _music_plugin(tmp_path, '{"compute_root": "%s"}' % compute.as_posix())
    ace = _service(tmp_path).ace_settings()
    assert ace['python'] == str(py) and ace['plugin_dir'] == str(plugin)
    assert ace['worker'] == str(plugin / 'workers' / 'ace_worker.py')
    assert _service(tmp_path)._music_status()['available'] is True


def test_music_config_that_is_not_an_object_is_skipped(tmp_path):
    compute = tmp_path / 'compute'
    (compute / 'acestep').mkdir(parents=True)
    py = tmp_path / 'python.exe'
    py.write_text('', encoding='utf-8')
    _music_plugin(tmp_path, '{"compute_root": "%s", "synth_python": "%s"}' % (compute.as_posix(), py.as_posix()))
    preferred = tmp_path / 'plugins' / 'music_synth' / 'data'
    preferred.mkdir(parents=True)
    (preferred / 'config.json').write_text('[1]', encoding='utf-8')
    assert stage_service.find_music_synth(str(tmp_path))['python'] == str(py)


def test_missing_music_plugin_marks_music_unavailable(tmp_path):
    svc = _service(tmp_path)
    assert svc.ace_settings() == {}
    assert svc._music_status()['available'] is False
    assert stage_service.find_music_synth('') == {}


# ---------------------------------------------------------------- peer waits and index saving (T5)

def _job(mid, key, want, peers=None):
    return {'id': mid, 'key': key, 'text': 't', 'want': want, 'peers': peers or {},
            'state': 'queued', 'notes': [], 'result': {'key': key, 'text': 't'}}


def test_background_is_indexed_before_waiting_for_the_peer_music(media, monkeypatch):
    """B draws the background, A is still making the music: B's background must already be
    in index.json at the moment B starts waiting (wehos: a paid background must survive the
    program closing during the wait, which can be 600 s for music + 900 s for the run)."""
    monkeypatch.setattr(media, '_media_card', lambda text, lang=None, **kw: {'title': 't', 'bg': {}, 'bgm': {}})
    bg_url = gen_scene_media.GEN_URL + 'bg_early.jpg'   # a served URL: survives a reload
    monkeypatch.setattr(media, '_media_bg', lambda key, card: {'url': bg_url})
    _, music = media.media_start({'text': '教室', 'want': ['bgm']})
    _, both = media.media_start({'text': '教室', 'want': ['bg', 'bgm']})
    jobs = media._media_state()['jobs']
    a, b = jobs[music['media_id']], jobs[both['media_id']]
    assert b['want'] == ['bg']
    seen = {}

    def checking_wait(job, poll=1.0, **kw):
        # Look at the on-disk index at the moment the wait begins.
        with open(media.index_file, 'r', encoding='utf-8') as f:
            seen['index'] = json.load(f)
        # The program closes here: a fresh service on the same data directory reuses it.
        fresh = _service(media._test_root)
        fresh.source_allows = lambda what: True
        seen['restart'] = fresh.media_start({'text': '教室', 'want': ['bg']})
        seen['restart_jobs'] = dict(fresh._media_state()['jobs'])
        job['state'] = 'bg'   # stay waiting; the peer never finishes here

    monkeypatch.setattr(media, '_media_take_from_peers', checking_wait)
    media._media_run(b)
    entry = seen.get('index', {}).get(b['key'], {})
    # The background was already committed to index.json when the wait started, so a
    # program close during that wait (600 s music queue + 900 s run) does not lose it.
    assert entry.get('bg') == {'url': bg_url}, seen
    status, body = seen['restart']
    assert status == 200 and body['cached'] is True and body['result']['bg']['url'] == bg_url
    assert seen['restart_jobs'] == {}, 'no new (paid) job after the restart'


def test_background_peer_result_is_visible_before_music_starts(media, monkeypatch):
    """When the background peer finishes first, the combo job must have result.bg set
    before _media_bgm runs."""
    order = []
    monkeypatch.setattr(media, '_media_card', lambda text, lang=None, **kw: {'title': 't', 'bg': {}, 'bgm': {}})

    def bgm(key, card, secs):
        order.append(('bgm', dict(job['result']).get('bg')))
        return {'url': '/m.ogg'}

    monkeypatch.setattr(media, '_media_bgm', bgm)
    st = media._media_state()
    peer = _job('md-peer', 'k1', ['bg'], None)
    peer['state'] = 'done'
    peer['result']['bg'] = {'url': '/bg-peer.jpg'}
    st['jobs']['md-peer'] = peer
    job = _job('md-combo', 'k1', ['bgm'], {'bg': peer})
    st['jobs']['md-combo'] = job
    media._media_run(job)
    assert order and order[0][0] == 'bgm'
    # The peer's background was copied in before the music call ran.
    assert order[0][1] == {'url': '/bg-peer.jpg'}


def test_failed_background_is_not_saved_again_before_the_wait(media, monkeypatch):
    """A background that failed carries an error and is not committed; with no peer to wait
    for there is no reason to save the index a second time before the music starts."""
    monkeypatch.setattr(media, '_media_card', lambda text, lang=None, **kw: {'title': 't', 'bg': {}, 'bgm': {}})
    monkeypatch.setattr(media, '_media_bgm', lambda key, card, secs: {'url': '/m.ogg'})

    def failing_bg(key, card):
        raise RuntimeError('quota exceeded')

    monkeypatch.setattr(media, '_media_bg', failing_bg)
    calls = []
    merge = media._media_merge_index
    monkeypatch.setattr(media, '_media_merge_index', lambda job: calls.append(job['id']) or merge(job))
    st = media._media_state()
    job = _job('md-bgfail', 'k1', ['bg', 'bgm'], None)
    st['jobs'][job['id']] = job
    media._media_run(job)
    # Only the final save at the end of the job; nothing was saved purely because a
    # failed background was mistaken for a finished one.
    assert calls == ['md-bgfail'], calls
    assert job['state'] == 'done'
    assert job['result']['bg']['error']
    assert media._media_state()['index']['k1'].get('bg') is None
    assert media._media_state()['index']['k1'].get('bgm') == {'url': '/m.ogg'}


def test_peer_wait_is_bounded_by_a_limit(media, monkeypatch, tmp_path):
    """A peer that never ends must not hang the job forever: the wait gives up at the limit."""
    monkeypatch.setattr(gen_scene_media, 'PEER_WAIT_LIMIT', 0.05)
    monkeypatch.setattr(gen_scene_media, '_peer_wait_poll', 0.01)
    st = media._media_state()
    peer = _job('md-stuck', 'k1', ['bg'], None)
    peer['state'] = 'bg'   # never advances
    st['jobs']['md-stuck'] = peer
    job = _job('md-wait', 'k1', ['bgm'], {'bg': peer})
    st['jobs']['md-wait'] = job
    media._media_take_from_peers(job)
    # Gave up without hanging; an English note explains which kind was skipped (round 17, C).
    assert any('timed out' in n for n in job['notes']), job['notes']
    assert 'bg' not in job['result']   # the stuck peer contributed nothing


def test_dependency_only_job_is_done_only_after_the_index_is_saved(media, monkeypatch):
    """A want=[] job with peers must commit the copied result to the index before 'done'."""
    monkeypatch.setattr(media, '_media_card', lambda text, lang=None, **kw: {'title': 't', 'bg': {}, 'bgm': {}})
    st = media._media_state()
    pic = _job('md-pic', 'k1', ['bg'], None)
    pic['state'], pic['result']['bg'] = 'done', {'url': '/bg'}
    mus = _job('md-mus', 'k1', ['bgm'], None)
    mus['state'], mus['result']['bgm'] = 'done', {'url': '/bgm'}
    st['jobs'].update({'md-pic': pic, 'md-mus': mus})
    job = _job('md-dep', 'k1', [], {'bg': pic, 'bgm': mus})
    st['jobs']['md-dep'] = job
    media._media_run(job)
    assert job['state'] == 'done'
    assert media._media_state()['index']['k1'].get('bg') == {'url': '/bg'}
    assert media._media_state()['index']['k1'].get('bgm') == {'url': '/bgm'}


def test_dependency_only_job_fails_when_the_index_save_fails(media, monkeypatch):
    """If the save fails, the dependency-only job stays failed: it must not report done."""
    monkeypatch.setattr(media, '_media_card', lambda text, lang=None, **kw: {'title': 't', 'bg': {}, 'bgm': {}})
    st = media._media_state()
    pic = _job('md-pic', 'k1', ['bg'], None)
    pic['state'], pic['result']['bg'] = 'done', {'url': '/bg'}
    st['jobs']['md-pic'] = pic
    job = _job('md-dep', 'k2', [], {'bg': pic})
    st['jobs']['md-dep'] = job

    def failing_save():
        raise OSError('disk full')

    monkeypatch.setattr(media, '_media_save_index', failing_save)
    media._media_run(job)
    assert job['state'] == 'failed'
    assert 'k2' not in media._media_state()['index']
