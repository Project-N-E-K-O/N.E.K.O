# -*- coding: utf-8 -*-
"""Per-model expression bindings for the stage (static/gal/stage/vn-expr-adapt.js).

The first time a Live2D model goes on stage the page builds an "emotion -> expression"
binding, verifies it by rendering, and stores it here; later shows reuse it.

One file per model at DATA/expr_bindings/<key>.json, key = hash of the model3.json URL:
    {model, name, auto, updated,
     verify: {emotion: measured visual change},
     bind:   {happy|sad|angry|surprised: [{src, id/file, name, k}]}}
src: expr (the model's own expression file) / param (effect parameter found by name) /
synth (built from standard parameters). auto=false marks a manual binding, which the
automatic flow never overwrites.

  GET  /theater-gen/expr-binding/<key>
  POST /theater-gen/expr-binding/<key>   {model, name, bind, verify?, auto?, force?}
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time

if __package__:
    from . import gal_paths
else:   # run from source as a script: siblings are top-level modules
    import gal_paths

BIND_DIR = os.path.join(gal_paths.DATA, 'expr_bindings')
KEY_RE = re.compile(r'^mb-[a-z0-9]{6,16}$')
CATS = ('happy', 'sad', 'angry', 'surprised')
# Read, manual-binding check and replace run as one step, so an automatic save that
# read an empty record cannot overwrite a manual binding committed in between.
_write_lock = threading.Lock()


def _path(key):
    return os.path.join(BIND_DIR, key + '.json')


def _clean_bind(b):
    out = {}
    if not isinstance(b, dict):
        return out
    for cat in CATS:
        items = []
        raw = b.get(cat)
        if not isinstance(raw, list):   # a non-list category is skipped like a missing one
            continue
        for it in raw[:6]:
            if not isinstance(it, dict):
                continue
            src = str(it.get('src') or '')
            if src not in ('expr', 'param', 'synth'):
                continue
            x = {'src': src, 'name': str(it.get('name') or '')[:60]}
            for k in ('id', 'file', 'via'):
                if it.get(k):
                    x[k] = str(it[k])[:200]
            try:
                x['k'] = max(0.0, min(1.5, float(it.get('k', 1))))
            except Exception:
                x['k'] = 1.0
            items.append(x)
        if items:
            out[cat] = items
    return out


class ExprBindingMixin(object):

    def expr_binding_get(self, key):
        if not KEY_RE.match(key or ''):
            return 400, {'ok': False, 'reason': 'bad_key'}
        try:
            with open(_path(key), 'r', encoding='utf-8') as f:
                d = json.load(f)
            return 200, dict(d, ok=True, key=key)
        except FileNotFoundError:
            return 404, {'ok': False, 'reason': 'not_bound', 'key': key}
        except Exception as e:  # noqa: BLE001
            return 500, {'ok': False, 'reason': str(e)[:80]}

    def expr_binding_put(self, key, payload):
        if not KEY_RE.match(key or ''):
            return 400, {'ok': False, 'reason': 'bad_key'}
        p = payload if isinstance(payload, dict) else {}
        with _write_lock:
            return self._expr_binding_write(key, p)

    @staticmethod
    def _expr_binding_write(key, p):
        old = {}
        try:
            with open(_path(key), 'r', encoding='utf-8') as f:
                old = json.load(f)
        except Exception:
            pass
        if not isinstance(old, dict):
            old = {}
        auto = bool(p.get('auto', True))
        # A manual binding is never overwritten by the automatic flow.
        if auto and old and old.get('auto') is False and not p.get('force'):
            return 200, dict(old, ok=True, key=key, kept='manual')
        rec = {'model': str(p.get('model') or old.get('model') or '')[:400],
               'name': str(p.get('name') or old.get('name') or '')[:80],
               'auto': auto, 'updated': time.strftime('%Y-%m-%d %H:%M:%S'),
               'bind': _clean_bind(p.get('bind')), 'verify': {}}
        v = p.get('verify')
        if isinstance(v, dict):
            rec['verify'] = {str(k)[:20]: round(float(x), 4) for k, x in list(v.items())[:20] if isinstance(x, (int, float))}
        os.makedirs(BIND_DIR, exist_ok=True)
        # A temp file of its own per save: a shared name could be moved away by another save.
        fd, tmp = tempfile.mkstemp(prefix=key + '.', suffix='.tmp', dir=BIND_DIR)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(rec, f, ensure_ascii=False, indent=1)
            os.replace(tmp, _path(key))
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return 200, dict(rec, ok=True, key=key)
