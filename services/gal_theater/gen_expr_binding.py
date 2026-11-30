# -*- coding: utf-8 -*-
"""M34 表情绑定：任何 Live2D 模型第一次上台时自动生成一份「情绪 → 表情」绑定，存下来，之后直接用。

一个模型一个文件 gen_workspace/expr_bindings/<key>.json，key = 模型 model3.json 地址的哈希：
    {model, name, auto: true/false, updated,
     verify: {情绪: 画面变化量},            # 自动校验：真的渲染出来对比中性脸，变化太小的绑定会被换掉
     bind:  {happy|sad|angry|surprised: [{src, id/file, name, k}] }}
src: expr（模型自带表情文件）/ param（按显示名认出的效果参数，如「脸红」「哭哭」）/ synth（标准参数合成）
auto=false 表示用户在面板里手动改过，自动流程不再覆盖。

接口：
  GET  /theater-gen/expr-binding/<key>
  POST /theater-gen/expr-binding/<key>   {model, name, bind, verify?, auto?}
  GET  /theater-gen/expr-binding         列表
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
