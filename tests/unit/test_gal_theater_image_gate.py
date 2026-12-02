"""The GAL curtain honours the main app's "custom API" switch for image generation."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'services' / 'gal_theater'))

import gen_scene_media  # noqa: E402


class _Svc(gen_scene_media.SceneMediaMixin):
    def __init__(self, raw):
        self._raw = raw

    def _read_core_config(self):
        return self._raw


FULL = {'imageModelProvider': 'custom', 'imageModelUrl': 'https://img.example/v1',
        'imageModelId': 'img-1', 'imageModelApiKey': 'k'}


@pytest.mark.parametrize('flag', [False, 'false', 0, None])
def test_stored_image_keys_are_ignored_while_custom_api_is_off(flag):
    raw = dict(FULL)
    if flag is not None:
        raw['enableCustomApi'] = flag
    with pytest.raises(RuntimeError, match='image_custom_api_disabled'):
        _Svc(raw)._image_config()


def test_image_config_is_used_when_custom_api_is_on():
    cfg = _Svc(dict(FULL, enableCustomApi=True))._image_config()
    assert cfg == {'base': 'https://img.example/v1', 'model': 'img-1', 'key': 'k'}


def _two_roots(tmp_path, first_cfg):
    import json as _json
    first, second = tmp_path / 'a', tmp_path / 'b'
    for d, cfg in ((first, first_cfg), (second, dict(FULL, enableCustomApi=True))):
        (d / 'config').mkdir(parents=True)
        if cfg is not None:
            (d / 'config' / 'core_config.json').write_text(
                cfg if isinstance(cfg, str) else _json.dumps(cfg), encoding='utf-8')
    return first, second


def _svc_on(monkeypatch, tmp_path, first, second):
    # The main app reports `first` as the effective root; `second` is the service's own root.
    # Both are on the lookup path, so a reader that skips `first` would pick up `second`'s keys.
    import io
    import json as _json

    class _Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class _Real(gen_scene_media.SceneMediaMixin):
        upstream = 'http://127.0.0.1:1'
        root = str(second)

    monkeypatch.setattr(gen_scene_media.urllib.request, 'urlopen',
                        lambda *a, **k: _Resp(_json.dumps({'effective_root': str(first)}).encode()))
    monkeypatch.setattr(gen_scene_media.os.path, 'expanduser', lambda p: str(tmp_path / 'nohome'))
    return _Real()


def test_image_keys_of_another_root_are_not_used(tmp_path, monkeypatch):
    # The first existing core_config.json decides; a fallback root's keys are never mixed in.
    first, second = _two_roots(tmp_path, {'enableCustomApi': False})
    with pytest.raises(RuntimeError, match='image_custom_api_disabled'):
        _svc_on(monkeypatch, tmp_path, first, second)._image_config()


@pytest.mark.parametrize('content', ['{"enableCustomApi": tr', '[1, 2]'])
def test_unreadable_current_config_does_not_fall_back(tmp_path, monkeypatch, content):
    first, second = _two_roots(tmp_path, content)
    with pytest.raises(RuntimeError, match='image_not_configured'):
        _svc_on(monkeypatch, tmp_path, first, second)._image_config()


def test_missing_current_config_uses_next_root(tmp_path, monkeypatch):
    first, second = _two_roots(tmp_path, None)
    cfg = _svc_on(monkeypatch, tmp_path, first, second)._image_config()
    assert cfg['key'] == 'k'
