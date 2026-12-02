# -*- coding: utf-8 -*-
"""M23 prepare all story assets at once: as soon as a story is generated / saved, render all backgrounds and CGs server-side and write them back into the story.

Why this layer exists (measured 2026-11-25):
  - Previously the browser only requested a CG when that line played; rendering takes 40-60 s, so players only saw a text "illustration card";
  - The browser only remembered results within the current page; saved stories had no image URLs, so reopening meant requesting again;
  - The {heroine} / {player} placeholders were substituted in some places but not others, so cache keys mismatched and the same image was rendered repeatedly.

Approach:
  POST /theater-gen/assets {story, saved_id?}  -> async job as-xxxx
     (1) generate backgrounds per scene (location/time/weather/mood/scene name), reusing existing ones;
     (2) generate a CG for each line with cg, reusing existing ones;
     (3) write results back: node bg_url, line cg.url (written straight into the saved file when saved_id is given).
  M50: a story is "fully prepared before anyone sees it" -- besides backgrounds and CGs, also prepare:
     (4) CG expression variants (expressions she shows while this CG is on screen, same image with a different face);
     (5) music (BGM) for each scene;
     (6) voice for every one of her lines (disk cache, hit directly at showtime).
     want: ['bg','cg','variant','bgm','voice'] can request a subset; progress is reported per category (by_type).
  GET  /theater-gen/assets/<id>  -> {state, done, total, items[...], story (story with URLs written back)}
Processed serially on the server (one image at a time, to avoid saturating the image API and text model together); already-generated items hit the cache.
"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid

import gen_scene_media as GSM


def node_desc(n):
    parts = []
    for k, lab in (('setting', '地点'), ('time', '时间'), ('weather', '天气'), ('mood', '氛围'), ('title', '场景名')):
        if n.get(k):
            parts.append('%s：%s' % (lab, n[k]))
    return '；'.join(parts)


def node_scene(n):
    return '，'.join(x for x in (n.get('setting'), n.get('time'), n.get('weather'), n.get('mood')) if x)


def fill_names(t, names):
    return str(t or '').replace('{heroine}', names.get('heroine') or '她').replace('{player}', names.get('player') or '我')


class StoryAssetsMixin(object):
    """Mixin for GenService: depends on SceneMediaMixin / SceneCGMixin's _media_state / _media_run / _cg_run / _media_save_index."""

    def _assets_state(self):
        st = getattr(self, '_assets_st', None)
        if st is None:
            st = self._assets_st = {'jobs': {}, 'lock': threading.Lock(), 'run': threading.Lock()}
        return st

    def assets_start(self, payload):
        payload = payload or {}
        story = payload.get('story')
        if not isinstance(story, dict) or not story.get('nodes'):
            return 400, {'ok': False, 'reason': 'story_required'}
        if not self.allow_model_calls or self.fake_model:
            return 403, {'ok': False, 'reason': 'model_calls_disabled'}
        nodes = story['nodes'] if isinstance(story['nodes'], list) else \
            [dict(v, id=k) for k, v in story['nodes'].items()]
        an = self.authoring_names() if hasattr(self, 'authoring_names') else {}
        names = {'heroine': an.get('catgirl_name') or '', 'player': an.get('player_name') or ''}
        want = set(payload.get('want') or ['bg', 'cg', 'variant', 'bgm', 'voice'])
        # M52：素材来源——图片「自己上传」时不画，配乐「自己上传 / 不要」时不作曲；语音只要主程序配了本机 TTS
        if hasattr(self, 'source_allows'):
            if not self.source_allows('image'):
                want -= {'bg', 'cg', 'variant'}
            if not self.source_allows('music'):
                want.discard('bgm')
        if hasattr(self, '_tts_endpoint') and not self._tts_endpoint():
            want.discard('voice')
        items = []
        seen, seen_bgm = set(), set()
        for n in nodes:
            d = node_desc(n)
            if 'bg' in want and d and d not in seen and not n.get('bg_url'):
                seen.add(d)
                items.append({'type': 'bg', 'node': n.get('id'), 'text': d, 'lines': len(n.get('beats') or []),
                              'label': '背景·' + (n.get('title') or n.get('setting') or n.get('id') or '')})
            if 'bgm' in want and d and d not in seen_bgm:
                seen_bgm.add(d)
                items.append({'type': 'bgm', 'node': n.get('id'), 'text': d, 'lines': len(n.get('beats') or []),
                              'label': '配乐·' + (n.get('title') or n.get('setting') or n.get('id') or '')})
            beats = n.get('beats') or []
            for bi, b in enumerate(beats):
                cg = b.get('cg') if isinstance(b, dict) else None
                if not cg or 'cg' not in want:
                    continue
                # 差分：这张整幅图停留的几句里她出现的表情（第一句的表情就是原图，不用再画）
                emos = []
                if 'variant' in want and cg.get('kind') in ('event', 'memory', 'ending'):
                    for x in beats[bi:bi + int(cg.get('hold') or 2)]:
                        e = isinstance(x, dict) and x.get('who') == 'heroine' and x.get('emotion')
                        if e and e not in emos:
                            emos.append(e)
                    emos = [e for e in emos[1:] if e in GSM.CG_EMOTION][:3]
                if cg.get('url'):
                    for e in emos:
                        items.append({'type': 'variant', 'node': n.get('id'), 'beat': bi, 'base': cg['url'], 'emotion': e,
                                      'label': '差分·' + e})
                    continue
                items.append({'type': 'cg', 'node': n.get('id'), 'beat': bi, 'kind': cg.get('kind'),
                              'heroine': names.get('heroine') or '',
                              'scene': node_scene(n), 'line': fill_names(b.get('text'), names),
                              'show': fill_names(cg.get('show'), names), 'because': fill_names(cg.get('because'), names),
                              'before': [fill_names(x.get('text'), names) for x in beats[max(0, bi - 2):bi] if isinstance(x, dict)],
                              'label': '插图·' + fill_names(cg.get('show'), names)[:16], 'emotions': emos})
        if 'voice' in want:
            try:
                from gen_saved import heroine_lines
                for t in heroine_lines(story, names.get('heroine') or '', names.get('player') or ''):
                    items.append({'type': 'voice', 'text': t, 'label': '语音·' + t[:12]})
            except Exception:  # noqa: BLE001
                pass
        st0 = self._assets_state()
        with st0['lock']:
            cur = [j for j in st0['jobs'].values() if j.get('state') in ('queued', 'running')]
        if cur:   # M55：一部一部来——上一部的素材没备完，不再排第二部
            return 409, {'ok': False, 'reason': 'assets_busy', 'id': cur[0]['id']}
        aid = 'as-' + uuid.uuid4().hex[:10]
        job = {'id': aid, 'state': 'queued', 'done': 0, 'failed': 0, 'total': len(items), 'items': items,
               'story': json.loads(json.dumps(story)), 'saved_id': payload.get('saved_id'), 'created': time.time()}
        with self._assets_state()['lock']:
            self._assets_state()['jobs'][aid] = job
        threading.Thread(target=self._assets_run, args=(job,), daemon=True).start()
        return 202, {'ok': True, 'id': aid, 'total': len(items)}

    def assets_status(self, aid):
        job = self._assets_state()['jobs'].get(aid)
        if not job:
            return 404, {'ok': False, 'reason': 'not_found'}
        by = {}
        for it in job['items']:
            b = by.setdefault(it['type'], {'total': 0, 'done': 0, 'failed': 0})
            b['total'] += 1
            if it.get('state') == 'done':
                b['done'] += 1
            elif it.get('state') == 'failed':
                b['failed'] += 1
        cur = next((it.get('label') for it in job['items'] if it.get('state') == 'running'), None)
        return 200, {'ok': True, 'id': aid, 'state': job['state'], 'done': job['done'], 'failed': job['failed'],
                     'total': job['total'], 'by_type': by, 'current': cur,
                     'items': [{k: it.get(k) for k in ('type', 'node', 'beat', 'label', 'state', 'url', 'error', 'quality')}
                               for it in job['items']],
                     'story': job['story'] if job['state'] == 'done' else None}

    # ---------------------------------------------------------------- 执行
    def _assets_run(self, job):
        st = self._assets_state()
        with st['run']:           # 一次只跑一部剧，图像接口一张一张来
            job['state'] = 'running'
            # 语音走本机 TTS、图走图像接口，两边互不等：语音另起一条线并行合成
            voice = [it for it in job['items'] if it['type'] == 'voice']
            vt = threading.Thread(target=self._assets_items, args=(job, voice), daemon=True)
            vt.start()
            i = 0
            while i < len(job['items']):   # 插图画好后会往后追加差分，所以用下标走
                it = job['items'][i]
                i += 1
                if it['type'] != 'voice':
                    self._assets_items(job, [it])
            vt.join()
            job['state'] = 'done'
            self._assets_save(job)
            self.log('assets %s: %d/%d ok' % (job['id'], job['done'], job['total']))

    def _assets_items(self, job, items):
        for it in items:
            it['state'] = 'running'
            try:
                if it['type'] == 'voice':
                    url, q = self._asset_voice(it)
                elif it['type'] == 'bgm':
                    url, q = self._asset_bgm(it)
                elif it['type'] == 'variant':
                    url, q = self._asset_variant(it)
                else:
                    url, q = (self._asset_bg(it) if it['type'] == 'bg' else self._asset_cg(it))
                it['url'], it['quality'] = url, q
                it['state'] = 'done' if url else 'failed'
                if not url:
                    it['error'] = it.get('error') or 'no_image'
            except Exception as e:  # noqa: BLE001
                it['state'] = 'failed'
                it['error'] = str(e)[:160]
            with self._assets_state()['lock']:   # 语音线和图像线都在记数、写回
                job['done' if it['state'] == 'done' else 'failed'] += 1
                self._assets_writeback(job, it)
            # 插图刚画好：把它的表情差分排进后面（同一张图换脸）
            if it['type'] == 'cg' and it.get('url') and it.get('emotions'):
                for e in it['emotions']:
                    job['items'].append({'type': 'variant', 'node': it['node'], 'beat': it['beat'], 'base': it['url'],
                                         'emotion': e, 'label': '差分·' + e})
                    job['total'] += 1

    def _asset_bg(self, it):
        """Reuse scene media caching and generation (the same description is generated only once)."""
        key = GSM.norm_key(it['text'])
        ms = self._media_state()
        cached = ms['index'].get(key) or {}
        if (cached.get('bg') or {}).get('url'):
            return cached['bg']['url'], cached['bg'].get('quality')
        code, res = self.media_start({'text': it['text'], 'lines': it.get('lines'), 'want': ['bg'], 'force': True})   # 上面已查过缓存；force 跳过「失败 10 分钟内不重试」
        if res.get('cached'):
            return ((res.get('result') or {}).get('bg') or {}).get('url'), None
        mj = ms['jobs'].get(res.get('media_id'))
        return self._asset_wait(mj, 'bg', it)

    def _asset_cg(self, it):
        code, res = self.cg_start({'heroine': it.get('heroine') or '', 'scene': it['scene'], 'before': it['before'], 'line': it['line'],
                                   'cg': {'kind': it['kind'], 'show': it['show'], 'because': it['because']}})
        if code >= 400:
            it['error'] = res.get('reason')
            return None, None
        if res.get('cached'):
            r = res.get('result') or {}
            return (r.get('cg') or {}).get('url'), r.get('quality')
        mj = self._media_state()['jobs'].get(res.get('media_id'))
        return self._asset_wait(mj, 'cg', it)

    def _asset_voice(self, it):
        code, meta, _a = self.tts({'text': it['text']})
        if code != 200:
            it['error'] = (meta or {}).get('reason') or 'tts_%s' % code
            return None, None
        return 'tts', None

    def _asset_bgm(self, it):
        key = GSM.norm_key(it['text'])
        ms = self._media_state()
        cached = ms['index'].get(key) or {}
        if (cached.get('bgm') or {}).get('url'):
            return cached['bgm']['url'], None
        code, res = self.media_start({'text': it['text'], 'lines': it.get('lines'), 'want': ['bgm']})
        if code >= 400:
            it['error'] = res.get('reason')
            return None, None
        if res.get('cached'):
            return ((res.get('result') or {}).get('bgm') or {}).get('url'), None
        return self._asset_wait(ms['jobs'].get(res.get('media_id')), 'bgm', it, limit=900)

    def _asset_variant(self, it):
        code, res = self.cg_variant_start({'url': it['base'], 'emotion': it['emotion']})
        if code >= 400:
            it['error'] = res.get('reason')
            return None, None
        if res.get('cached'):
            return res.get('url'), None
        return self._asset_wait(self._media_state()['jobs'].get(res.get('media_id')), 'cg', it)

    @staticmethod
    def _asset_wait(mj, field, it, limit=420):
        if not mj:
            return None, None
        t0 = time.time()
        while mj['state'] not in ('done', 'failed') and time.time() - t0 < limit:
            time.sleep(1.5)
        r = mj.get('result') or {}
        url = (r.get(field) or {}).get('url')
        if not url:
            it['error'] = mj.get('error') or (r.get(field) or {}).get('error') or 'timeout'
        return url, r.get('quality') or (r.get(field) or {}).get('quality')

    # ---------------------------------------------------------------- 写回剧本
    def _assets_writeback(self, job, it):
        if not it.get('url'):
            return
        nodes = job['story']['nodes']
        seq = nodes if isinstance(nodes, list) else [dict(v, id=k) for k, v in nodes.items()]
        if it['type'] in ('voice', 'bgm', 'variant'):
            return   # 语音进磁盘缓存、配乐 / 差分进素材索引，开演时按描述 / 原图直接找到
        for n in seq:
            if it['type'] == 'bg' and node_desc(n) == it['text'] and not n.get('bg_url'):
                n['bg_url'] = it['url']
            if it['type'] == 'cg' and n.get('id') == it['node']:
                b = (n.get('beats') or [])[it['beat']]
                if isinstance(b, dict) and b.get('cg'):
                    b['cg']['url'] = it['url']

    def _assets_save(self, job):
        sid = job.get('saved_id')
        if not sid or not hasattr(self, 'saved_get'):
            return
        code, rec = self.saved_get(sid)
        if code != 200:
            return
        try:
            from gen_saved import SAVE_DIR
            rec.pop('ok', None)
            rec['story'] = job['story']
            rec['assets'] = {'done': job['done'], 'failed': job['failed'], 'total': job['total'],
                             'at': time.strftime('%Y-%m-%d %H:%M:%S')}
            p = os.path.join(SAVE_DIR, sid + '.json')
            with open(p + '.tmp', 'w', encoding='utf-8') as f:
                json.dump(rec, f, ensure_ascii=False)
            os.replace(p + '.tmp', p)
        except Exception as e:  # noqa: BLE001
            self.log('assets save failed: %s' % e)
