# -*- coding: utf-8 -*-
"""M25 theater character cards: data comes from the main app's character cards, turnarounds are built by the image API, stored in the theater, and used as references when a CG shows the character.

One character card = static/vn/assets/cast/<cid>/
    card.json        name, settings from the main app (personality / tone / background... copied verbatim, read-only), model path, one-line appearance, per-file status
    face.png         the main app's "card face" image (/api/characters/catgirl/<name>/card-face)
    fullbody.png     full-body reference: preferably a front full-body capture of the character's own Live2D model in a headless browser; falls back to the card face
    turnaround.png   turnaround sheet (front / side / back), generated via the image API's /images/edits using fullbody as reference
cid = short hash of the name (non-ASCII names stay out of paths); card.json stores the original name.

Endpoints:
  GET  /theater-gen/cast                 list (all characters in the main app + status of cards built in the theater)
  GET  /theater-gen/cast/<cid>           one card
  POST /theater-gen/cast/build {name, force?}   build a card (async): fetch data -> capture full body -> generate turnaround
  GET  /theater-gen/cast/job/<id>        build progress
CG side: when gen_scene_media renders, it looks up cards by character names in the shot and uses turnaround (else fullbody / face) as reference.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import threading
import time
import urllib.parse
import urllib.request
import uuid

import gen_image_quality as IQ

import gal_paths  # M45
DEMO_ENV = gal_paths.HOME
CAST_DIR = gal_paths.CAST_IMG
CAST_URL = '/static/vn/assets/cast/'
PYENV = gal_paths.PYENV
CAPTURE = os.path.join(gal_paths.TOOLS, 'capture_fullbody.py')
UPSTREAM = 'http://127.0.0.1:48911'
# 剧场里一直在用的 Yui（yui-sister）是独立的演示模型，不在主程序角色卡里；保留为内置卡
BUILTIN = {'yui': {'name': 'Yui', 'model': '/static/yui-sister/yui-sister.model3.json', 'builtin': True}}

TURNAROUND_PROMPT = (
    'Character turnaround reference sheet of THIS exact character from the reference image: three full-body views '
    'side by side on a plain white background — front view, side view (facing left), back view. Keep the design '
    '100% identical to the reference: same face, hair style and color, ears / accessories, outfit, colors and props. '
    'Clean anime cel shading, crisp lineart, flat even lighting, neutral standing pose, no shadows on the background, '
    'no text, no labels.')


def cid_of(name):
    if name in ('Yui', 'yui'):
        return 'yui'
    return 'c' + hashlib.sha1(str(name).encode('utf-8')).hexdigest()[:10]


def _get_json(path, timeout=10):
    with urllib.request.urlopen(urllib.request.Request(UPSTREAM + path, headers={'User-Agent': 'NEKO-Theater/1.0'}),
                                timeout=timeout) as r:
        return json.loads(r.read().decode('utf-8', 'replace'))


def _get_bytes(path, timeout=15):
    with urllib.request.urlopen(urllib.request.Request(UPSTREAM + path, headers={'User-Agent': 'NEKO-Theater/1.0'}),
                                timeout=timeout) as r:
        return r.read(), r.headers.get('Content-Type', '')


def resolve_model_url(model_path):
    """The model_path stored in a character card comes in several forms ('Blue cat/Blue cat.model3.json', '/workshop/.../x.model3.json', 'mkw/mkw.model3.json');
    use the main app's model list (/api/live2d/models) to turn it into a URL loadable directly from 48911."""
    if not model_path:
        return None
    mp = urllib.parse.unquote(str(model_path)).replace(chr(92), '/')
    try:
        items = _get_json('/api/live2d/models')
        items = items if isinstance(items, list) else items.get('models', [])
    except Exception:
        items = []
    folder = mp.strip('/').split('/')[-2] if '/' in mp.strip('/') else mp
    for it in items:
        path = urllib.parse.unquote(it.get('path') or '')
        if path == mp or path.endswith(mp.lstrip('/')):
            return it['path']
    for it in items:   # 按模型文件夹名匹配（角色卡只记了「文件夹/文件」时）
        if it.get('name') == folder:
            return it['path']
    return mp if mp.startswith('/') else None


def read_card(cid):
    p = os.path.join(CAST_DIR, cid, 'card.json')
    try:
        with open(p, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return None


def write_card(cid, card):
    d = os.path.join(CAST_DIR, cid)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, 'card.json.tmp'), 'w', encoding='utf-8') as f:
        json.dump(card, f, ensure_ascii=False, indent=1)
    os.replace(os.path.join(d, 'card.json.tmp'), os.path.join(d, 'card.json'))


def ref_for_names(text):
    """For CG: return the reference image (turnaround preferred) of whichever carded character appears in the shot / dialogue; None if nothing matches."""
    if not os.path.isdir(CAST_DIR):
        return None, None
    t = str(text or '')
    best = None
    for cid in os.listdir(CAST_DIR):
        card = read_card(cid) or {}
        names = [card.get('name')] + list(card.get('aliases') or [])
        if cid == 'yui':
            names += ['Yui', '她', 'girl', 'her ']
        if any(n and n in t for n in names):
            for fn in ('turnaround.png', 'fullbody.png', 'face.png'):
                p = os.path.join(CAST_DIR, cid, fn)
                if os.path.exists(p):
                    # 名字精确命中的卡优先于「她」这种泛指
                    exact = any(n and n in t for n in [card.get('name')] + list(card.get('aliases') or []))
                    if not best or (exact and not best[2]):
                        best = (p, card.get('name') or cid, exact)
                    break
    return (best[0], best[1]) if best else (None, None)


class CastMixin(object):
    """Mixin for GenService: depends on self._image_config / self.log / self.authoring_names."""

    def _cast_state(self):
        st = getattr(self, '_cast_st', None)
        if st is None:
            st = self._cast_st = {'jobs': {}, 'lock': threading.Lock(), 'run': threading.Lock()}
        return st

    # ---------------------------------------------------------------- 列表 / 读取
    def cast_list(self):
        items, seen = [], set()
        try:
            chars = _get_json('/api/characters')
            current = chars.get('当前猫娘')
            for name, c in (chars.get('猫娘') or {}).items():
                cid = cid_of(name)
                seen.add(cid)
                card = read_card(cid) or {}
                items.append(self._cast_summary(cid, name, card, c, current == name))
        except Exception as e:  # noqa: BLE001
            self.log('cast list: main program unreachable %s' % e)
        for cid, b in BUILTIN.items():
            if cid in seen:
                continue
            card = read_card(cid) or {}
            items.append(self._cast_summary(cid, b['name'], card, {'live2d': b['model']}, False, builtin=True))
        return 200, {'ok': True, 'items': items}

    @staticmethod
    def _cast_summary(cid, name, card, raw, current, builtin=False):
        d = os.path.join(CAST_DIR, cid)
        files = {fn: os.path.exists(os.path.join(d, fn + '.png')) for fn in ('face', 'fullbody', 'turnaround')}
        return {'cid': cid, 'name': name, 'current': current, 'builtin': builtin,
                'model': card.get('model') or (raw or {}).get('live2d'),
                # M37：直接能加载的模型地址（角色卡里有时只记了文件夹名）
                'model_url': card.get('model') if str(card.get('model') or '').endswith('.model3.json') else
                resolve_model_url(((raw or {}).get('_reserved') or {}).get('avatar', {}).get('live2d', {}).get('model_path')
                                  or (raw or {}).get('live2d')),
                'face': CAST_URL + cid + '/face.png' if files['face'] else None,
                'fullbody': CAST_URL + cid + '/fullbody.png' if files['fullbody'] else None,
                'turnaround': CAST_URL + cid + '/turnaround.png' if files['turnaround'] else None,
                'built': bool(card), 'updated': card.get('updated'), 'look': card.get('look')}

    def cast_get(self, cid):
        card = read_card(cid)
        if not card:
            return 404, {'ok': False, 'reason': 'not_built'}
        return 200, dict(card, ok=True)

    # ---------------------------------------------------------------- 建卡
    def cast_build(self, payload):
        payload = payload or {}
        name = str(payload.get('name') or '').strip()
        if not name:
            return 400, {'ok': False, 'reason': 'name_required'}
        jid = 'cj-' + uuid.uuid4().hex[:10]
        job = {'id': jid, 'name': name, 'cid': cid_of(name), 'state': 'queued', 'steps': [], 'force': bool(payload.get('force'))}
        with self._cast_state()['lock']:
            self._cast_state()['jobs'][jid] = job
        threading.Thread(target=self._cast_run, args=(job,), daemon=True).start()
        return 202, {'ok': True, 'job': jid, 'cid': job['cid']}

    def cast_job(self, jid):
        job = self._cast_state()['jobs'].get(jid)
        if not job:
            return 404, {'ok': False, 'reason': 'not_found'}
        return 200, {'ok': True, 'id': jid, 'state': job['state'], 'steps': job['steps'], 'cid': job['cid'],
                     'error': job.get('error')}

    def _cast_step(self, job, text):
        job['steps'].append(time.strftime('%H:%M:%S ') + text)
        self.log('cast %s: %s' % (job['cid'], text))

    def _cast_run(self, job):
        with self._cast_state()['run']:
            try:
                job['state'] = 'running'
                name, cid = job['name'], job['cid']
                d = os.path.join(CAST_DIR, cid)
                os.makedirs(d, exist_ok=True)
                card = read_card(cid) or {}
                # ① 主程序角色卡数据（只读，原样带过来）
                raw, model = {}, None
                if cid in BUILTIN:
                    model = BUILTIN[cid]['model']
                    profile = {}
                else:
                    chars = _get_json('/api/characters')
                    raw = (chars.get('猫娘') or {}).get(name)
                    if raw is None:
                        raise RuntimeError('主程序里没有这个角色：%s' % name)
                    model_path = raw.get('live2d') or ((raw.get('_reserved') or {}).get('avatar') or {}).get('live2d', {}).get('model_path')
                    model = resolve_model_url(model_path) or model_path
                    profile = {k: v for k, v in raw.items() if not k.startswith('_') and k not in
                               ('live2d', 'live2d_item_id', 'model_type', 'touch_set', 'voice_id')}
                card.update({'cid': cid, 'name': name, 'model': model, 'model_type': raw.get('model_type') or 'live2d',
                             'profile': profile, 'source': 'builtin' if cid in BUILTIN else 'main_program'})
                self._cast_step(job, '读取角色卡：%d 项设定，模型 %s' % (len(profile), model))
                # ② 卡面图
                if cid not in BUILTIN:
                    try:
                        img, ct = _get_bytes('/api/characters/catgirl/%s/card-face' % urllib.parse.quote(name))
                        if img[:8] == b'\x89PNG\r\n\x1a\n' or 'image' in ct:
                            with open(os.path.join(d, 'face.png'), 'wb') as f:
                                f.write(img)
                            self._cast_step(job, '卡面图已保存')
                    except Exception as e:  # noqa: BLE001
                        self._cast_step(job, '卡面图读取失败：%s' % str(e)[:60])
                # ③ 全身参考：截该角色自己的 Live2D 模型；截不到用卡面
                fb = os.path.join(d, 'fullbody.png')
                if job['force'] or not os.path.exists(fb):
                    ok = False
                    if model and str(card.get('model_type') or 'live2d') == 'live2d':
                        url_model = model
                        try:
                            r = subprocess.run([PYENV, CAPTURE, cid, url_model], capture_output=True, text=True,
                                               timeout=180, encoding='utf-8', errors='replace')
                            ok = r.returncode == 0 and os.path.exists(fb)
                            if not ok:
                                self._cast_step(job, '截全身失败：%s' % (r.stderr or r.stdout)[-120:])
                        except Exception as e:  # noqa: BLE001
                            self._cast_step(job, '截全身失败：%s' % str(e)[:80])
                    if not ok and os.path.exists(os.path.join(d, 'face.png')):
                        import shutil
                        shutil.copyfile(os.path.join(d, 'face.png'), fb)
                        ok = True
                        self._cast_step(job, '用卡面图作全身参考（模型截不到）')
                    if not ok:
                        raise RuntimeError('拿不到这个角色的任何图片（模型截不到、也没有卡面）')
                    self._cast_step(job, '全身参考图已保存')
                # ④ 三视图
                tp = os.path.join(d, 'turnaround.png')
                if job['force'] or not os.path.exists(tp):
                    cfg = self._image_config()
                    img = IQ.image_edit_call(cfg, TURNAROUND_PROMPT, fb, '1536x1024')
                    with open(tp, 'wb') as f:
                        f.write(img)
                    self._cast_step(job, '三视图已生成（%s）' % cfg['model'])
                # ⑤ 外观一句话（给 CG 提示词用，不靠模型读图：从设定 + 名字拼）
                card['look'] = card.get('look') or ''
                card['files'] = {fn: CAST_URL + cid + '/' + fn + '.png' for fn in ('face', 'fullbody', 'turnaround')
                                 if os.path.exists(os.path.join(d, fn + '.png'))}
                card['updated'] = time.strftime('%Y-%m-%d %H:%M:%S')
                card.setdefault('aliases', [])
                write_card(cid, card)
                job['state'] = 'done'
                self._cast_step(job, '角色卡完成')
            except Exception as e:  # noqa: BLE001
                job['state'] = 'failed'
                job['error'] = str(e)[:200]
                self._cast_step(job, '失败：%s' % str(e)[:120])
