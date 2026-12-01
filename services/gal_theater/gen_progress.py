# -*- coding: utf-8 -*-
"""M26 theater play progress: stored server-side per story (no longer only in the browser).

One file per story at gen_workspace/progress/<key>.json:
    slots     save slots: auto (autosave, where you stopped), quick (quick save), 1..12 (manual)
              each save = {say: line index, choices: [option index picked at each choice...], rk: position of this line in the story (node:beat),
                         who, text, node, vars{affection, flags, path}, thumb, title, at}
              on load the frontend recompiles the story from scratch, replays the choices, and fast-forwards to line `say` -- background / music / CG / affection are all restored by replay
    read      lines already read: {node:beat: 1} (SKIP only skips lines present here)
    cg        CG gallery: CGs seen (keyed by node:beat, with image URL and the line that triggered it)
    endings   endings collected: {node: {type, title, at, count}}
key: saved stories use sv-xxxxxxxxxx (same id as in the saved list); unsaved ones (templates / freshly generated) use tp-<title hash>.

Endpoints:
  GET  /theater-gen/progress/<key>
  POST /theater-gen/progress/<key> {op: save|delete|read|cg|ending|clear, ...}
"""
from __future__ import annotations

import json
import os
import re
import threading
import time

import gal_paths  # M45
DEMO_ENV = gal_paths.HOME
PROG_DIR = os.path.join(gal_paths.DATA, 'progress')
# M39：主程序互动剧场的剧本用 nm-<story_id>（story_xxxxxxxxxxxx）
KEY_RE = re.compile(r'^(sv-[a-f0-9]{10}|tp-[a-z0-9]{4,16}|nm-story_[a-z0-9]{6,24})$')
SLOT_RE = re.compile(r'^(auto|quick|[1-9]|1[0-2])$')
MAX_READ = 20000
MAX_CG = 300


def _now():
    return time.strftime('%Y-%m-%d %H:%M:%S')


def _empty():
    return {'slots': {}, 'read': {}, 'cg': [], 'endings': {}}


def _path(key):
    return os.path.join(PROG_DIR, key + '.json')


def read_progress(key):
    try:
        with open(_path(key), 'r', encoding='utf-8') as f:
            d = json.load(f)
        for k, v in _empty().items():
            d.setdefault(k, v)
        return d
    except Exception:
        return _empty()


def progress_summary(key):
    """For the story list: whether an autosave exists ("Continue") and collection progress."""
    if not os.path.exists(_path(key)):
        return None
    d = read_progress(key)
    auto = d['slots'].get('auto')
    return {'auto': {k: auto.get(k) for k in ('at', 'say', 'text', 'who', 'finished')} if auto else None,
            'slots': len([s for s in d['slots'] if s not in ('auto',)]),
            'endings': len(d['endings']), 'cg': len(d['cg']), 'read': len(d['read'])}


def _clean_slot(data):
    data = data if isinstance(data, dict) else {}
    out = {}
    try:
        out['say'] = max(0, int(data.get('say') or 0))
    except Exception:
        out['say'] = 0
    out['choices'] = [int(x) for x in (data.get('choices') or []) if isinstance(x, (int, float))][:500]
    for k in ('rk', 'who', 'text', 'node', 'thumb', 'title', 'sig', 'from', 'session_id', 'revision', 'chapter'):
        v = data.get(k)
        if v is not None:
            out[k] = str(v)[:400]
    v = data.get('vars')
    if isinstance(v, dict):
        out['vars'] = {'affection': v.get('affection', 0), 'flags': v.get('flags') or {},
                       'path': [str(x) for x in (v.get('path') or []) if x][:200]}
    out['finished'] = bool(data.get('finished'))
    out['at'] = _now()
    return out


class ProgressMixin(object):
    """Mixin for GenService."""

    def _prog_lock(self):
        lk = getattr(self, '_prog_lk', None)
        if lk is None:
            lk = self._prog_lk = threading.Lock()
        return lk

    def progress_get(self, key):
        if not KEY_RE.match(key or ''):
            return 400, {'ok': False, 'reason': 'bad_key'}
        d = read_progress(key)
        return 200, dict(d, ok=True, key=key)

    def progress_post(self, key, payload):
        if not KEY_RE.match(key or ''):
            return 400, {'ok': False, 'reason': 'bad_key'}
        p = payload if isinstance(payload, dict) else {}
        op = p.get('op')
        with self._prog_lock():
            d = read_progress(key)
            if op == 'save':
                slot = str(p.get('slot') or '')
                if not SLOT_RE.match(slot):
                    return 400, {'ok': False, 'reason': 'bad_slot'}
                d['slots'][slot] = _clean_slot(p.get('data'))
            elif op == 'delete':
                d['slots'].pop(str(p.get('slot') or ''), None)
            elif op == 'read':
                for k in (p.get('keys') or [])[:2000]:
                    if isinstance(k, str) and len(k) < 120:
                        d['read'][k] = 1
                if len(d['read']) > MAX_READ:
                    d['read'] = dict(list(d['read'].items())[-MAX_READ:])
            elif op == 'cg':
                it = p.get('item') if isinstance(p.get('item'), dict) else {}
                k = str(it.get('k') or '')[:160]
                if not k:
                    return 400, {'ok': False, 'reason': 'cg_key_required'}
                hit = next((x for x in d['cg'] if x.get('k') == k), None)
                if not hit:
                    hit = {'k': k, 'first': _now()}
                    d['cg'].append(hit)
                for f in ('kind', 'show', 'line', 'because', 'scene', 'node', 'beat'):
                    if it.get(f) is not None:
                        hit[f] = it[f] if f == 'beat' else str(it[f])[:400]
                if it.get('url'):
                    hit['url'] = str(it['url'])[:400]
                d['cg'] = d['cg'][-MAX_CG:]
            elif op == 'ending':
                node = str(p.get('node') or '')[:80]
                if not node:
                    return 400, {'ok': False, 'reason': 'node_required'}
                e = d['endings'].get(node) or {'first': _now(), 'count': 0}
                e.update({'type': str(p.get('type') or 'normal')[:20], 'title': str(p.get('title') or '')[:80],
                          'at': _now(), 'count': int(e.get('count') or 0) + 1})
                d['endings'][node] = e
            elif op == 'clear':
                what = p.get('what') or 'all'
                if what == 'all':
                    d = _empty()
                elif what in ('read', 'cg', 'endings', 'slots'):
                    d[what] = _empty()[what]
            else:
                return 400, {'ok': False, 'reason': 'bad_op'}
            os.makedirs(PROG_DIR, exist_ok=True)
            tmp = _path(key) + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(d, f, ensure_ascii=False)
            os.replace(tmp, _path(key))
        if op == 'read':
            return 200, {'ok': True, 'read': len(d['read'])}
        return 200, dict(d, ok=True, key=key)

    def progress_delete_all(self, key):
        try:
            os.remove(_path(key))
        except OSError:
            pass
