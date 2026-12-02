# -*- coding: utf-8 -*-
"""GAL theater: asset sources (M52)

Shipped to many users: images and music cannot use our APIs, so the user decides where they come from --
  Images (backgrounds / CGs / expression variants):
    api     use the image API filled in under the main app's "API settings" (selectable only when detected)
    upload  upload your own: a background per node and an image per CG in the editor
  Music:
    plugin  compose per scene with the singing plugin (selectable only when installed)
    upload  upload your own: one track per node in the editor
    none    no generated music (shows use the built-in tracks)
  Voice: display only -- uses the main app's local TTS (not changed here).

  GET  /theater-gen/sources            -> current selection + availability of each source
  POST /theater-gen/sources {image?, music?}
  POST /theater-gen/upload {kind: bg|cg|bgm, name, data(base64)} -> {url}

The choice is stored in sources.json in the user data directory; every server-side render / compose entry point checks it (source_allows),
so in "upload your own" mode no API gets called behind your back during a show either.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import threading
import time

import gal_paths
import gen_scene_media as GSM

PREFS_FILE = os.path.join(gal_paths.DATA, 'sources.json')
CHOICES = {'image': ('api', 'upload'), 'music': ('plugin', 'upload', 'none')}
DEFAULTS = {'image': 'api', 'music': 'plugin'}
MAX_BYTES = {'image': 12 * 1024 * 1024, 'audio': 25 * 1024 * 1024}
_lock = threading.Lock()


def sniff(data):
    """-> (category, extension); returns (None, None) if unrecognized. Only common formats, detected by file header, never trusting the filename."""
    h = data[:16]
    if h[:8] == b'\x89PNG\r\n\x1a\n':
        return 'image', 'png'
    if h[:3] == b'\xff\xd8\xff':
        return 'image', 'jpg'
    if h[:4] == b'RIFF' and h[8:12] == b'WEBP':
        return 'image', 'webp'
    if h[:4] == b'RIFF' and h[8:12] == b'WAVE':
        return 'audio', 'wav'
    if h[:3] == b'ID3' or (len(h) > 1 and h[0] == 0xFF and (h[1] & 0xE0) == 0xE0):
        return 'audio', 'mp3'
    if h[:4] == b'OggS':
        return 'audio', 'ogg'
    if h[:4] == b'fLaC':
        return 'audio', 'flac'
    if h[4:8] == b'ftyp':
        return 'audio', 'm4a'
    return None, None


class SourcesMixin(object):
    """Mixin for GenService: depends on SceneMediaMixin's _image_config / _compact_image."""

    def _sources_prefs(self):
        try:
            with open(PREFS_FILE, 'r', encoding='utf-8') as f:
                d = json.load(f) or {}
        except Exception:
            d = {}
        out = dict(DEFAULTS)
        for k, opts in CHOICES.items():
            if d.get(k) in opts:
                out[k] = d[k]
        out['setup_done'] = d.get('setup_done') is True   # M53：第一次打开先过一遍设置，之后直接进「我的剧本」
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

    def _voice_status(self):
        ep = self._tts_endpoint() if hasattr(self, '_tts_endpoint') else None
        return {'available': bool(ep), 'why': None if ep else '主程序没配置本机语音（TTS），台词会按文字长度对口型、不出声'}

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
                     'status': {'image': self._image_status(), 'music': self._music_status(), 'voice': self._voice_status()},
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

    def upload(self, payload):
        """The user's own background / CG / music. Stored in the generated-assets directory (served alongside generated images); returns the URL."""
        payload = payload or {}
        kind = payload.get('kind')
        if kind not in ('bg', 'cg', 'bgm'):
            return 400, {'ok': False, 'reason': 'bad_kind'}
        try:
            data = base64.b64decode(str(payload.get('data') or '').split(',')[-1], validate=False)
        except Exception:  # noqa: BLE001
            return 400, {'ok': False, 'reason': 'bad_data'}
        cat, ext = sniff(data)
        want = 'audio' if kind == 'bgm' else 'image'
        if cat != want:
            return 400, {'ok': False, 'reason': 'need_' + want}
        if len(data) > MAX_BYTES[want]:
            return 413, {'ok': False, 'reason': 'too_large', 'max_mb': MAX_BYTES[want] // (1024 * 1024)}
        if want == 'image':
            data, ext = self._compact_image(data)   # 背景 / 插图统一转 JPEG，开场不等图
        name = 'up_%s_%s.%s' % (kind, hashlib.sha1(data).hexdigest()[:16], ext)
        os.makedirs(GSM.GEN_DIR, exist_ok=True)
        path = os.path.join(GSM.GEN_DIR, name)
        if not os.path.exists(path):
            with open(path + '.tmp', 'wb') as f:
                f.write(data)
            os.replace(path + '.tmp', path)
        return 200, {'ok': True, 'url': GSM.GEN_URL + name, 'bytes': len(data),
                     'name': str(payload.get('name') or '')[:80], 'at': time.strftime('%Y-%m-%d %H:%M:%S')}
