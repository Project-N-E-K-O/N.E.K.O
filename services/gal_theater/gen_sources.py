# -*- coding: utf-8 -*-
"""Where curtain media may come from; the user decides.

  Images (backgrounds / illustrations):
    off     default: nothing is sent to an image service until the user agrees once
    api     the image API set under the main app's API settings (only when it is configured)
    upload  no generation (kept as a valid stored value)
  Music:
    plugin  compose per scene with the music_synth plugin (only when it is installed)
    upload  no generation (kept as a valid stored value)
    none    no generated music

  GET  /theater-gen/sources                 current choice + availability of each source
  POST /theater-gen/sources {image?, music?}

The choice is stored in sources.json in the service data directory. Every render /
compose entry point checks it through source_allows(), so nothing is generated
behind the user's back.
"""
from __future__ import annotations

import json
import os
import threading

import gal_paths
import gen_scene_media as GSM

PREFS_FILE = os.path.join(gal_paths.DATA, 'sources.json')
CHOICES = {'image': ('off', 'api', 'upload'), 'music': ('plugin', 'upload', 'none')}
# Images default to off: scene text and lines go to an external, paid service only after
# the user agreed once (the curtain asks before its first request; see gal-curtain.js).
DEFAULTS = {'image': 'off', 'music': 'plugin'}
MAX_BYTES = {'image': 12 * 1024 * 1024, 'audio': 25 * 1024 * 1024}
_lock = threading.Lock()


class SourcesMixin(object):
    """Mixin for GenService; uses SceneMediaMixin._image_config."""

    def _sources_prefs(self):
        try:
            with open(PREFS_FILE, 'r', encoding='utf-8') as f:
                d = json.load(f)
        except Exception:
            d = {}
        if not isinstance(d, dict):   # e.g. [1]: treat as an invalid file and use the defaults
            d = {}
        out = dict(DEFAULTS)
        for k, opts in CHOICES.items():
            if d.get(k) in opts:
                out[k] = d[k]
        out['setup_done'] = d.get('setup_done') is True
        return out

    def _image_status(self):
        try:
            cfg = self._image_config()
            from urllib.parse import urlparse
            return {'available': True, 'model': cfg.get('model'), 'host': urlparse(cfg.get('base') or '').hostname or ''}
        except Exception as e:  # noqa: BLE001
            r = str(e)
            why = {'image_custom_api_disabled': '主程序「API 设置」里关掉了自定义 API',
                   'image_not_configured': '主程序「API 设置」里还没填图像接口',
                   'image_config_incomplete': '主程序的图像接口没填完整（地址 / 模型 / 密钥）'}.get(r)
            if not why and r.startswith('image_provider_unsupported'):
                why = '主程序选的图像服务这里还不支持（请在 API 设置里选「OpenAI」或「自定义（OpenAI 兼容）」）'
            return {'available': False, 'reason': r, 'why': why or r}

    @staticmethod
    def _music_status():
        ok = os.path.isfile(GSM.ACE_WORKER) and os.path.isfile(GSM.ACE_PY)
        out = {'available': ok, 'plugin': '为她而唱'}
        if not ok:
            out['why'] = '没检测到「为她而唱」插件（或它的作曲环境）'
        return out

    def source_allows(self, what):
        """image / music: the user chose the API / plugin and it is actually usable."""
        p = self._sources_prefs()
        if what == 'image':
            return p['image'] == 'api' and self._image_status()['available']
        if what == 'music':
            return p['music'] == 'plugin' and self._music_status()['available']
        return False

    def sources_get(self):
        p = self._sources_prefs()
        return 200, {'ok': True, 'image': p['image'], 'music': p['music'], 'setup_done': p['setup_done'],
                     'status': {'image': self._image_status(), 'music': self._music_status()},
                     'effective': {'image': self.source_allows('image'), 'music': self.source_allows('music')}}

    def sources_put(self, payload):
        payload = payload or {}
        p = self._sources_prefs()
        for k, opts in CHOICES.items():
            v = payload.get(k)
            if v is not None:
                if v not in opts:
                    return 400, {'ok': False, 'reason': 'bad_%s' % k}
                p[k] = v
        if payload.get('setup_done') is True:
            p['setup_done'] = True
        with _lock:
            os.makedirs(os.path.dirname(PREFS_FILE), exist_ok=True)
            tmp = PREFS_FILE + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(p, f, ensure_ascii=False)
            os.replace(tmp, PREFS_FILE)
        return self.sources_get()
