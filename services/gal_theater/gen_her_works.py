# -*- coding: utf-8 -*-
"""GAL theater: stories she writes herself (M54)

Two features, both only with the user's consent:
  (1) Holiday / birthday gifts  Once the user agrees, a few days before a holiday (from the main app's holiday table: Spring Festival, Mid-Autumn, Valentine's Day, Christmas...) or his birthday,
                      she writes a GAL on her own while the backend is idle (script + all assets ready) and keeps it hidden; it only appears in "My Stories" on the day,
                      and she mentions it in chat. If not yet asked, within two weeks of a holiday / birthday she first asks once in chat whether she may do this.
  (2) Memory GAL      Once the user turns it on, roughly every 7 days she picks the memory she finds most worth staging and turns it into a GAL; it appears as soon as it is done and she tells him.

"Backend idle" = the user is not generating a story, no asset job is running, enough commit memory is free, and the CPU is not busy; with only 1 day left she stops waiting and writes whenever possible.
State lives in DATA/her_works.json; her stories are in the saved list with source='her' and a gift field (kind / occasion / date / deliver_on / delivered).

  GET  /theater-gen/her              settings + upcoming dates + what she is currently writing
  POST /theater-gen/her {occasions?, birthday?, memory_gal?, answer?}
  POST /theater-gen/her/run {kind: memory|occasion, occasion?, date?}   write one right now (testing / user clicks "write one now")
"""
from __future__ import annotations

import ctypes
import datetime as dt
import json
import os
import re
import threading
import time
import urllib.request

import gal_paths

STATE_FILE = os.path.join(gal_paths.DATA, 'her_works.json')
LEAD_DAYS = 3          # 提前几天开始写
ASK_WITHIN = 14        # 离日子多近时去问
MEMORY_EVERY = 7       # 记忆 GAL 间隔（天）
DELIVER_HOUR = 8       # 当天几点以后交给他
TICK = 300             # 调度间隔（秒）
_lock = threading.RLock()

# 节日表（离线，不依赖网络）：固定日期的 + 农历的（公历日期按年列到 2030；元宵 = 春节 + 14 天）
FIXED = [((1, 1), '元旦'), ((2, 14), '情人节'), ((3, 14), '白色情人节'), ((5, 20), '520'),
         ((10, 31), '万圣节'), ((12, 24), '平安夜'), ((12, 25), '圣诞节'), ((12, 31), '跨年夜')]
LUNAR = {   # 春节, 端午, 七夕, 中秋
    2026: ('2026-02-17', '2026-06-19', '2026-08-19', '2026-09-25'),
    2027: ('2027-02-06', '2027-06-09', '2027-08-08', '2027-09-15'),
    2028: ('2028-01-26', '2028-05-28', '2028-08-26', '2028-10-03'),
    2029: ('2029-02-13', '2029-06-16', '2029-08-16', '2029-09-22'),
    2030: ('2030-02-03', '2030-06-05', '2030-08-05', '2030-09-12'),
}


def festivals(year):
    out = []
    for (m, d), name in FIXED:
        out.append((dt.date(year, m, d), name))
    if year in LUNAR:
        sf, db, qx, ma = (dt.date.fromisoformat(x) for x in LUNAR[year])
        out += [(sf - dt.timedelta(days=1), '除夕'), (sf, '春节'), (sf + dt.timedelta(days=14), '元宵节'),
                (db, '端午节'), (qx, '七夕'), (ma, '中秋节')]
    return out


def _today():
    return dt.date.today()


def _load():
    try:
        with open(STATE_FILE, 'r', encoding='utf-8') as f:
            d = json.load(f) or {}
    except Exception:
        d = {}
    d.setdefault('occasions', {'enabled': False, 'asked': False, 'answered': False})
    d.setdefault('birthday', None)              # 'MM-DD'
    d.setdefault('memory_gal', {'enabled': False, 'last_at': None})
    d.setdefault('done', {})                    # 'birthday:2026-12-05' → saved_id
    d.setdefault('used_memories', [])           # 演过的记忆（文本哈希），不重复演
    d.setdefault('log', [])
    return d


def _save(d):
    with _lock:
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        d['log'] = d.get('log', [])[-40:]
        tmp = STATE_FILE + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        os.replace(tmp, STATE_FILE)


def _note(d, text):
    d.setdefault('log', []).append({'at': time.strftime('%Y-%m-%d %H:%M'), 'text': text})


def _cpu_busy(sample=1.0):
    """System CPU usage (0-1); returns 0 if unavailable."""
    try:
        class FT(ctypes.Structure):
            _fields_ = [('lo', ctypes.c_ulong), ('hi', ctypes.c_ulong)]

        def snap():
            i, k, u = FT(), FT(), FT()
            ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(i), ctypes.byref(k), ctypes.byref(u))
            f = lambda x: (x.hi << 32) | x.lo
            return f(i), f(k), f(u)
        a = snap()
        time.sleep(sample)
        b = snap()
        idle, total = b[0] - a[0], (b[1] - a[1]) + (b[2] - a[2])
        return max(0.0, 1.0 - idle / total) if total else 0.0
    except Exception:
        return 0.0


class HerWorksMixin(object):
    """Mixin for GenService: depends on story / saved_put / assets_start / assets_status / _commit_free_gb / authoring_names."""

    # ---------------------------------------------------------------- 日子
    def _host_post(self, path, body):
        base = os.environ.get('NEKO_GAL_UPSTREAM') or getattr(self, 'upstream', '') or 'http://127.0.0.1:48911'
        req = urllib.request.Request(base.rstrip('/') + path, data=json.dumps(body).encode('utf-8'), method='POST',
                                     headers={'Content-Type': 'application/json', 'User-Agent': 'NEKO-Theater/1.0',
                                              'X-Gal-Host-Token': os.environ.get('NEKO_GAL_HOST_TOKEN', '')})
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode('utf-8'))

    def her_upcoming(self, d=None, days=40):
        """Dates within the next `days` days: [{key, kind, name, date, days}] (sorted by date)"""
        d = d or _load()
        today = _today()
        out = []
        for day, name in festivals(today.year) + festivals(today.year + 1):
            if 0 <= (day - today).days <= days:
                out.append({'key': 'festival:%s:%s' % (name, day.isoformat()), 'kind': 'festival', 'name': name,
                            'date': day.isoformat(), 'days': (day - today).days})
        bd = d.get('birthday')
        if bd and re.fullmatch(r'\d{2}-\d{2}', bd):
            m, dd = int(bd[:2]), int(bd[3:])
            for y in (today.year, today.year + 1):
                try:
                    day = dt.date(y, m, dd)
                except ValueError:
                    day = dt.date(y, 3, 1) if (m, dd) == (2, 29) else None
                if day and 0 <= (day - today).days <= days:
                    out.append({'key': 'birthday:%s' % day.isoformat(), 'kind': 'birthday', 'name': '生日',
                                'date': day.isoformat(), 'days': (day - today).days})
                    break
        out.sort(key=lambda x: x['date'])
        return out

    # ---------------------------------------------------------------- 接口
    def her_get(self):
        d = _load()
        jobs = getattr(self, '_her_job', None)
        return 200, {'ok': True, 'occasions': d['occasions'], 'birthday': d['birthday'], 'memory_gal': d['memory_gal'],
                     'upcoming': self.her_upcoming(d)[:8], 'working': jobs, 'log': d['log'][-8:],
                     'next_memory': self._next_memory_at(d)}

    def her_put(self, payload):
        payload = payload or {}
        d = _load()
        if 'answer' in payload:          # 用户回答了「能不能在节日 / 生日给你写」
            d['occasions'].update({'enabled': bool(payload['answer']), 'asked': True, 'answered': True})
            _note(d, '他%s了节日 / 生日剧本' % ('同意' if payload['answer'] else '暂时没同意'))
        if 'occasions' in payload:
            d['occasions'].update({'enabled': bool(payload['occasions']), 'asked': True, 'answered': True})
        if 'birthday' in payload:
            bd = str(payload['birthday'] or '').strip()
            if bd and not re.fullmatch(r'(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])', bd):
                return 400, {'ok': False, 'reason': 'bad_birthday'}
            d['birthday'] = bd or None
        if 'memory_gal' in payload:
            on = bool(payload['memory_gal'])
            if on and not d['memory_gal'].get('enabled'):
                # 刚打开：一天后写第一部（不是立刻，给她「挑一段」的时间，也避开用户正忙）
                d['memory_gal']['last_at'] = (dt.datetime.now() - dt.timedelta(days=MEMORY_EVERY - 1)).isoformat(timespec='minutes')
            d['memory_gal']['enabled'] = on
        _save(d)
        return self.her_get()

    def her_run(self, payload):
        """Write one right now (no waiting for idle or for the date). For kind=occasion the delivery date is `date` (default today)."""
        payload = payload or {}
        kind = payload.get('kind')
        if kind not in ('memory', 'occasion'):
            return 400, {'ok': False, 'reason': 'bad_kind'}
        if getattr(self, '_her_job', None):
            return 409, {'ok': False, 'reason': 'busy', 'working': self._her_job}
        if not self._her_idle(strict=False):   # M55：用户在生成 / 有素材任务在跑，不叠着来
            return 409, {'ok': False, 'reason': 'busy_user'}
        if kind == 'memory':
            threading.Thread(target=self._her_write_memory, args=(_load(),), daemon=True).start()
        else:
            day = str(payload.get('date') or _today().isoformat())
            name = str(payload.get('occasion') or '今天')[:20]
            occ = {'key': 'manual:%s:%s' % (name, day), 'kind': 'birthday' if name == '生日' else 'festival',
                   'name': name, 'date': day, 'days': 0}
            threading.Thread(target=self._her_write_occasion, args=(_load(), occ), daemon=True).start()
        return 202, {'ok': True}

    # ---------------------------------------------------------------- 调度
    def her_start(self):
        if getattr(self, '_her_thread', None):
            return
        self._her_job = None

        def loop():
            time.sleep(120)
            while True:
                try:
                    self._her_tick()
                except Exception as e:  # noqa: BLE001
                    self.log('her tick failed: %s' % e)
                time.sleep(TICK)
        self._her_thread = threading.Thread(target=loop, daemon=True)
        self._her_thread.start()

    def _her_idle(self, strict=True):
        if not self.allow_model_calls or self.fake_model or getattr(self, '_her_job', None):
            return False
        if any(j.get('state') == 'running' for j in (self.__dict__.get('_story_jobs') or {}).values()):
            return False
        ast = getattr(self, '_assets_st', None)
        if ast and any(j.get('state') in ('queued', 'running') for j in ast['jobs'].values()):
            return False
        if not strict:
            return True
        try:
            if self._commit_free_gb() < 8:
                return False
        except Exception:
            pass
        return _cpu_busy() < 0.5

    def _next_memory_at(self, d):
        mg = d['memory_gal']
        if not mg.get('enabled'):
            return None
        try:
            last = dt.datetime.fromisoformat(mg['last_at']) if mg.get('last_at') else None
        except Exception:
            last = None
        return ((last or dt.datetime.now()) + dt.timedelta(days=MEMORY_EVERY)).isoformat(timespec='minutes')

    def _her_tick(self):
        d = _load()
        now = dt.datetime.now()
        # ① 到日子的礼物：交给他
        self._her_deliver(d, now)
        ups = self.her_upcoming(d)
        oc = d['occasions']
        # ② 还没问过：离某个日子两周内，在聊天里问一次
        if not oc.get('asked') and any(u['days'] <= ASK_WITHIN for u in ups):
            u = [u for u in ups if u['days'] <= ASK_WITHIN][0]
            if self._her_say(
                    '（小剧场：再过 %d 天就是%s了。你想在%s这样的节日、还有他的生日的时候，自己写一部小剧场送给他当礼物——'
                    '先问问他愿不愿意，告诉他同意的话去「小剧场 → 我的剧本」点一下「好呀」就行，生日也可以在那里告诉你。'
                    '用你自己的语气，简短一点。）' % (u['days'], u['name'], u['name'])):
                oc['asked'] = True
                _note(d, '在聊天里问了他能不能在节日 / 生日写剧本')
                _save(d)
        # ③ 节日 / 生日：提前几天趁空写
        if oc.get('enabled'):
            for u in ups:
                if u['days'] > LEAD_DAYS or u['key'] in d['done']:
                    continue
                if self._her_idle(strict=u['days'] > 1):
                    self._her_write_occasion(d, u)
                return
        # ④ 记忆 GAL：满 7 天、空闲就写
        nxt = self._next_memory_at(d)
        if nxt and now >= dt.datetime.fromisoformat(nxt) and self._her_idle():
            self._her_write_memory(d)

    def _her_deliver(self, d, now):
        if not hasattr(self, 'saved_get'):
            return
        from gen_saved import SAVE_DIR
        if not os.path.isdir(SAVE_DIR):
            return
        for fn in os.listdir(SAVE_DIR):
            if not fn.endswith('.json'):
                continue
            p = os.path.join(SAVE_DIR, fn)
            try:
                with open(p, 'r', encoding='utf-8') as f:
                    rec = json.load(f)
            except Exception:
                continue
            g = rec.get('gift')
            if not g or g.get('delivered'):
                continue
            if not g.get('ready'):
                # 素材还没备齐（写到一半服务重启了）：接着备，备好了下一轮再交
                if not getattr(self, '_her_job', None) and self._her_idle(strict=False):
                    threading.Thread(target=self._her_resume, args=(rec['id'], g), daemon=True).start()
                continue
            try:
                day = dt.date.fromisoformat(g.get('deliver_on') or '')
            except Exception:
                day = _today()
            if _today() < day or (_today() == day and now.hour < DELIVER_HOUR and g.get('kind') != 'memory'):
                continue
            g['delivered'] = True
            g['delivered_at'] = now.isoformat(timespec='minutes')
            with open(p + '.tmp', 'w', encoding='utf-8') as f:
                json.dump(rec, f, ensure_ascii=False)
            os.replace(p + '.tmp', p)
            title = rec.get('title') or ''
            if g.get('kind') == 'memory':
                hint = ('（小剧场：你把你们的一段回忆「%s」写成了一部小剧场《%s》，已经放进「小剧场 → 我的剧本」了。'
                        '告诉他一声，可以说说你为什么挑了这段。用你自己的语气，简短。）' % (g.get('memory', '')[:40], title))
            else:
                hint = ('（小剧场：今天是%s。你偷偷给他写了一部小剧场《%s》当礼物，现在放进「小剧场 → 我的剧本」了。'
                        '跟他说%s快乐，告诉他去看。用你自己的语气，简短。）' % (g.get('occasion'), title, g.get('occasion')))
            self._her_say(hint)
            _note(d, '把《%s》交给了他' % title)
            _save(d)

    def _her_say(self, hint):
        """Have her speak in chat herself (via the main app's proactive message channel, respond mode: we only give a hint, she says it in her own words)."""
        try:
            r = self._host_post('/gal-host/say', {'text': hint})
            return bool(r.get('ok'))
        except Exception as e:  # noqa: BLE001
            self.log('her say failed: %s' % type(e).__name__)
            return False

    # ---------------------------------------------------------------- 写
    def _her_pipeline(self, text, title_hint, gift):
        """One-line prompt -> script -> save -> all assets ready (same path as user generation). Returns saved_id or None."""
        code, res = self.story({'text': text, 'use_ai': True, 'length': 'short', 'use_memory': True, 'talk': True})
        if code != 200 or res.get('source') != 'ai':
            raise RuntimeError('story_failed:%s' % (res.get('fallback_reason') or res.get('reason')))
        story = res['story']
        self._her_job['stage'] = 'assets'
        code, sv = self.saved_put({'story': story, 'title': story.get('title') or title_hint, 'source': 'her',
                                   'note': gift.get('note', '')})
        if code != 200:
            raise RuntimeError('save_failed:%s' % sv.get('reason'))
        sid = sv['id']
        gift = dict(gift, ready=False)
        self._her_mark(sid, gift)          # 先标成礼物：素材没备齐 / 没到日子都不出现在列表里
        self._her_assets(sid, story)
        self._her_mark(sid, dict(gift, ready=True))
        return sid

    def _her_assets(self, sid, story):
        """Prepare all assets for this story (same path as user generation) and wait until done."""
        code, a = self.assets_start({'story': story, 'saved_id': sid})
        if code < 300 and a.get('id'):
            t0 = time.time()
            while time.time() - t0 < 4 * 3600:
                c2, s2 = self.assets_status(a['id'])
                if c2 != 200:
                    raise RuntimeError('assets_lost')
                if s2.get('state') == 'done':
                    break
                if self._her_job is not None:
                    self._her_job['progress'] = '%d/%d' % (s2.get('done', 0) + s2.get('failed', 0), s2.get('total', 0))
                time.sleep(10)

    def _her_resume(self, sid, g):
        if getattr(self, '_her_job', None):
            return
        self._her_job = {'kind': g.get('kind'), 'occasion': g.get('occasion'), 'stage': 'assets', 'resume': True,
                         'started': time.strftime('%Y-%m-%d %H:%M')}
        try:
            code, rec = self.saved_get(sid)
            if code != 200:
                return
            self._her_assets(sid, rec.get('story') or {})
            self._her_mark(sid, dict(rec.get('gift') or g, ready=True))
            d = _load()
            _note(d, '接着把《%s》的画面和声音备齐了' % (rec.get('title') or ''))
            _save(d)
        except Exception as e:  # noqa: BLE001
            self.log('her resume failed: %s' % e)
        finally:
            self._her_job = None

    def _her_mark(self, sid, gift):
        from gen_saved import SAVE_DIR
        p = os.path.join(SAVE_DIR, sid + '.json')
        with _lock:
            with open(p, 'r', encoding='utf-8') as f:
                rec = json.load(f)
            rec['gift'] = dict(rec.get('gift') or {}, **gift)
            rec['source'] = 'her'
            with open(p + '.tmp', 'w', encoding='utf-8') as f:
                json.dump(rec, f, ensure_ascii=False)
            os.replace(p + '.tmp', p)

    def _her_write_occasion(self, d, u):
        names = self.authoring_names()
        her, him = names.get('catgirl_name') or '她', names.get('player_name') or '你'
        self._her_job = {'kind': u['kind'], 'occasion': u['name'], 'date': u['date'], 'stage': 'story',
                         'started': time.strftime('%Y-%m-%d %H:%M')}
        try:
            if u['kind'] == 'birthday':
                text = ('%s过生日这天，%s偷偷准备了一个惊喜。故事写他们俩一起过这个生日：她怎么准备、怎么把礼物交给他、'
                        '想对他说的心里话，要用上他们之间真实的回忆。' % (him, her))
            else:
                text = ('%s这天，%s和%s一起过%s。写这个节日里两个人的一段故事：节日的气氛和习俗、她想和他一起做的事、'
                        '藏在心里的话，要用上他们之间真实的回忆。' % (u['name'], her, him, u['name']))
            gift = {'kind': u['kind'], 'occasion': u['name'], 'date': u['date'], 'deliver_on': u['date'], 'delivered': False,
                    'note': '%s快乐' % u['name']}
            sid = self._her_pipeline(text, '%s的礼物' % u['name'], gift)
            d = _load()
            d['done'][u['key']] = sid
            _note(d, '写好了%s的剧本（%s 交给他）' % (u['name'], u['date']))
            _save(d)
            self._her_deliver(_load(), dt.datetime.now())
        except Exception as e:  # noqa: BLE001
            d = _load()
            _note(d, '%s的剧本没写成：%s' % (u['name'], str(e)[:80]))
            _save(d)
        finally:
            self._her_job = None

    def _her_pick_memory(self, d):
        """Pick the memory she finds most worth staging: pre-filter by importance / relevance to him, then let the model pick one and write it as a one-line plot."""
        import hashlib
        import gen_memory
        name = gen_memory.read_current_catgirl(self.root)
        cdir = gen_memory.memory_dir(self.root, name)
        facts = [f for f in gen_memory.load_facts(cdir, limit=600)
                 if f.get('entity') in ('master', 'relationship') and (f.get('importance') or 0) >= 6]
        persona = gen_memory.load_persona_sections(cdir)
        pool = facts + persona.get('relationship', [])
        used = set(d.get('used_memories') or [])
        pool = [f for f in pool if hashlib.sha1(f['text'].encode('utf-8')).hexdigest()[:12] not in used]
        pool.sort(key=lambda f: -(f.get('importance') or 0))
        pool = pool[:40]
        if not pool:
            raise RuntimeError('no_memory')
        names = self.authoring_names()
        sys_p = ('你是%s。下面是你记得的、和%s有关的事。挑一段你最想把它演成一部小剧场的回忆——'
                 '要有画面、有情绪、能演成两个人的一段故事（不要挑纯设定、喜好清单这类）。'
                 '只输出 JSON：{"index": 序号, "why": "你为什么挑这段（一句话，用你的口吻）", '
                 '"seed": "把这段回忆写成一句话的剧情梗概（谁、在哪、发生了什么）"}' % (names['catgirl_name'], names['player_name']))
        user_p = '\n'.join('%d. %s' % (i, f['text'][:120]) for i, f in enumerate(pool))
        out = self._json_call(sys_p, user_p, 'her_pick', 600)
        i = int(out.get('index', 0))
        pick = pool[i if 0 <= i < len(pool) else 0]
        return pick, str(out.get('seed') or pick['text'])[:300], str(out.get('why') or '')[:120], \
            hashlib.sha1(pick['text'].encode('utf-8')).hexdigest()[:12]

    def _her_write_memory(self, d):
        self._her_job = {'kind': 'memory', 'stage': 'pick', 'started': time.strftime('%Y-%m-%d %H:%M')}
        try:
            pick, seed, why, h = self._her_pick_memory(d)
            self._her_job.update({'stage': 'story', 'memory': pick['text'][:60]})
            text = '这是一段真实发生过的回忆：%s。把它演成一部小剧场，忠于这段回忆，补上当时的画面、对话和心情。' % seed
            gift = {'kind': 'memory', 'occasion': '记忆', 'date': _today().isoformat(), 'deliver_on': _today().isoformat(),
                    'delivered': False, 'memory': pick['text'][:200], 'why': why, 'note': why}
            sid = self._her_pipeline(text, '记忆', gift)
            d = _load()
            d['used_memories'] = (d.get('used_memories') or [])[-200:] + [h]
            d['memory_gal']['last_at'] = dt.datetime.now().isoformat(timespec='minutes')
            d['done']['memory:%s' % _today().isoformat()] = sid
            _note(d, '把一段回忆写成了记忆 GAL')
            _save(d)
            self._her_deliver(_load(), dt.datetime.now())
        except Exception as e:  # noqa: BLE001
            d = _load()
            # 失败也算这一周用过了，别每 5 分钟重试一次把额度烧光；一天后再试
            d['memory_gal']['last_at'] = (dt.datetime.now() - dt.timedelta(days=MEMORY_EVERY - 1)).isoformat(timespec='minutes')
            _note(d, '记忆 GAL 没写成：%s' % str(e)[:80])
            _save(d)
        finally:
            self._her_job = None
