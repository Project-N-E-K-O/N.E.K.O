"""Generation-service input checks and job bookkeeping (review round 12)."""

import io
import json
import os
import sys
import threading
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'services' / 'gal_theater'))

import gal_paths  # noqa: E402
import gen_expr_binding  # noqa: E402
import gen_image_quality as IQ  # noqa: E402
import gen_scene_media  # noqa: E402
import gen_service  # noqa: E402
import gen_sources  # noqa: E402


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
    assert card == gen_scene_media.local_card('放学后的教室')


class _NoSleepTime:
    def __getattr__(self, name):
        import time as _time
        return getattr(_time, name)

    @staticmethod
    def sleep(seconds):
        pass


def test_job_is_done_only_after_the_index_is_saved(media, monkeypatch):
    monkeypatch.setattr(media, '_media_card', lambda text: {'title': 't', 'bg': {}, 'bgm': {}})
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
    import ctypes
    # No Windows memory API and no psutil: the amount is unknown, not "plenty".
    no_windll = types.SimpleNamespace(**{name: getattr(ctypes, name) for name in (
        'Structure', 'c_ulong', 'c_ulonglong', 'sizeof', 'byref')})
    monkeypatch.setattr(gen_scene_media, 'ctypes', no_windll)
    monkeypatch.setitem(sys.modules, 'psutil', None)
    assert media._commit_free_gb() is None
    with pytest.raises(RuntimeError, match='memory_unknown'):
        media._wait_for_memory()


def _card(root, cid, name, files=('turnaround.png',)):
    d = root / cid
    d.mkdir(parents=True)
    (d / 'card.json').write_text(json.dumps({'name': name}), encoding='utf-8')
    for fn in files:
        (d / fn).write_bytes(b'png')
    return d


def test_heroine_sheet_comes_before_other_named_characters(media, tmp_path, monkeypatch):
    cast = tmp_path / 'cast'
    _card(cast, 'a_other', 'Rin')
    _card(cast, 'b_heroine', 'Yui')
    monkeypatch.setattr(IQ, 'CAST_DIR', str(cast))
    monkeypatch.setattr(IQ, 'build_cg_prompt', lambda body, kind, scene, has_ref: ('p', 'mk'))
    monkeypatch.setattr(media, '_image_config', lambda: (_ for _ in ()).throw(RuntimeError('stop')))
    job = {'id': 'md-2', 'key': 'cg_1', 'heroine': 'Yui', 'notes': [], 'state': 'card',
           'result': {'show': '她把信递给 Rin', 'line': '给你'}}
    with pytest.raises(RuntimeError, match='stop'):
        media._cg_image(job, 'she hands Rin a letter', 'event', {})
    assert job['result']['ref_name'] == 'Yui'


def test_cast_helpers_refuse_paths_outside_the_cast_dir(tmp_path, monkeypatch):
    cast = tmp_path / 'cast'
    _card(cast, 'ok', 'Yui')
    _card(tmp_path, 'outside', 'X')
    monkeypatch.setattr(IQ, 'CAST_DIR', str(cast))
    assert IQ.cast_ref('ok') and IQ.read_card('ok') == {'name': 'Yui'}
    for bad in ('../outside', '..', os.path.join('..', 'outside'), str(tmp_path / 'outside')):
        assert IQ.cast_ref(bad) is None and IQ.read_card(bad) is None


# ---------------------------------------------------------------- model reply shape

def test_structurally_invalid_model_reply_is_a_bad_response(monkeypatch):
    svc = gen_service.GenService.__new__(gen_service.GenService)
    svc._model_config = {'model': 'm', 'base_url': 'http://model.invalid/v1', 'api_key': ''}
    svc.max_output_tokens = 100
    svc.log = lambda text: None

    class _Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    import urllib.error
    import urllib.request

    def answer(body):
        # Only this module's view of urllib changes; other threads keep the real one.
        fake_request = types.SimpleNamespace(Request=urllib.request.Request,
                                             urlopen=lambda req, timeout=None: _Resp(json.dumps(body).encode()))
        monkeypatch.setattr(gen_service, 'urllib', types.SimpleNamespace(request=fake_request, error=urllib.error))

    for body in ({'choices': [None]}, {'choices': [{'message': 'x'}]}, {'choices': 'x'}, [1]):
        answer(body)
        with pytest.raises(RuntimeError, match='model_bad_response'):
            svc._call_real_model_raw([{'role': 'user', 'content': 'hi'}])
    answer({'choices': [{'message': {'content': 'ok'}, 'finish_reason': 'stop'}], 'usage': {'total_tokens': 3}})
    reply = svc._call_real_model_raw([{'role': 'user', 'content': 'hi'}])
    assert reply.content == 'ok' and reply.finish_reason == 'stop'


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
    assert out == dict(gen_sources.DEFAULTS, setup_done=False)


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
