# -*- coding: utf-8 -*-
"""Where curtain media may come from; the user decides.

  Images (backgrounds / illustrations):
    off     default: nothing is sent to an image service until the user agrees once
    api     the image API set under the main app's API settings (only when it is configured)
    upload  no generation (kept as a valid stored value)
  Music:
    off     default: nothing is composed until the user agrees once (local GPU, about
            16 GB of commit memory, and up to three scene-card requests to the chat model)
    plugin  compose per scene with the music_synth plugin (only when it is installed)
    upload  no generation (kept as a valid stored value)
    none    no generated music

  GET  /api/theater-numeric/stage/sources                 current choice + availability of each source
  POST /api/theater-numeric/stage/sources {image?, music?}

The choice is stored in sources.json in the stage data directory. Every render /
compose entry point checks it through source_allows(), so nothing is generated
behind the user's back. Image availability is resolved exactly like the main app's
image generation (ConfigManager.get_model_api_config('image')), so "available" here
and the gate in utils.image_generation agree.
"""
from __future__ import annotations

import logging
import os
import shutil
import threading

from utils.file_utils import atomic_write_json, read_json_tolerating_replace

from . import scene_media as GSM

logger = logging.getLogger(__name__)

CHOICES = {'image': ('off', 'api', 'upload'), 'music': ('off', 'plugin', 'upload', 'none')}
# Both default to off: scene text and lines go to an external, paid image service, and
# music uses the local GPU plus chat-model requests, only after the user agreed once
# (the curtain asks before its first request; see static/theater/curtain/curtain.js).
DEFAULTS = {'image': 'off', 'music': 'off'}
MAX_BYTES = {'image': 12 * 1024 * 1024, 'audio': 25 * 1024 * 1024}
_lock = threading.Lock()


class SourcesMixin(object):
    """Mixin for StageMediaService; uses config_manager(), prefs_file and ace_settings()."""

    def _sources_prefs(self):
        """Read and normalize sources.json; a missing or malformed file yields the defaults.

        Any other OS read error propagates: ``sources_put`` must abort instead of merging
        into the defaults and overwriting the fields the request did not mention.
        """
        try:
            # Rides out a replace in progress on Windows instead of reading it as "no file".
            d = read_json_tolerating_replace(self.prefs_file)
        except (FileNotFoundError, ValueError, RecursionError):
            d = {}
        if not isinstance(d, dict):   # e.g. [1]: treat as an invalid file and use the defaults
            d = {}
        out = dict(DEFAULTS)
        for k, opts in CHOICES.items():
            if d.get(k) in opts:
                out[k] = d[k]
        return out

    def _sources_prefs_or_defaults(self):
        """For read-only answers: a file that cannot be read now counts as the defaults."""
        try:
            return self._sources_prefs()
        except OSError as exc:
            # The page shows "off" and generation is blocked; say why in the log.
            logger.warning('theater stage: sources.json unreadable, answering with the defaults: %s', exc)
            return dict(DEFAULTS)

    def _image_status(self):
        """Availability of the image API, from the same resolution generate_image uses."""
        try:
            cfg = GSM.resolve_image_settings(self.config_manager())
        except GSM.ImageUnavailable as e:
            return {'available': False, 'reason': e.code, 'why': GSM.image_why(e.code)}
        from urllib.parse import urlparse
        return {'available': True, 'provider': cfg.get('provider'), 'model': cfg.get('model'),
                'host': urlparse(cfg.get('base_url') or '').hostname or ''}

    def _music_status(self):
        ace = self.ace_settings()
        # ffmpeg encodes every track: without it a job would pay for a scene card and then
        # stop with ffmpeg_missing, so music is not offered at all.
        ok = (bool(ace) and os.path.isfile(ace['worker']) and os.path.isfile(ace['python'])
              and bool(shutil.which('ffmpeg')))
        # A stable plugin id, not a display name: the curtain localizes the name itself.
        out = {'available': ok, 'plugin': 'music_synth'}
        if not ok:
            out['why'] = 'music_synth plugin, its composer environment or ffmpeg was not found'
        return out

    def source_allows(self, what):
        """image / music: the user chose the API / plugin and it is actually usable."""
        p = self._sources_prefs_or_defaults()
        if what == 'image':
            return p['image'] == 'api' and self._image_status()['available']
        if what == 'music':
            return p['music'] == 'plugin' and self._music_status()['available']
        return False

    def _sources_response(self, prefs):
        """The sources answer for one snapshot of the choices; each availability is read once."""
        image_status, music_status = self._image_status(), self._music_status()
        return 200, {'ok': True, 'image': prefs['image'], 'music': prefs['music'],
                     'status': {'image': image_status, 'music': music_status},
                     'effective': {'image': prefs['image'] == 'api' and image_status['available'],
                                   'music': prefs['music'] == 'plugin' and music_status['available']}}

    def sources_get(self):
        # Each choice and each availability is read exactly once and the response is
        # built from that one snapshot: asking source_allows() again could see a later
        # write and answer e.g. image=api with effective.image=false in the same body.
        return self._sources_response(self._sources_prefs_or_defaults())

    def sources_put(self, payload):
        payload = payload if isinstance(payload, dict) else {}
        # The lock covers read → merge → replace: two tabs saving different fields
        # (one turning images off, one turning music on) must not let the later write
        # put back what the earlier one removed. Only the fields in this request change.
        prefs_file = self.prefs_file
        with _lock:
            p = self._sources_prefs()
            for k, opts in CHOICES.items():
                v = payload.get(k)
                if v is not None:
                    if v not in opts:
                        return 400, {'ok': False, 'reason': 'bad_%s' % k}
                    p[k] = v
            # A temp file of its own per write, replaced with the Windows busy backoff: the
            # file may be open in a reader (or antivirus) at that moment.
            atomic_write_json(prefs_file, p, ensure_ascii=False, indent=None)
        # Outside the lock: building the answer resolves the image settings and looks for the
        # music plugin, which other saves need not wait for. It answers from the snapshot just
        # saved: reading the file back here would open it while a waiting save is about to
        # replace it.
        return self._sources_response(p)
