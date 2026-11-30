# -*- coding: utf-8 -*-
"""M21 剧本收藏：生成 / 编辑好的剧本存到磁盘，之后随时打开再演。

存放：_demo_env/gen_workspace/saved_stories/<id>.json（一个剧本一个文件，含剧情图 + 元数据）
接口（全部经 3200 桥转发到 gen_service）：
  GET  /theater-gen/saved                    列表（只返回元数据，不含剧情）
  GET  /theater-gen/saved/<id>               取一个（含剧情）
  POST /theater-gen/saved                    保存 {story, title?, id?(覆盖), note?}
  POST /theater-gen/saved/<id>/delete        删除（不用 DELETE 方法，桥只放行 GET/POST）
  POST /theater-gen/saved/<id>/warm          预热：把这部剧女主的全部台词在后台合成好（语音缓存到磁盘）
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid

from gen_progress import progress_summary

import gal_paths  # M45
DEMO_ENV = gal_paths.HOME
SAVE_DIR = os.path.join(gal_paths.DATA, 'saved_stories')
ID_RE = re.compile(r'^sv-[a-f0-9]{10}$')
MAX_SAVED = 200


def _now():
    return time.strftime('%Y-%m-%d %H:%M:%S')


_DESC_HEAD = r'^(她|{name})[^。！？…「『“：:]{0,30}(说|道|问|喊|嘟囔|嘀咕|小声|轻声|低声|开口)[^。！？：:]{0,6}[：:]'


def speak_text(text, speaker=''):
    """M50：和 vn-voice.js 的 clean() 一模一样——只留真正说出口的话。预热的缓存键要和播放时一致才命中。"""
    t = str(text or '')
    t = re.sub(r'[（(][^）)]*[）)]', '', t)
    t = re.sub(r'[【\[〔][^】\]〕]*[】\]〕]', '', t)
    t = re.sub(r'\*[^*]*\*', '', t)
    t = re.sub(r'[（(【\[〔*].*$', '', t)
    q = re.findall(r'[「『“][^」』”]*[」』”]', t)
    if q:
        t = '，'.join(x[1:-1] for x in q)
    else:
        t = re.sub(_DESC_HEAD.replace('{name}', re.escape(speaker or '她')), '', t)
    t = re.sub(r'[「」『』"“”]', '', t)
    return re.sub(r'^[\s，,。…]+', '', t).strip()


def heroine_lines(story, heroine='', player=''):
    """剧本里所有女主台词（含选项回应），按节点顺序，去重。语音预热用。"""
    nodes = story.get('nodes') or []
    if isinstance(nodes, dict):
        nodes = [dict(v, id=k) for k, v in nodes.items()]
    start = story.get('start')
    nodes = sorted(nodes, key=lambda n: 0 if n.get('id') == start else 1)
    out, seen = [], set()

    def add(b):
        if not isinstance(b, dict) or b.get('who') != 'heroine':
            return
        t = speak_text(str(b.get('text') or '').replace('{heroine}', heroine).replace('{player}', player), heroine)
        if t and re.search(r'[一-龥A-Za-z0-9]', t) and t not in seen:
            seen.add(t)
            out.append(t)
    for n in nodes:
        for b in n.get('beats') or []:
            add(b)
            for c in (b.get('choice') or []) if isinstance(b, dict) else []:
                for r in (c.get('reply') or []):
                    add(r)
    return out


class SavedStoryMixin(object):
    """混入 GenService：依赖 self.tts / self.authoring_names / self.log。"""

    def _saved_lock(self):
        lk = getattr(self, '_saved_lk', None)
        if lk is None:
            lk = self._saved_lk = threading.RLock()
        return lk

    @staticmethod
    def _saved_path(sid):
        return os.path.join(SAVE_DIR, sid + '.json')

    def saved_list(self):
        items = []
        if os.path.isdir(SAVE_DIR):
            for fn in os.listdir(SAVE_DIR):
                if not fn.endswith('.json'):
                    continue
                try:
                    with open(os.path.join(SAVE_DIR, fn), 'r', encoding='utf-8') as f:
                        d = json.load(f)
                    g = d.get('gift')
                    if g and not g.get('delivered'):
                        continue      # M54：她写的礼物，没到日子不出现
                    items.append({k: d.get(k) for k in ('id', 'title', 'note', 'created', 'updated', 'nodes',
                                                        'lines', 'endings', 'source', 'voice')})
                    if g:
                        items[-1]['gift'] = {k: g.get(k) for k in ('kind', 'occasion', 'date', 'why', 'memory')}
                    items[-1]['progress'] = progress_summary(d.get('id') or '')   # M26：继续 / 收集进度
                except Exception:
                    continue
        items.sort(key=lambda x: x.get('updated') or '', reverse=True)
        return 200, {'ok': True, 'items': items}

    def saved_get(self, sid):
        if not ID_RE.match(sid or ''):
            return 400, {'ok': False, 'reason': 'bad_id'}
        p = self._saved_path(sid)
        if not os.path.exists(p):
            return 404, {'ok': False, 'reason': 'not_found'}
        with open(p, 'r', encoding='utf-8') as f:
            return 200, dict(json.load(f), ok=True)

    def saved_put(self, payload):
        payload = payload or {}
        story = payload.get('story')
        if not isinstance(story, dict) or not story.get('nodes'):
            return 400, {'ok': False, 'reason': 'story_required'}
        raw = json.dumps(story, ensure_ascii=False)
        if len(raw) > 2_000_000:
            return 400, {'ok': False, 'reason': 'story_too_large'}
        sid = payload.get('id')
        with self._saved_lock():
            os.makedirs(SAVE_DIR, exist_ok=True)
            old = None
            if sid and ID_RE.match(sid) and os.path.exists(self._saved_path(sid)):
                with open(self._saved_path(sid), 'r', encoding='utf-8') as f:
                    old = json.load(f)
            else:
                if len([f for f in os.listdir(SAVE_DIR) if f.endswith('.json')]) >= MAX_SAVED:
                    return 409, {'ok': False, 'reason': 'too_many_saved'}
                sid = 'sv-' + uuid.uuid4().hex[:10]
            nodes = story.get('nodes') or []
            n_nodes = len(nodes) if isinstance(nodes, (list, dict)) else 0
            names = self.authoring_names() if hasattr(self, 'authoring_names') else {}
            lines = heroine_lines(story, names.get('catgirl_name') or '', names.get('player_name') or '')
            endings = sum(1 for n in (nodes if isinstance(nodes, list) else nodes.values()) if isinstance(n, dict) and n.get('ending'))
            rec = {
                'id': sid,
                'title': str(payload.get('title') or story.get('title') or '未命名剧本')[:40],
                'note': str(payload.get('note') or (old or {}).get('note') or '')[:200],
                'source': str(payload.get('source') or (old or {}).get('source') or 'manual')[:20],
                'created': (old or {}).get('created') or _now(),
                'updated': _now(),
                'nodes': n_nodes, 'lines': len(lines), 'endings': endings,
                'voice': (old or {}).get('voice') if old and old.get('lines') == len(lines) else None,
                'story': story,
            }
            if old and old.get('gift'):
                rec['gift'] = old['gift']       # M54：她写的礼物，用户改过再存也还是她送的
            story['title'] = rec['title']   # 剧情图里的标题跟保存名一致，打开后顶栏 / 结局卡显示的就是这个名字
            tmp = self._saved_path(sid) + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(rec, f, ensure_ascii=False)
            os.replace(tmp, self._saved_path(sid))
        # 保存即开始预热语音（后台，一次一句，不压垮本机 TTS）
        self.saved_warm(sid)
        return 200, {'ok': True, 'id': sid, 'title': rec['title'], 'lines': len(lines)}

    def saved_delete(self, sid):
        if not ID_RE.match(sid or ''):
            return 400, {'ok': False, 'reason': 'bad_id'}
        p = self._saved_path(sid)
        if not os.path.exists(p):
            return 404, {'ok': False, 'reason': 'not_found'}
        os.remove(p)
        if hasattr(self, 'progress_delete_all'):
            self.progress_delete_all(sid)   # M26：剧本删了，它的存档 / 已读 / 收集一起删
        return 200, {'ok': True}

    # ---------------------------------------------------------------- 语音预热
    def _warm_state(self):
        st = getattr(self, '_warm_st', None)
        if st is None:
            st = self._warm_st = {'jobs': {}, 'lock': threading.Lock()}
        return st

    def saved_warm(self, sid, lines=None):
        """后台把台词逐句合成（已在磁盘缓存的直接命中，几毫秒）。进度写回剧本文件的 voice 字段。"""
        if lines is None:
            code, rec = self.saved_get(sid)
            if code != 200:
                return code, rec
            names = self.authoring_names() if hasattr(self, 'authoring_names') else {}
            lines = heroine_lines(rec.get('story') or {}, names.get('catgirl_name') or '', names.get('player_name') or '')
        ws = self._warm_state()
        with ws['lock']:
            cur = ws['jobs'].get(sid)
            if cur and cur.get('state') == 'running':
                return 200, {'ok': True, 'state': 'running', 'done': cur['done'], 'total': cur['total']}
            job = {'state': 'running', 'done': 0, 'failed': 0, 'total': len(lines), 'started': time.time()}
            ws['jobs'][sid] = job

        def run():
            for t in lines:
                try:
                    code, meta, _a = self.tts({'text': t})
                    if code == 200:
                        job['done'] += 1
                    else:
                        job['failed'] += 1
                        if meta.get('reason') in ('tts_not_configured',):
                            break
                except Exception:
                    job['failed'] += 1
            job['state'] = 'done'
            job['secs'] = round(time.time() - job['started'], 1)
            self.log('voice warm %s: %d/%d ok in %ss' % (sid, job['done'], job['total'], job['secs']))
            if ID_RE.match(sid or ''):
                try:
                    with self._saved_lock():
                        p = self._saved_path(sid)
                        with open(p, 'r', encoding='utf-8') as f:
                            rec = json.load(f)
                        rec['voice'] = {'ready': job['done'], 'total': job['total'], 'at': _now()}
                        with open(p, 'w', encoding='utf-8') as f:
                            json.dump(rec, f, ensure_ascii=False)
                except Exception:
                    pass
        threading.Thread(target=run, daemon=True).start()
        return 200, {'ok': True, 'state': 'running', 'done': 0, 'total': len(lines)}

    def warm_status(self, sid):
        job = self._warm_state()['jobs'].get(sid)
        if not job:
            return 200, {'ok': True, 'state': 'idle'}
        return 200, {'ok': True, 'state': job['state'], 'done': job['done'], 'failed': job['failed'], 'total': job['total']}

    def warm_lines(self, payload):
        """POST /theater-gen/voice/warm {key, lines[]}：没保存的剧本也能预热（生成完立刻调）"""
        payload = payload or {}
        key = str(payload.get('key') or 'live')[:40]
        lines = [str(x)[:300] for x in (payload.get('lines') or []) if str(x).strip()][:400]
        return self.saved_warm('tmp-' + re.sub(r'[^A-Za-z0-9_-]', '', key), lines)
