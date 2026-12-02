# -*- coding: utf-8 -*-
"""M10 scene asset generation: one sentence -> background image + BGM.

Flow (once per scene):
  (1) Scene description (one sentence, or setting/time/weather/mood from the script)
     -> the text model (conversation slot) writes a JSON scene card:
        bg.prompt    English prompt for the image model (environment only, no characters)
        bgm.*        BGM description (mood / mode / BPM / instruments / energy curve / duration)
  (2) Background: the image model configured in the main app (imageModelProvider, OpenAI Images protocol);
          read 48911 /api/config/core_api for the config (key kept in memory only) -> POST {url}/images/generations
  (3) BGM: the ACE-Step worker bundled with the singing plugin (instrumental), local GPU, about 25 seconds
  (4) Saved under static/vn/assets/gen/; the frontend references /static/vn/assets/gen/<name>.<ext> directly
  (5) Cache: the same description (hashed after normalization) is never rendered / composed twice

Async jobs: POST returns media_id; the frontend polls GET /theater-gen/media/<id>.
A failure at any step does not break the show: the frontend falls back to the original classroom image / two old BGM tracks.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import threading
import time
import ctypes
import urllib.error
import urllib.request
import uuid

import gen_image_quality as IQ   # M22：统一画风 / 质检 / 角色参考

import gal_paths


def _as_bool(value, default=False):
    """Same reading of a config flag as the main app (utils/config_manager/_shared.py)."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ('true', '1', 'yes', 'on'):
            return True
        if lowered in ('false', '0', 'no', 'off', ''):
            return False
    return default  # M45
DEMO_ENV = gal_paths.HOME
GEN_DIR = gal_paths.GEN_IMG
GEN_URL = '/static/vn/assets/gen/'

# M31 插图差分：只改表情，其他一律不动
CG_EMOTION = {
    'happy': 'a bright happy smile, eyes curved, cheerful',
    'laugh': 'laughing with mouth open, eyes squeezed shut with joy',
    'shy': 'shy and blushing deeply, eyes looking down and away, small embarrassed smile',
    'embarrassed': 'flustered embarrassed blush, sweat drop, wavy mouth',
    'flustered': 'flustered, wide eyes, heavy blush, mouth slightly open',
    'surprised': 'surprised, eyes wide open, mouth in a small round o',
    'sad': 'sad, eyebrows drawn up, eyes downcast, lips pressed together',
    'tearful': 'teary eyes with tears welling up and one tear on the cheek, trembling lips',
    'tender': 'gentle tender soft smile, warm half-closed eyes',
    'pout': 'pouting with puffed cheeks, slightly annoyed frown',
    'angry': 'angry frown, furrowed brows, puffed cheeks',
    'afraid': 'scared, eyebrows raised, eyes wide and trembling, small open mouth',
    'determined': 'determined serious look, firm eyes, mouth set',
    'sparkle': 'excited sparkling eyes, open happy smile',
    'lonely': 'lonely wistful look, faint sad smile, eyes looking into the distance',
    'thinking': 'thoughtful, looking slightly up, finger-on-chin feeling in the eyes',
    'neutral': 'calm neutral expression',
}
CG_VARIANT_PROMPT = ('Edit this exact illustration: change ONLY the girl\'s facial expression to: %s. '
                     'Keep everything else 100%% identical — same composition, camera angle, pose, hands, clothing, hair, '
                     'background, lighting, colors, line art style and image size. Do not move, add or remove anything. '
                     'No text.')
INDEX_FILE = os.path.join(GEN_DIR, 'index.json')

# ---- ACE-Step（为她而唱插件）----
ACE_PY = gal_paths.ACE_PY
ACE_WORKER = gal_paths.ACE_WORKER
ACE_PLUGIN_DIR = gal_paths.ACE_PLUGIN_DIR
ACE_ROOT = gal_paths.ACE_ROOT
ACE_WORK = gal_paths.ACE_WORK

# BGM 时长规则（秒）：一场戏按台词数估算，循环衔接，不追求和场景一样长
BGM_MIN, BGM_MAX, BGM_DEFAULT = 45, 150, 90
SEC_PER_LINE = 6          # 一句台词（打字 + 读 + 点击）约 6 秒
IMAGE_SIZE = '1536x1024'  # 16:9 附近；供应商不支持时退回 1024x1024

# 文本模型写场景卡用的系统提示
CARD_SYSTEM = (
    '你是视觉小说的美术与配乐指导。用户给你一句场景描述，你输出一个 JSON 场景卡，'
    '供两个生成模型使用：背景图模型（只画环境，不画人物）和纯音乐模型。'
    '角色是一位温柔、偏日常系的黑长发双马尾少女，画面风格是日系视觉小说背景：'
    '柔和光线、干净线条、细节丰富但不抢戏，画面中右侧留给人物（人物另外叠加）。\n'
    '只输出 JSON：{\n'
    '  "title": "场景短名（中文，≤8字）",\n'
    '  "bg": {\n'
    '    "summary": "中文一句话：地点 + 时间 + 天气 + 光线",\n'
    '    "prompt": "English prompt for the background image model. Environment only, NO people, NO characters, '
    'NO text. Include: location, time of day, weather, light direction and color, 2-4 concrete props, '
    'camera eye-level, anime visual novel background art style, soft lighting, high detail, 16:9 wide shot, '
    'leave the right half less busy"\n'
    '  },\n'
    '  "bgm": {\n'
    '    "mood": "中文情绪（≤10字）",\n'
    '    "key": "例如 D major / A minor",\n'
    '    "bpm": 60-130 的整数,\n'
    '    "instruments": ["3-5 个乐器，英文"],\n'
    '    "energy": "low | mid | high",\n'
    '    "arc": "中文一句话：这段音乐从头到尾的起伏",\n'
    '    "prompt": "English prompt for an instrumental music model: genre, mood, instruments, tempo feel, '
    '\'anime visual novel BGM\', \'loopable\', \'no vocals\'"\n'
    '  }\n'
    '}\n'
    '规则：雨天 / 回忆 / 离别偏小调、慢速（60-80）；日常 / 放学偏大调、中速（80-100）；'
    '紧张 / 追逐偏小调、快速（110-130）、加打击乐；甜蜜 / 告白用钢琴 + 弦乐、中慢速。'
    '背景里绝不能出现人物、文字、水印。')


def _now():
    return time.strftime('%Y-%m-%dT%H:%M:%S')


def norm_key(text):
    t = re.sub(r'\s+', '', str(text or ''))
    return hashlib.sha1(t.encode('utf-8')).hexdigest()[:12]


def local_card(text):
    """When the model cannot provide a scene card, build one from the mood / weather / time in the scene description (same rules as CARD_SYSTEM)."""
    t = str(text or '')

    def has(*ws):
        return any(w in t for w in ws)
    if has('紧张', '危机', '追', '恐'):
        mood, key, bpm, ins = '紧张', 'D minor', 118, ['pulsing strings', 'taiko', 'synth bass', 'piano ostinato']
    elif has('告白', '甜蜜', '约会', '心动'):
        mood, key, bpm, ins = '甜蜜心动', 'F major', 80, ['piano', 'strings', 'glockenspiel', 'soft pad']
    elif has('伤感', '悲伤', '离别', '寂寞', '难过'):
        mood, key, bpm, ins = '伤感', 'A minor', 66, ['solo piano', 'cello', 'soft strings']
    elif has('回忆', '从前', '小时候', '梦'):
        mood, key, bpm, ins = '怀念', 'E minor', 72, ['music box', 'piano', 'warm pad', 'violin']
    elif has('雨'):
        mood, key, bpm, ins = '雨天安静', 'A minor', 70, ['piano', 'cello', 'music box', 'rain-like pad']
    elif has('夜', '晚上', '月'):
        mood, key, bpm, ins = '夜晚宁静', 'G major', 68, ['electric piano', 'soft strings', 'celesta']
    elif has('温暖', '温馨', '平淡', '日常', '放学', '安静'):
        mood, key, bpm, ins = '温暖日常', 'D major', 86, ['felt piano', 'acoustic guitar', 'glockenspiel', 'strings pad']
    else:
        mood, key, bpm, ins = '轻松日常', 'C major', 92, ['piano', 'acoustic guitar', 'light percussion', 'strings']
    prompt = ('gentle anime visual novel BGM, %s mood, %s, %d BPM, loopable, no vocals'
              % (mood, ', '.join(ins), bpm))
    return {'title': '', 'bg': {'summary': t, 'prompt': 'anime visual novel background, %s, environment only, '
                                 'no people, no characters, no text, no watermark' % t[:200]},
            'bgm': {'mood': mood, 'key': key, 'bpm': bpm, 'instruments': ins, 'energy': 'low',
                    'arc': '本地规则生成（模型未返回场景卡）', 'prompt': prompt}}


def bgm_seconds(lines):
    """Scene line count -> BGM duration: estimate 6 seconds per line, clamped to 45-150 seconds; 90 seconds when the count is unknown."""
    try:
        n = int(lines or 0)
    except (TypeError, ValueError):
        n = 0
    if n <= 0:
        return BGM_DEFAULT
    return max(BGM_MIN, min(BGM_MAX, int(round(n * SEC_PER_LINE / 5.0) * 5)))


class SceneMediaMixin(object):
    """Mixin for GenService: depends on self._call_real_model / self.allow_model_calls / self.fake_model /
    self.upstream / self.log / self._model_config / self.capture_user_profile."""

    # ------------------------------------------------------------ 状态
    def _media_state(self):
        st = getattr(self, '_media', None)
        if st is None:
            st = {'jobs': {}, 'lock': threading.RLock(), 'gpu': threading.Lock(),
                  'index': self._media_load_index()}
            self._media = st
        return st

    @staticmethod
    def _media_load_index():
        try:
            with open(INDEX_FILE, 'r', encoding='utf-8') as f:
                return json.load(f) or {}
        except Exception:
            return {}

    def _media_save_index(self):
        st = self._media_state()
        os.makedirs(GEN_DIR, exist_ok=True)
        tmp = INDEX_FILE + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(st['index'], f, ensure_ascii=False, indent=1)
        os.replace(tmp, INDEX_FILE)

    # ------------------------------------------------------------ 入口
    def media_start(self, payload):
        """POST /theater-gen/media {text, lines?, want: ['bg','bgm'], force?}"""
        payload = payload or {}
        text = str(payload.get('text') or '').strip()
        if not text:
            return 400, {'ok': False, 'reason': 'text_required'}
        if len(text) > 600:
            return 400, {'ok': False, 'reason': 'text_too_long'}
        want = [w for w in (payload.get('want') or ['bg', 'bgm']) if w in ('bg', 'bgm')]
        # M12：后台改过的背景提示词——跳过场景卡，直接按这条提示词出图（每次都重新生成）
        bg_prompt = str(payload.get('bg_prompt') or '').strip()[:1500]
        if bg_prompt:
            want = ['bg']
        if not want:
            return 400, {'ok': False, 'reason': 'want_required'}
        if not self.allow_model_calls or self.fake_model:
            return 403, {'ok': False, 'reason': 'model_calls_disabled'}
        # M52：用户选了「自己上传」/「不要配乐」，或者接口 / 插件不可用——不生成（已有的照样从缓存给）
        if hasattr(self, 'source_allows'):
            gen_ok = {'bg': self.source_allows('image'), 'bgm': self.source_allows('music')}
            key0 = norm_key(text)
            cached0 = self._media_state()['index'].get(key0) or {}
            have0 = [w for w in want if (cached0.get(w) or {}).get('url')]
            if not [w for w in want if gen_ok[w] or w in have0]:
                return 403, {'ok': False, 'reason': 'source_disabled'}
            want = [w for w in want if gen_ok[w] or w in have0]
        key = norm_key(text)
        st = self._media_state()
        with st['lock']:
            cached = st['index'].get(key)
            if cached and not payload.get('force') and not bg_prompt:
                have = [w for w in want if cached.get(w) and cached[w].get('url')]
                if len(have) == len(want):
                    return 200, {'ok': True, 'cached': True, 'media_id': None, 'key': key, 'result': cached}
                # M18：已有的（例如 BGM）直接复用，只补缺的；背景若上次因余额 / 配置失败，10 分钟内不重试
                want = [w for w in want if w not in have]
                if want == ['bg'] and cached.get('bg_failed_at') and time.time() - cached['bg_failed_at'] < 600:
                    return 200, {'ok': True, 'cached': True, 'media_id': None, 'key': key, 'result': cached}
            for j in st['jobs'].values():
                if j['key'] == key and j['state'] in ('queued', 'card', 'bg', 'bgm'):
                    return 200, {'ok': True, 'cached': False, 'media_id': j['id'], 'key': key}
            mid = 'md-' + uuid.uuid4().hex[:10]
            job = {'id': mid, 'key': key, 'text': text, 'lines': payload.get('lines'), 'bg_prompt': bg_prompt,
                   'want': want, 'state': 'queued', 'created': _now(), 'notes': [],
                   'result': {'key': key, 'text': text}}
            st['jobs'][mid] = job
        threading.Thread(target=self._media_run, args=(job,), daemon=True).start()
        return 202, {'ok': True, 'cached': False, 'media_id': mid, 'key': key}

    def media_status(self, mid):
        st = self._media_state()
        job = st['jobs'].get(mid)
        if not job:
            return 404, {'ok': False, 'reason': 'media_not_found'}
        return 200, {'ok': True, 'media_id': mid, 'state': job['state'], 'notes': job['notes'][-6:],
                     'result': job['result'], 'error': job.get('error')}

    def media_list(self):
        st = self._media_state()
        return 200, {'ok': True, 'items': list(st['index'].values())[-50:]}

    # ------------------------------------------------------------ 任务
    def _media_note(self, job, text):
        job['notes'].append('%s %s' % (time.strftime('%H:%M:%S'), text))
        self.log('media %s: %s' % (job['id'], text))

    def _media_run(self, job):
        st = self._media_state()
        try:
            job['state'] = 'card'
            if job.get('bg_prompt'):
                card = {'title': '', 'bg': {'summary': job['text'], 'prompt': job['bg_prompt'] +
                        ', empty scene, no people, no characters, no text, no watermark'}, 'bgm': {}}
            else:
                card = self._media_card(job['text'])
            job['result']['card'] = card
            self._media_note(job, '场景卡：%s' % card.get('title'))
            if 'bg' in job['want']:
                job['state'] = 'bg'
                try:
                    job['result']['bg'] = self._media_bg(job['key'], card)
                    self._media_note(job, '背景完成')
                except Exception as e:  # 背景失败不影响 BGM
                    job['result']['bg'] = {'error': str(e)[:120]}
                    job['result']['bg_failed_at'] = time.time()
                    self._media_note(job, '背景失败：%s' % str(e)[:80])
            if 'bgm' in job['want']:
                job['state'] = 'bgm'
                try:
                    secs = bgm_seconds(job.get('lines'))
                    job['result']['bgm'] = self._media_bgm(job['key'], card, secs)
                    self._media_note(job, 'BGM 完成（%d 秒）' % secs)
                except Exception as e:
                    job['result']['bgm'] = {'error': str(e)[:120]}
                    self._media_note(job, 'BGM 失败：%s' % str(e)[:80])
            job['state'] = 'done'
            with st['lock']:
                old = st['index'].get(job['key']) or {}
                merged = dict(old)
                merged.update({k: v for k, v in job['result'].items()
                               if not (isinstance(v, dict) and v.get('error'))})
                merged['updated'] = _now()
                st['index'][job['key']] = merged
                self._media_save_index()
        except Exception as e:
            job['state'] = 'failed'
            job['error'] = str(e)[:160]
            self._media_note(job, '失败：%s' % str(e)[:100])

    # ------------------------------------------------------------ ① 场景卡
    def _media_card(self, text):
        if self._model_config is None and not getattr(self, '_profile_captured', False):
            self.capture_user_profile()
        if self._model_config is None:
            raise RuntimeError('model_not_configured')
        # M18：新模型（step-3.5-flash）常返回空内容 / 被截断的 JSON / 429 限流 → 宽松解析 + 重试，
        # 三次都不行就按场景描述在本地拼一张卡，保证每个场景都有自己的配乐，不会全剧只剩默认那一首
        # M22：这类推理模型把输出预算大半花在 reasoning 上，1600 只够写思维过程、正文为空
        #（日志里的 no_json 就是这么来的）。给到服务的输出上限才稳定。
        card_tokens = max(1600, int(getattr(self, 'max_output_tokens', 8192) or 8192))
        data = None
        for attempt in range(3):
            try:
                reply = self._call_real_model(
                    [{'role': 'system', 'content': CARD_SYSTEM},
                     {'role': 'user', 'content': '场景描述：' + text}],
                    operation='scene_card', max_tokens=card_tokens,
                    response_format={'type': 'json_object'}, thinking={'type': 'disabled'})
                content = getattr(reply, 'content', reply) or ''
                from gen_story import repair_json
                data, _rep = repair_json(content)
                if isinstance(data, dict) and (data.get('bg') or data.get('bgm')):
                    break
                data = None
            except Exception as e:  # noqa: BLE001
                self.log('scene_card attempt %d failed: %s' % (attempt + 1, str(e)[:60]))
                time.sleep(4 if '429' in str(e) else 1)
        if data is None:
            self.log('scene_card fallback to local card')
            return local_card(text)
        bg = data.get('bg') or {}
        bgm = data.get('bgm') or {}
        if not isinstance(bg.get('prompt'), str) or not bg['prompt'].strip():
            raise RuntimeError('card_missing_bg_prompt')
        try:
            bpm = int(bgm.get('bpm') or 84)
        except (TypeError, ValueError):
            bpm = 84
        bgm['bpm'] = max(55, min(140, bpm))
        if not isinstance(bgm.get('prompt'), str) or not bgm['prompt'].strip():
            bgm['prompt'] = 'gentle anime visual novel BGM, piano, strings, loopable, no vocals'
        # 背景提示词强制补「无人物」：生图模型常常顺手画个人
        bg['prompt'] = bg['prompt'].strip()[:1500] + \
            ', empty scene, no people, no characters, no text, no watermark'
        return {'title': str(data.get('title') or '')[:16], 'bg': bg, 'bgm': bgm}

    # ------------------------------------------------------------ ② 背景
    def _image_config(self):
        """Read the image model config from the main app (memory only; never saved to disk or logged)."""
        # 48911 /api/config/core_api 只返回打码后的密钥（__NEKO_SECRET_MASKED__），不能直接用；
        # 真实配置在主程序当前存储根的 config/core_config.json（存储根从 /api/storage/location/status 读）
        raw = self._read_core_config()
        # Same gate as the main app (core_config.py: resolve_image_config(enabled=ENABLE_CUSTOM_API)):
        # with "custom API" switched off the stored image keys must not be used.
        if not _as_bool(raw.get('enableCustomApi', False)):
            raise RuntimeError('image_custom_api_disabled')
        provider = raw.get('imageModelProvider') or ''
        if provider in ('', 'disabled'):
            raise RuntimeError('image_not_configured')
        if provider == 'custom':
            base, model, key = raw.get('imageModelUrl'), raw.get('imageModelId'), raw.get('imageModelApiKey')
        elif provider == 'openai':
            base = 'https://api.openai.com/v1'
            model = raw.get('imageModelId') or 'gpt-image-2'
            key = raw.get('assistApiKeyOpenai')
        else:
            # 通义万相走 DashScope 异步协议，这里没实现；需要时换成 custom（OpenAI 兼容）
            raise RuntimeError('image_provider_unsupported:%s' % provider)
        if not (base and model and key):
            raise RuntimeError('image_config_incomplete')
        return {'base': base.strip().rstrip('/'), 'model': model.strip(), 'key': key.strip()}

    def _read_core_config(self):
        root = None
        try:
            req = urllib.request.Request(self.upstream + '/api/storage/location/status',
                                         headers={'User-Agent': 'NEKO-Theater/1.0'})
            with urllib.request.urlopen(req, timeout=8) as resp:
                root = (json.loads(resp.read().decode('utf-8', 'replace')) or {}).get('effective_root')
        except Exception:
            root = None
        candidates = [os.path.join(r, 'config', 'core_config.json') for r in
                      (root, getattr(self, 'root', None), os.path.join(os.path.expanduser('~'), 'Documents', 'N.E.K.O'))
                      if r]
        for path in candidates:
            if not os.path.exists(path):
                continue
            # The first existing file decides: the custom-API switch and the image keys
            # must come from the same core_config.json (no fallback to another root's keys),
            # and a file being rewritten / corrupt counts as not configured.
            try:
                with open(path, 'r', encoding='utf-8') as f:
                    raw = json.load(f)
            except Exception:
                raise RuntimeError('image_not_configured')
            if not isinstance(raw, dict):
                raise RuntimeError('image_not_configured')
            return raw
        raise RuntimeError('image_not_configured')

    def _image_call(self, cfg, prompt, size):
        body = {'model': cfg['model'], 'prompt': prompt, 'n': 1, 'size': size}
        req = urllib.request.Request(
            cfg['base'] + '/images/generations', data=json.dumps(body).encode('utf-8'), method='POST',
            headers={'Content-Type': 'application/json', 'User-Agent': 'NEKO-Theater/1.0',
                     'Authorization': 'Bearer ' + cfg['key']})
        try:
            try:
                with urllib.request.urlopen(req, timeout=240) as resp:
                    data = json.loads(resp.read().decode('utf-8', 'replace'))
            except (urllib.error.URLError, ConnectionError, TimeoutError) as e0:
                if isinstance(e0, urllib.error.HTTPError):
                    raise
                # M22：连接被图像服务断开 / 超时（偶发），重试一次
                with urllib.request.urlopen(req, timeout=240) as resp:
                    data = json.loads(resp.read().decode('utf-8', 'replace'))
        except urllib.error.HTTPError as e:
            detail = ''
            try:
                detail = e.read().decode('utf-8', 'replace')[:200]
            except Exception:
                pass
            for s in (cfg['key'],):
                detail = detail.replace(s, '***')
            raise RuntimeError('image_http_%s %s' % (e.code, detail))
        item = (data.get('data') or [None])[0] or {}
        if item.get('b64_json'):
            return base64.b64decode(item['b64_json'])
        if item.get('url'):
            with urllib.request.urlopen(urllib.request.Request(item['url'], headers={'User-Agent': 'NEKO-Theater/1.0'}),
                                        timeout=120) as r2:
                return r2.read()
        raise RuntimeError('image_bad_response')

    def _gen_checked(self, cfg, prompt, ref=None, note=None):
        """Render -> quality check; if it fails, re-render once in a more conservative style and keep the higher-scoring one. Returns (img, score, used_prompt)."""
        def call(pr):
            if ref:
                return IQ.image_edit_call(cfg, pr, ref, IMAGE_SIZE)
            try:
                return self._image_call(cfg, pr, IMAGE_SIZE)
            except RuntimeError as e:
                if 'image_http_400' not in str(e):
                    raise
                return self._image_call(cfg, pr, '1024x1024')   # 不支持宽幅的供应商
        img = call(prompt)
        sc = IQ.score_image(img)
        if sc.get('ok'):
            return img, sc, prompt
        if note:
            note('质检不过（%s），换保守画风重画' % sc.get('why'))
        p2 = prompt.replace(IQ.STYLE_BASE, IQ.STYLE_BASE + ', ' + IQ.SAFE_RETRY)
        try:
            img2 = call(p2)
        except Exception:
            return img, sc, prompt
        sc2 = IQ.score_image(img2)
        return (img2, sc2, p2) if IQ.better(sc2, sc) is sc2 else (img, sc, prompt)

    @staticmethod
    def _compact_image(img):
        """-> (bytes, ext). Backgrounds / CGs are stored as JPEG: about 1/8 the size, so the opening no longer waits on images."""
        try:
            import io
            from PIL import Image
            im = Image.open(io.BytesIO(img))
            if im.mode not in ('RGB', 'L'):
                im = im.convert('RGB')
            buf = io.BytesIO()
            im.save(buf, 'JPEG', quality=88, optimize=True, progressive=True)
            out = buf.getvalue()
            if len(out) < len(img):
                return out, 'jpg'
        except Exception:
            pass
        return img, _img_ext(img)

    def _media_bg(self, key, card):
        cfg = self._image_config()
        # M22：文本模型写的提示词只取核心（地点 / 道具 / 光线），画风和禁止项统一由这里给
        prompt, mk = IQ.build_bg_prompt(card['bg']['prompt'], card['bg'].get('summary') or card.get('title') or '')
        img, sc, prompt = self._gen_checked(cfg, prompt)
        img, ext = self._compact_image(img)
        os.makedirs(GEN_DIR, exist_ok=True)
        name = 'bg_%s_%s.%s' % (key, uuid.uuid4().hex[:6], ext)   # 每次新文件名：重生成后浏览器不会用旧缓存
        with open(os.path.join(GEN_DIR, name), 'wb') as f:
            f.write(img)
        return {'url': GEN_URL + name, 'summary': card['bg'].get('summary'), 'prompt': prompt,
                'model': cfg['model'], 'bytes': len(img), 'style': mk, 'quality': sc}

    # ------------------------------------------------------------ ③ BGM
    @staticmethod
    def _commit_free_gb():
        """How much virtual memory the system can still commit (GB): commit limit - committed. ACE needs ~12 GB per run; do not start if short, or the whole machine hits "out of memory"."""
        class MS(ctypes.Structure):
            _fields_ = [('dwLength', ctypes.c_ulong), ('dwMemoryLoad', ctypes.c_ulong),
                        ('ullTotalPhys', ctypes.c_ulonglong), ('ullAvailPhys', ctypes.c_ulonglong),
                        ('ullTotalPageFile', ctypes.c_ulonglong), ('ullAvailPageFile', ctypes.c_ulonglong),
                        ('ullTotalVirtual', ctypes.c_ulonglong), ('ullAvailVirtual', ctypes.c_ulonglong),
                        ('ullAvailExtendedVirtual', ctypes.c_ulonglong)]
        m = MS()
        m.dwLength = ctypes.sizeof(MS)
        try:
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
            return m.ullAvailPageFile / 1024 ** 3   # ullAvailPageFile = 剩余可提交量
        except Exception:  # noqa: BLE001
            return 99.0

    def _wait_for_memory(self, need_gb=16.0, limit=600):
        """M29: when memory is short, first wait for other big jobs (IndexTTS synthesis / another BGM) to exit, up to 10 minutes; if still short, give up on this track
        and fall back to the closest track in the music library -- better to skip a new song for this scene than to drag the whole machine into "out of memory"."""
        t0 = time.time()
        while True:
            free = self._commit_free_gb()
            if free >= need_gb:
                return free
            if time.time() - t0 > limit:
                raise RuntimeError('memory_low_%.1fGB' % free)
            self.log('bgm: 可用内存 %.1f GB < %.0f GB，等别的任务释放…' % (free, need_gb))
            time.sleep(15)

    def _media_bgm(self, key, card, seconds):
        b = card['bgm']
        prompt = ('instrumental, %s, %s, %d BPM, %s, loopable, no vocals' % (
            b['prompt'].strip().rstrip('.'), ', '.join(b.get('instruments') or [])[:200],
            b['bpm'], b.get('key') or ''))[:900]
        os.makedirs(ACE_WORK, exist_ok=True)
        job = {'plugin_dir': ACE_PLUGIN_DIR, 'project_root': ACE_ROOT, 'pylibs': ACE_ROOT + '/pylibs',
               'output_dir': ACE_WORK.replace('\\', '/'), 'model_name': 'acestep-v15-turbo',
               'name': 'bgm_' + key, 'prompt': prompt, 'lyrics': '', 'instrumental': True,
               'vocal_language': 'unknown', 'duration': int(seconds), 'bpm': int(b['bpm']),
               'keyscale': b.get('key') or '', 'timesignature': '4', 'inference_steps': 8,
               # M29：文本编码器用完卸回 CPU（少占内存）；batch 2 保留——worker 会按频谱挑听感更好的一首
               'guidance_scale': 7.0, 'batch_size': 2, 'offload_to_cpu': True, 'offload_dit_to_cpu': False}
        jf = os.path.join(ACE_WORK, 'job_%s.json' % key)
        rf = os.path.join(ACE_WORK, 'result_%s.json' % key)
        with open(jf, 'w', encoding='utf-8') as f:
            json.dump(job, f, ensure_ascii=False)
        env = dict(os.environ, PYTHONIOENCODING='utf-8')
        with self._media_state()['gpu']:      # 一次只跑一首，避免和别的 GPU 任务抢显存
            self._wait_for_memory()
            with open(os.path.join(ACE_WORK, 'log_%s.txt' % key), 'w', encoding='utf-8') as log:
                proc = subprocess.run([ACE_PY, ACE_WORKER, jf, rf], stdout=log, stderr=subprocess.STDOUT,
                                      env=env, cwd=ACE_WORK, timeout=900)
        if proc.returncode != 0 or not os.path.exists(rf):
            raise RuntimeError('ace_failed_rc%s' % proc.returncode)
        with open(rf, 'r', encoding='utf-8') as f:
            res = json.load(f)
        wav = res.get('wav')
        if not (res.get('ok') and wav and os.path.exists(wav)):
            raise RuntimeError('ace_no_output')
        # 响度统一（与旧 BGM 一致 -20 LUFS）+ 首尾淡入淡出，便于循环；转 ogg
        os.makedirs(GEN_DIR, exist_ok=True)
        name = 'bgm_%s.ogg' % key
        out = os.path.join(GEN_DIR, name)
        fade_out_at = max(1, int(seconds) - 3)
        af = 'loudnorm=I=-20:TP=-1.5:LRA=11,afade=t=in:d=1.5,afade=t=out:st=%d:d=3' % fade_out_at
        subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-i', wav, '-af', af, '-c:a', 'libvorbis',
                        '-q:a', '5', out], check=True, timeout=180)
        return {'url': GEN_URL + name, 'seconds': int(seconds), 'mood': b.get('mood'), 'key': b.get('key'),
                'bpm': b['bpm'], 'instruments': b.get('instruments'), 'energy': b.get('energy'),
                'arc': b.get('arc'), 'prompt': prompt}


# ================================================================ M11 插图（CG）
# 插图不是装饰：每张都来自剧本里某一句的 cg 字段（kind / show / because），
# 提示词由「场景 + 前两句台词 + 这一句 + 画面」拼出来，保证图和对话说的是同一件事。
HEROINE_LOOK = ('a gentle anime girl with long black hair in twin tails, blue ribbons, white hairband, '
                'blue eyes, cream knit cardigan over a white blouse with a blue ribbon tie')
CG_STYLE = {
    'event': 'anime visual novel event CG, cinematic composition, characters clearly visible, '
             'expressive body language, soft dramatic lighting',
    'item': 'anime visual novel item close-up CG, the object fills the frame, shallow depth of field, '
            'hands may be visible, readable details',
    'memory': 'anime visual novel flashback CG, soft sepia and pastel tones, slightly hazy edges, nostalgic',
    'ending': 'anime visual novel ending CG, single key visual, emotional, wide cinematic framing',
    'cutin': 'anime visual novel cut-in close-up, extreme close-up of a small detail, tight crop, '
             'soft focus background',
}
CG_SYSTEM = (
    '你是视觉小说的插图指导。给你：场景、插图前的两句台词、出图那一句台词、编剧写的画面和出图理由。'
    '把它变成一条英文生图提示词，要求：画面内容必须就是这一句台词正在发生的事，不要加剧情里没有的动作或物品；'
    '%s玩家（男主）不露正脸，只出现手、背影或肩膀；'
    '写清楚人物在做什么、位置关系、手里的东西、地点、时间、天气光线。不要文字、不要水印。'
    '只输出 JSON：{"prompt":"English prompt","check":"中文一句话：这张图对应哪句台词的哪件事"}')


def _cg_system(look):
    # The heroine is the character on stage: use her card's look when there is one,
    # otherwise describe nothing fixed (never a stand-in demo heroine).
    return CG_SYSTEM % (('女主外观：%s；' % look) if look else '')


def _img_ext(img):
    if img[:8] == b'\x89PNG\r\n\x1a\n':
        return 'png'
    return 'webp' if img[8:12] == b'WEBP' else 'jpg'


class SceneCGMixin(object):
    """POST /theater-gen/cg {scene, before:[two lines], line, cg:{kind,show,because}} -> async render (reuses the media job table)"""

    def cg_start(self, payload):
        payload = payload or {}
        cg = payload.get('cg') or {}
        heroine = str(payload.get('heroine') or '').strip()[:40]
        if not heroine and hasattr(self, 'authoring_names'):
            # Playback may send no name (snapshot without catgirlName); use the same identity
            # pre-generation used, so both sides land on one cache key.
            heroine = str(self.authoring_names().get('catgirl_name') or '').strip()[:40]
        kind = cg.get('kind')
        show = str(cg.get('show') or '').strip()
        because = str(cg.get('because') or '').strip()
        line = str(payload.get('line') or '').strip()
        if kind not in CG_STYLE or not show or not because or not line:
            return 400, {'ok': False, 'reason': 'cg_needs_kind_show_because_line'}
        if not self.allow_model_calls or self.fake_model:
            return 403, {'ok': False, 'reason': 'model_calls_disabled'}
        if hasattr(self, 'source_allows') and not self.source_allows('image'):
            return 403, {'ok': False, 'reason': 'source_disabled'}
        before = [str(x)[:120] for x in (payload.get('before') or [])][-2:]
        scene = str(payload.get('scene') or '')[:200]
        custom = str(payload.get('prompt') or '').strip()[:1400]   # M12：后台改过的插图提示词
        key = 'cg_' + norm_key('|'.join([scene, line, kind, show, heroine]))
        st = self._media_state()
        with st['lock']:
            cached = st['index'].get(key)
            if cached and (cached.get('cg') or {}).get('url') and not payload.get('force') and not custom:
                return 200, {'ok': True, 'cached': True, 'media_id': None, 'key': key, 'result': cached}
            for j in st['jobs'].values():
                if j['key'] == key and j['state'] in ('queued', 'card', 'cg'):
                    return 200, {'ok': True, 'cached': False, 'media_id': j['id'], 'key': key}
            mid = 'md-' + uuid.uuid4().hex[:10]
            job = {'id': mid, 'key': key, 'state': 'queued', 'created': _now(), 'notes': [],
                   'result': {'key': key, 'kind': kind, 'show': show, 'because': because, 'line': line}}
            st['jobs'][mid] = job
        job['custom'] = custom
        job['heroine'] = heroine
        threading.Thread(target=self._cg_run, args=(job, scene, before, line, kind, show, because),
                         daemon=True).start()
        return 202, {'ok': True, 'cached': False, 'media_id': mid, 'key': key}

    def _cg_run(self, job, scene, before, line, kind, show, because):
        st = self._media_state()
        try:
            job['state'] = 'card'
            if job.get('custom'):
                data = {'prompt': job['custom'], 'check': '后台自定义提示词'}
            else:
                # M22：文本模型限流 / 空正文 / 坏 JSON 时不再整张失败——按画面描述在本地拼提示词
                try:
                    data = self._cg_prompt(scene, before, line, kind, show, because,
                                           look=self._heroine_card(job.get('heroine'))[1])
                    if not str((data or {}).get('prompt') or '').strip():
                        raise ValueError('empty')
                except Exception as e:  # noqa: BLE001
                    self._media_note(job, '插图提示词由本地拼（模型：%s）' % str(e)[:40])
                    data = {'prompt': IQ.local_cg_body(scene, show, kind), 'check': show}
            job['scene'] = scene
            body = str(data.get('prompt') or '').strip()[:1400]
            if not body:
                raise RuntimeError('cg_prompt_empty')
            self._cg_image(job, body, kind, data)
        except Exception as e:
            job['state'] = 'failed'
            job['error'] = str(e)[:160]
            self._media_note(job, '插图失败：%s' % str(e)[:100])

    # ------------------------------------------------------------ M31 插图差分（同一张 CG 换表情）
    # GAL 惯例：一张事件 CG 配好几张「差分」——构图、动作、背景完全不变，只换她的表情（眼睛 / 眉毛 / 嘴 / 脸红 / 眼泪），
    # 台词说到哪种情绪就换到哪张。用 /images/edits 以原图为参考改表情；同一张图同一种表情只生成一次。
    def cg_variant_start(self, payload):
        payload = payload or {}
        base = str(payload.get('url') or '')
        emo = str(payload.get('emotion') or '')
        if not base.startswith(GEN_URL) or emo not in CG_EMOTION:
            return 400, {'ok': False, 'reason': 'need_gen_cg_url_and_emotion'}
        path = os.path.join(GEN_DIR, os.path.basename(base))
        if not os.path.exists(path):
            return 404, {'ok': False, 'reason': 'base_cg_missing'}
        if not self.allow_model_calls or self.fake_model:
            return 403, {'ok': False, 'reason': 'model_calls_disabled'}
        if hasattr(self, 'source_allows') and not self.source_allows('image'):
            return 403, {'ok': False, 'reason': 'source_disabled'}
        key = 'cgv_' + norm_key(os.path.basename(base) + '|' + emo)
        st = self._media_state()
        with st['lock']:
            cached = st['index'].get(key)
            if cached and (cached.get('cg') or {}).get('url') and os.path.exists(GEN_DIR + '/' + os.path.basename(cached['cg']['url'])):
                return 200, {'ok': True, 'cached': True, 'key': key, 'url': cached['cg']['url']}
            for j in st['jobs'].values():
                if j['key'] == key and j['state'] in ('queued', 'cg'):
                    return 200, {'ok': True, 'cached': False, 'media_id': j['id'], 'key': key}
            mid = 'md-' + uuid.uuid4().hex[:10]
            job = {'id': mid, 'key': key, 'state': 'queued', 'created': _now(), 'notes': [],
                   'result': {'key': key, 'kind': 'variant', 'base': base, 'emotion': emo}}
            st['jobs'][mid] = job
        threading.Thread(target=self._cg_variant_run, args=(job, path, emo), daemon=True).start()
        return 202, {'ok': True, 'cached': False, 'media_id': mid, 'key': key}

    def _cg_variant_run(self, job, path, emo):
        st = self._media_state()
        try:
            job['state'] = 'cg'
            prompt = CG_VARIANT_PROMPT % CG_EMOTION[emo]
            cfg = self._image_config()
            # 差分用的是原图的分辨率；原图是 IMAGE_SIZE 出的，这里同样用 IMAGE_SIZE，构图才对得上
            img = IQ.image_edit_call(cfg, prompt, path, IMAGE_SIZE)
            img, ext = self._compact_image(img)
            os.makedirs(GEN_DIR, exist_ok=True)
            name = '%s_%s.%s' % (job['key'], uuid.uuid4().hex[:6], ext)
            with open(os.path.join(GEN_DIR, name), 'wb') as f:
                f.write(img)
            job['result']['cg'] = {'url': GEN_URL + name, 'model': cfg['model'], 'bytes': len(img)}
            job['state'] = 'done'
            self._media_note(job, '差分完成：%s' % emo)
            with st['lock']:
                entry = dict(job['result'])
                entry['updated'] = _now()
                st['index'][job['key']] = entry
                self._media_save_index()
        except Exception as e:  # noqa: BLE001
            job['state'] = 'failed'
            job['error'] = str(e)[:160]
            self._media_note(job, '差分失败：%s' % str(e)[:100])

    def cg_variants_of(self, base):
        """Variants this CG already has: {emotion: url}"""
        out = {}
        name = os.path.basename(str(base or ''))
        for v in self._media_state()['index'].values():
            if isinstance(v, dict) and v.get('kind') == 'variant' and os.path.basename(v.get('base') or '') == name:
                u = (v.get('cg') or {}).get('url')
                if u and os.path.exists(os.path.join(GEN_DIR, os.path.basename(u))):
                    out[v.get('emotion')] = u
        return out

    def _heroine_card(self, name):
        """(card id, look) of the character card named like the heroine on stage, or (None, '')."""
        import gen_cast
        if not name or not os.path.isdir(gen_cast.CAST_DIR):
            return None, ''
        for cid in os.listdir(gen_cast.CAST_DIR):
            card = gen_cast.read_card(cid) or {}
            if name in [card.get('name')] + list(card.get('aliases') or []):
                return cid, str(card.get('look') or '')
        return None, ''

    def _cg_prompt(self, scene, before, line, kind, show, because, look=''):
        if self._model_config is None and not getattr(self, '_profile_captured', False):
            self.capture_user_profile()
        user = ('场景：%s\n插图前两句：%s\n出图这一句：%s\n类型：%s\n画面：%s\n出图理由：%s'
                % (scene or '（无）', ' / '.join(before) or '（无）', line, kind, show, because))
        reply = self._call_real_model(
            [{'role': 'system', 'content': _cg_system(look)}, {'role': 'user', 'content': user}],
            operation='cg_prompt', max_tokens=4000,   # 推理模型会先花掉大半预算
            response_format={'type': 'json_object'}, thinking={'type': 'disabled'})
        from gen_story import repair_json
        return repair_json(getattr(reply, 'content', reply) or '')[0]

    def _cg_image(self, job, body, kind, data):
        st = self._media_state()
        # M25：画面里出现了哪个角色，就用那个角色卡的三视图当参考（角色卡数据来自主程序）。
        # 名字都没出现、但写到「她 / 手 / 脸」，用当前主角（Yui）；纯道具特写不带参考。
        import gen_cast
        who_text = ' '.join([job['result'].get('show') or '', job['result'].get('line') or '', body])
        ref, ref_name = gen_cast.ref_for_names(who_text)
        if not ref:
            shows_her = any(w in who_text for w in ('她', 'girl', 'her ', 'hand', 'face', '手', '脸', '耳'))
            if kind != 'item' or shows_her:
                # Fall back to the character on stage only: never to another character's sheet.
                cid, _ = self._heroine_card(job.get('heroine'))
                if cid:
                    ref, ref_name = IQ.cast_ref(cid), job.get('heroine')
        job['result']['ref_name'] = ref_name if ref else None
        prompt, mk = IQ.build_cg_prompt(body, kind, job.get('scene') or '', bool(ref))
        job['result']['body'] = body
        job['result']['prompt'] = prompt
        job['result']['check'] = str(data.get('check') or '')[:120]
        self._media_note(job, '插图提示词：%s' % job['result']['check'])
        job['state'] = 'cg'
        cfg = self._image_config()
        img, sc, prompt = self._gen_checked(cfg, prompt, ref=ref, note=lambda t: self._media_note(job, t))
        job['result']['prompt'] = prompt
        job['result']['quality'] = sc
        job['result']['ref'] = os.path.basename(ref) if ref else None
        img, ext = self._compact_image(img)
        os.makedirs(GEN_DIR, exist_ok=True)
        name = '%s_%s.%s' % (job['key'], uuid.uuid4().hex[:6], ext)
        with open(os.path.join(GEN_DIR, name), 'wb') as f:
            f.write(img)
        job['result']['cg'] = {'url': GEN_URL + name, 'model': cfg['model'], 'bytes': len(img)}
        job['state'] = 'done'
        self._media_note(job, '插图完成')
        with st['lock']:
            entry = dict(job['result'])
            entry['updated'] = _now()
            st['index'][job['key']] = entry
            self._media_save_index()
