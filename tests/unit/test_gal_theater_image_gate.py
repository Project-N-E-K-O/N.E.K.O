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
