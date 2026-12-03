# -*- coding: utf-8 -*-
"""Per-model expression bindings for the stage (static/theater/curtain/vn/vn-expr-adapt.js).

The first time a Live2D model goes on stage the page builds an "emotion -> expression"
binding, verifies it by rendering, and stores it here; later shows reuse it.

One file per model at <stage data>/expr_bindings/<key>.json, key = hash of the model3.json URL:
    {model, name, auto, updated,
     verify: {emotion: measured visual change},
     bind:   {happy|sad|angry|surprised: [{src, id/file, name, k}]}}
src: expr (the model's own expression file) / param (effect parameter found by name) /
synth (built from standard parameters). auto=false marks a manual binding, which the
automatic flow never overwrites.

  GET  /api/theater-numeric/stage/expr-binding/<key>
  POST /api/theater-numeric/stage/expr-binding/<key>   {model, name, bind, verify?, auto?, force?}
"""
from __future__ import annotations

import json
import math
import os
import re
import tempfile
import threading
import time

KEY_RE = re.compile(r'^mb-[a-z0-9]{6,16}$')
CATS = ('happy', 'sad', 'angry', 'surprised')
# Read, manual-binding check and replace run as one step, so an automatic save that
# read an empty record cannot overwrite a manual binding committed in between.
_write_lock = threading.Lock()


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


def _clean_verify(v):
    """Measured changes, or None when one of them cannot be stored as a plain JSON number.

    ``float('1e1000')`` is ``inf``: it passes an isinstance check, writes as ``Infinity``
    (invalid JSON) and then makes every later read fail. Such a save is refused before
    anything is replaced, so the previous record stays readable.
    """
    if not isinstance(v, dict):
        return {}
    out = {}
    for k, x in list(v.items())[:20]:
        if not isinstance(x, (int, float)):
            continue
        try:
            value = round(float(x), 4)
        except (OverflowError, ValueError, TypeError):
            return None
        if not math.isfinite(value):
            return None
        out[str(k)[:20]] = value
    return out


class ExprBindingMixin(object):
    """Mixin for StageMediaService; uses bind_dir."""

    def _bind_path(self, key):
        return os.path.join(self.bind_dir, key + '.json')

    def expr_binding_get(self, key):
        if not KEY_RE.match(key or ''):
            return 400, {'ok': False, 'reason': 'bad_key'}
        try:
            with open(self._bind_path(key), 'r', encoding='utf-8') as f:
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

    def _expr_binding_write(self, key, p):
        old = {}
        path = self._bind_path(key)
        try:
            with open(path, 'r', encoding='utf-8') as f:
                old = json.load(f)
        except Exception:
            pass
        if not isinstance(old, dict):
            old = {}
        auto = bool(p.get('auto', True))
        # A manual binding is never overwritten by the automatic flow.
        if auto and old and old.get('auto') is False and not p.get('force'):
            return 200, dict(old, ok=True, key=key, kept='manual')
        verify = _clean_verify(p.get('verify'))
        if verify is None:
            return 400, {'ok': False, 'reason': 'bad_verify'}
        rec = {'model': str(p.get('model') or old.get('model') or '')[:400],
               'name': str(p.get('name') or old.get('name') or '')[:80],
               'auto': auto, 'updated': time.strftime('%Y-%m-%d %H:%M:%S'),
               'bind': _clean_bind(p.get('bind')), 'verify': verify}
        bind_dir = os.path.dirname(path)
        os.makedirs(bind_dir, exist_ok=True)
        # A temp file of its own per save: a shared name could be moved away by another save.
        fd, tmp = tempfile.mkstemp(prefix=key + '.', suffix='.tmp', dir=bind_dir)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(rec, f, ensure_ascii=False, indent=1)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return 200, dict(rec, ok=True, key=key)
