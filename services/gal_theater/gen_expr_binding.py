# -*- coding: utf-8 -*-
"""M34 expression binding: the first time any Live2D model goes on stage, auto-generate an "emotion -> expression" binding, save it, and reuse it afterwards.

One file per model at gen_workspace/expr_bindings/<key>.json, key = hash of the model3.json URL:
    {model, name, auto: true/false, updated,
     verify: {emotion: visual change amount},  # auto-check: render and compare against the neutral face; bindings with too little change get replaced
     bind:  {happy|sad|angry|surprised: [{src, id/file, name, k}] }}
src: expr (the model's own expression file) / param (effect parameter recognized by display name, e.g. "blush", "crying") / synth (synthesized from standard parameters)
auto=false means the user edited it manually in the panel; the automatic flow will not overwrite it.

Endpoints:
  GET  /theater-gen/expr-binding/<key>
  POST /theater-gen/expr-binding/<key>   {model, name, bind, verify?, auto?}
  GET  /theater-gen/expr-binding         list
"""
from __future__ import annotations

import json
import os
import re
import time

import gal_paths  # M45
DEMO_ENV = gal_paths.HOME
BIND_DIR = os.path.join(gal_paths.DATA, 'expr_bindings')
KEY_RE = re.compile(r'^mb-[a-z0-9]{6,16}$')
CATS = ('happy', 'sad', 'angry', 'surprised')


def _path(key):
    return os.path.join(BIND_DIR, key + '.json')


def _clean_bind(b):
    out = {}
    if not isinstance(b, dict):
        return out
    for cat in CATS:
        items = []
        for it in (b.get(cat) or [])[:6]:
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
        old = {}
        try:
            with open(_path(key), 'r', encoding='utf-8') as f:
                old = json.load(f)
        except Exception:
            pass
        auto = bool(p.get('auto', True))
        # 用户手动改过的绑定，自动流程不覆盖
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
        tmp = _path(key) + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(rec, f, ensure_ascii=False, indent=1)
        os.replace(tmp, _path(key))
        return 200, dict(rec, ok=True, key=key)

    def expr_binding_list(self):
        items = []
        if os.path.isdir(BIND_DIR):
            for fn in os.listdir(BIND_DIR):
                if not fn.endswith('.json'):
                    continue
                try:
                    with open(os.path.join(BIND_DIR, fn), 'r', encoding='utf-8') as f:
                        d = json.load(f)
                    items.append({'key': fn[:-5], 'name': d.get('name'), 'model': d.get('model'), 'auto': d.get('auto'),
                                  'updated': d.get('updated'), 'cats': {c: len(d.get('bind', {}).get(c) or []) for c in CATS},
                                  'verify': d.get('verify')})
                except Exception:
                    continue
        return 200, {'ok': True, 'items': items}
