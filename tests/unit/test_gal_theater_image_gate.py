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


def test_image_keys_of_another_root_are_not_used(tmp_path, monkeypatch):
    # The first readable core_config.json decides; a fallback root's keys are never mixed in.
    import json as _json
    first, second = tmp_path / 'a', tmp_path / 'b'
    for d, cfg in ((first, {'enableCustomApi': False}), (second, dict(FULL, enableCustomApi=True))):
        (d / 'config').mkdir(parents=True)
        (d / 'config' / 'core_config.json').write_text(_json.dumps(cfg), encoding='utf-8')

    class _Real(gen_scene_media.SceneMediaMixin):
        upstream = 'http://127.0.0.1:1'
        root = str(second)

    monkeypatch.setattr(gen_scene_media.urllib.request, 'urlopen',
                        lambda *a, **k: (_ for _ in ()).throw(OSError('offline')))
    svc = _Real()
    monkeypatch.setattr(gen_scene_media.os.path, 'expanduser', lambda p: str(tmp_path / 'nohome'))
    svc.root = str(first)
    with pytest.raises(RuntimeError, match='image_custom_api_disabled'):
        svc._image_config()
