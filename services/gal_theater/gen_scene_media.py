# -*- coding: utf-8 -*-
"""Scene media for the curtain: one scene description -> background image + music, and illustrations.

Per scene:
  (1) the text model (conversation slot) writes a JSON scene card: an English background
      prompt (environment only) and a music brief (mood / key / BPM / instruments / arc);
  (2) background: the image model configured under the main app's API settings, called
      through the main app's utils.image_generation (HTTPS-only config, no automatic
      retries, OpenAI and DashScope protocols);
  (3) music: the music_synth plugin's ACE-Step worker (instrumental, local GPU);
  (4) files go to GEN_DIR and are served at /static/vn/assets/gen/<name>;
  (5) the same description (normalised and hashed) is never rendered twice.

Jobs are asynchronous: POST returns a media_id that the page polls at
GET /theater-gen/media/<id>. Any failure only means the curtain keeps its previous
picture / music; the show itself is never affected.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid

if __package__:
    from . import gal_paths
    from . import gen_image_quality as IQ
else:   # run from source as a script: siblings are top-level modules
    import gal_paths
    import gen_image_quality as IQ


def repair_json(text):
    """Parse model JSON that may be fenced, noisy or truncated.

    Strips code fences, cuts to the last complete object or array and closes the open
    brackets. Returns (obj, repaired); raises ValueError when nothing parses.
    """
    t = (text or '').strip()
    if t.startswith('```'):
        t = t.strip('`')
        t = t[t.find('{'):] if '{' in t else t
    try:
        return json.loads(t), False
    except ValueError:
        pass
    start = t.find('{')
    if start < 0:
        raise ValueError('no_json')
    t = t[start:]
    # Scan once, remembering the position and open-bracket stack after every close.
    stack, in_str, esc, cut_points = [], False, False, []
    for i, ch in enumerate(t):
        if in_str:
            if esc:
                esc = False
            elif ch == '\\':
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in '{[':
            stack.append(ch)
        elif ch in '}]':
            if stack:
                stack.pop()
            cut_points.append((i + 1, list(stack)))
    for pos, st in reversed(cut_points):
        frag = t[:pos].rstrip().rstrip(',')
        closing = ''.join('}' if c == '{' else ']' for c in reversed(st))
        try:
            return json.loads(frag + closing), True
        except ValueError:
            continue
    raise ValueError('unrepairable_json')


GEN_DIR = gal_paths.GEN_IMG
GEN_URL = '/static/vn/assets/gen/'

INDEX_FILE = os.path.join(GEN_DIR, 'index.json')

# ACE-Step environment of the music_synth plugin.
ACE_PY = gal_paths.ACE_PY
ACE_WORKER = gal_paths.ACE_WORKER
ACE_PLUGIN_DIR = gal_paths.ACE_PLUGIN_DIR
ACE_ROOT = gal_paths.ACE_ROOT
ACE_WORK = gal_paths.ACE_WORK

# Music length (seconds) estimated from the scene's line count; the track loops.
BGM_MIN, BGM_MAX, BGM_DEFAULT = 45, 150, 90
SEC_PER_LINE = 6          # one line (typing + reading + click) takes about 6 s
IMAGE_SIZE = '1536x1024'  # near 16:9; falls back to 1024x1024 when the provider refuses it
FALLBACK_SIZE = '1024x1024'
MAX_IMAGE_BYTES = 20 * 1024 * 1024
# Paid image requests running at once (backgrounds and illustrations together).
_IMAGE_GATE = threading.BoundedSemaphore(2)
# Finished jobs kept for polling: at most this many, and none older than this.
MAX_FINISHED_JOBS = 200
FINISHED_JOB_TTL = 30 * 60

# System prompt for the scene card. {language} is the user's language for the
# human-readable fields; prompts for the generation models stay in English.
CARD_SYSTEM = (
    'You are the art and music director of a visual novel. The user gives one scene description; '
    'reply with a JSON scene card for two generation models: a background image model (environment '
    'only, never people) and an instrumental music model. The look is a Japanese visual novel '
    'background: soft light, clean lines, rich but unobtrusive detail, and the right half of the frame '
    'kept simple because the characters are layered on top separately.\n'
    'Output JSON only: {{\n'
    '  "title": "short scene name in {language}, at most 8 words",\n'
    '  "bg": {{\n'
    '    "summary": "one sentence in {language}: place + time + weather + light",\n'
    '    "prompt": "English prompt for the background image model. Environment only, NO people, NO characters, '
    'NO text. Include: location, time of day, weather, light direction and color, 2-4 concrete props, '
    'camera eye-level, anime visual novel background art style, soft lighting, high detail, 16:9 wide shot, '
    'leave the right half less busy"\n'
    '  }},\n'
    '  "bgm": {{\n'
    '    "mood": "mood in {language}, at most 4 words",\n'
    '    "key": "for example D major / A minor",\n'
    '    "bpm": integer from 60 to 130,\n'
    '    "instruments": ["3-5 instruments, in English"],\n'
    '    "energy": "low | mid | high",\n'
    '    "arc": "one sentence in {language}: how the music rises and falls from start to end",\n'
    '    "prompt": "English prompt for an instrumental music model: genre, mood, instruments, tempo feel, '
    '\'anime visual novel BGM\', \'loopable\', \'no vocals\'"\n'
    '  }}\n'
    '}}\n'
    'Rules: rain / memories / farewells lean minor and slow (60-80 BPM); everyday life / after school '
    'leans major and mid tempo (80-100); tension / chases lean minor and fast (110-130) with percussion; '
    'sweet moments / confessions use piano and strings at a mid-slow tempo. '
    'The background must never contain people, text or watermarks.')


def language_name(lang=None):
    """English name of the user's language for prompts.

    ``lang`` comes from the page (its UI language); without it the main app's global
    language is used, and English when neither is known.
    """
    try:
        from config.prompts.prompts_theater import THEATER_INVITE_LANGUAGE_NAMES as names
    except Exception:  # noqa: BLE001
        names = {}
    code = str(lang or '').strip().replace('_', '-')
    if not code:
        try:
            from utils.language_utils import get_global_language_full
            code = get_global_language_full() or ''
        except Exception:  # noqa: BLE001
            code = ''
    low = code.lower()
    if low.startswith('zh'):
        code = 'zh-TW' if any(t in low for t in ('tw', 'hk', 'mo', 'hant')) else 'zh'
    else:
        code = low.split('-', 1)[0]
    return names.get(code) or 'English'


def _now():
    return time.strftime('%Y-%m-%dT%H:%M:%S')


def norm_key(text):
    t = re.sub(r'\s+', '', str(text or ''))
    return hashlib.sha1(t.encode('utf-8')).hexdigest()[:12]


def local_card(text):
    """Scene card built locally from mood / weather / time words (same rules as CARD_SYSTEM).

    Simplified Chinese words are the original rules; Traditional Chinese, Japanese and
    English words were added beside them (see IQ.re_any for how they match).
    """
    t = str(text or '')

    def has(*ws):
        return IQ.re_any(t, *ws)
    if has('紧张', '危机', '追', '恐', '緊張', '危機', '怖', 'tense', 'danger', 'chase', 'fear', 'scared'):
        mood, key, bpm, ins = '紧张', 'D minor', 118, ['pulsing strings', 'taiko', 'synth bass', 'piano ostinato']
    elif has('告白', '甜蜜', '约会', '心动', '約會', '心動', 'デート', 'ときめ', 'confess', 'sweet', 'date',
             'romantic'):
        mood, key, bpm, ins = '甜蜜心动', 'F major', 80, ['piano', 'strings', 'glockenspiel', 'soft pad']
    elif has('伤感', '悲伤', '离别', '寂寞', '难过', '傷感', '悲傷', '離別', '難過', '悲し', '寂し', '別れ',
             'sad', 'farewell', 'lonely', 'sorrow'):
        mood, key, bpm, ins = '伤感', 'A minor', 66, ['solo piano', 'cello', 'soft strings']
    elif has('回忆', '从前', '小时候', '梦', '回憶', '從前', '小時候', '夢', '思い出', 'memory', 'memories',
             'childhood', 'dream', 'flashback'):
        mood, key, bpm, ins = '怀念', 'E minor', 72, ['music box', 'piano', 'warm pad', 'violin']
    elif has('雨', 'rain'):
        mood, key, bpm, ins = '雨天安静', 'A minor', 70, ['piano', 'cello', 'music box', 'rain-like pad']
    elif has('夜', '晚上', '月', 'night', 'tonight', 'moon', 'evening'):
        mood, key, bpm, ins = '夜晚宁静', 'G major', 68, ['electric piano', 'soft strings', 'celesta']
    elif has('温暖', '温馨', '平淡', '日常', '放学', '安静', '溫暖', '溫馨', '放學', '安靜', '暖か', '穏やか',
             '放課後', '静か', 'warm', 'cozy', 'everyday', 'after school', 'quiet', 'calm'):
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
    """Line count -> music length: 6 s per line, clamped to 45-150 s; 90 s when unknown."""
    try:
        n = int(lines or 0)
    except (TypeError, ValueError):
        n = 0
    if n <= 0:
        return BGM_DEFAULT
    return max(BGM_MIN, min(BGM_MAX, int(round(n * SEC_PER_LINE / 5.0) * 5)))


# ---------------------------------------------------------------- image API (main app layer)
# Error codes of the image layer (utils.image_generation) and of resolve_image_settings,
# mapped to the short explanation the curtain shows.
IMAGE_WHY = {
    'custom_api_disabled': '主程序「API 设置」里关掉了自定义 API',
    'not_configured': '主程序「API 设置」里还没填图像接口',
    'missing_api_key': '主程序的图像接口没填完整（密钥）',
    'invalid_configuration': '主程序的图像接口填写不正确（地址须为 HTTPS / 模型 / 密钥）',
    'text_to_image_unsupported': '主程序选的图像模型不支持文生图',
    'config_unavailable': '读不到主程序的 API 设置',
    'provider_quota_exceeded': '图像服务额度已用完',
    'provider_access_denied': '图像服务拒绝了密钥（请检查 API 设置）',
    'provider_rate_limited': '图像服务请求太频繁，稍后再试',
    'provider_timeout': '图像服务超时（为避免重复计费不会自动重试）',
    'provider_request_rejected': '图像服务拒绝了这次请求',
    'provider_unavailable': '图像服务暂时不可用',
    'provider_network_error': '连不上图像服务',
    'image_download_failed': '图像服务返回的图片下载失败',
    'invalid_image_url': '图像服务返回的图片地址不安全，已拒绝',
    'response_too_large': '图像服务返回的图片太大，已拒绝',
    'image_not_recognised': '图像服务返回的不是可识别的图片，已丢弃',
}


def image_why(code):
    """Explanation for an image error code (the code itself when unknown)."""
    return IMAGE_WHY.get(str(code or ''), str(code or ''))


class ImageUnavailable(Exception):
    """The image API cannot be used; ``code`` is a key of IMAGE_WHY."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _error_code(error):
    """Stable code of an image / child-process error (never a provider body or key)."""
    code = getattr(error, 'code', None)
    return code if isinstance(code, str) and code else str(error)[:120]


def resolve_image_settings(config_manager):
    """Image config exactly as utils.image_generation.generate_image resolves it.

    Same source (ConfigManager.get_model_api_config('image'): the custom-API switch,
    HTTPS-only endpoints, per-provider keys) and the same refusals generate_image makes
    before any request, so the "available" state of /sources and the gate agree.
    Raises ImageUnavailable; the returned dict holds the key in memory only.
    """
    if config_manager is None:
        raise ImageUnavailable('config_unavailable')
    gal_paths.ensure_main_app_importable()
    try:
        resolved = config_manager.get_model_api_config('image')
    except ValueError:
        raise ImageUnavailable('invalid_configuration') from None
    except Exception:  # noqa: BLE001
        raise ImageUnavailable('config_unavailable') from None
    if not isinstance(resolved, dict) or not resolved.get('enabled'):
        try:
            from utils.config_manager._shared import _as_bool
            custom_on = _as_bool(config_manager.get_core_config().get('ENABLE_CUSTOM_API', False))
        except Exception:  # noqa: BLE001
            custom_on = True
        raise ImageUnavailable('not_configured' if custom_on else 'custom_api_disabled')
    if not resolved.get('api_key'):
        raise ImageUnavailable('missing_api_key')
    protocol, model = resolved.get('protocol'), str(resolved.get('model') or '')
    if protocol not in ('openai', 'dashscope'):
        raise ImageUnavailable('invalid_configuration')
    from utils.image_generation.config import supports_text_to_image
    if not supports_text_to_image(protocol, model):
        raise ImageUnavailable('text_to_image_unsupported')
    return resolved


def image_kind(raw):
    """'png' / 'jpg' / 'webp' when the bytes start like that image format, else None."""
    if not isinstance(raw, (bytes, bytearray)) or len(raw) < 12:
        return None
    if raw[:8] == b'\x89PNG\r\n\x1a\n':
        return 'png'
    if raw[:3] == b'\xff\xd8\xff':
        return 'jpg'
    if raw[:4] == b'RIFF' and raw[8:12] == b'WEBP':
        return 'webp'
    return None


def render_image(config_manager, prompt, size):
    """One paid request through utils.image_generation; returns (image bytes, model).

    generate_image never retries (a failed or timed-out request may already be billed)
    and enforces the main app's config rules. A URL answer is fetched with the main
    app's read_generated_image (HTTPS only, public addresses only, no redirects, size
    cap). Bytes that are not a PNG / JPEG / WebP are refused even without Pillow.
    At most two of these run at once (_IMAGE_GATE).
    """
    import asyncio
    gal_paths.ensure_main_app_importable()
    from utils.image_generation import ImageGenerationError, ImageRequest, generate_image
    from utils.image_generation.transport import read_generated_image

    async def _one():
        result = await generate_image(ImageRequest(prompt[:2000], size), config_manager=config_manager)
        raw = await read_generated_image(result.image, limit=MAX_IMAGE_BYTES)
        return raw, result.model

    with _IMAGE_GATE:
        raw, model = asyncio.run(_one())
    if image_kind(raw) is None:
        raise ImageGenerationError('image_not_recognised')
    return bytes(raw), model


def _score(img):
    """Quality score; bytes Pillow cannot decode are refused rather than stored."""
    try:
        return IQ.score_image(img)
    except Exception:  # noqa: BLE001
        from utils.image_generation import ImageGenerationError
        raise ImageGenerationError('image_not_recognised') from None


# ---------------------------------------------------------------- child processes (ACE, ffmpeg)
_CHILDREN = set()
_CHILDREN_LOCK = threading.Lock()


def _kill_tree(proc):
    """Kill one child and everything it started (a venv python is a launcher with a child)."""
    try:
        import psutil
        kids = psutil.Process(proc.pid).children(recursive=True)
    except Exception:  # noqa: BLE001
        kids = []
    for kid in kids:
        try:
            kid.kill()
        except Exception:  # noqa: BLE001
            pass
    try:
        proc.kill()
    except Exception:  # noqa: BLE001
        pass


def kill_children():
    """Kill every running ACE / ffmpeg process tree (service exit, main app gone)."""
    with _CHILDREN_LOCK:
        procs = list(_CHILDREN)
    for proc in procs:
        _kill_tree(proc)


def run_child(cmd, *, timeout, **kwargs):
    """Run a helper process without a console window; return its exit code.

    It is tracked so kill_children() can take its whole tree down when the service
    stops; on timeout the tree is killed and RuntimeError('<name>_timeout') raised.
    """
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if sys.platform == 'win32' else 0
    proc = subprocess.Popen(cmd, creationflags=flags, **kwargs)
    with _CHILDREN_LOCK:
        _CHILDREN.add(proc)
    try:
        try:
            return proc.wait(timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                pass
            raise RuntimeError('%s_timeout' % os.path.splitext(os.path.basename(str(cmd[0])))[0])
    finally:
        with _CHILDREN_LOCK:
            _CHILDREN.discard(proc)


def _windows_commit_free_gb():
    """Remaining commit charge in GB on Windows, or None elsewhere / when unreadable."""
    if sys.platform != 'win32':
        return None
    import ctypes

    class MS(ctypes.Structure):
        _fields_ = [('dwLength', ctypes.c_ulong), ('dwMemoryLoad', ctypes.c_ulong),
                    ('ullTotalPhys', ctypes.c_ulonglong), ('ullAvailPhys', ctypes.c_ulonglong),
                    ('ullTotalPageFile', ctypes.c_ulonglong), ('ullAvailPageFile', ctypes.c_ulonglong),
                    ('ullTotalVirtual', ctypes.c_ulonglong), ('ullAvailVirtual', ctypes.c_ulonglong),
                    ('ullAvailExtendedVirtual', ctypes.c_ulonglong)]
    m = MS()
    m.dwLength = ctypes.sizeof(MS)
    try:
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            return m.ullAvailPageFile / 1024 ** 3
    except Exception:  # noqa: BLE001
        pass
    return None


class SceneMediaMixin(object):
    """Background + music jobs.

    Needs from GenService: _call_real_model, allow_model_calls, log, config_manager,
    _model_config, capture_user_profile, source_allows.
    """

    # ------------------------------------------------------------ state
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

    def _media_commit_index(self, key, entry):
        """Store one index entry and save; on a failed save the entry is rolled back.

        Call with the state lock held, so nothing else sees an entry that is not on disk.
        """
        index = self._media_state()['index']
        had, old = key in index, index.get(key)
        index[key] = entry
        try:
            self._media_save_index()
        except BaseException:
            if had:
                index[key] = old
            else:
                index.pop(key, None)
            raise

    @staticmethod
    def _media_prune_jobs(st, now=None):
        """Drop finished jobs older than FINISHED_JOB_TTL and beyond MAX_FINISHED_JOBS.

        Call with the state lock held. Running jobs are never dropped.
        """
        now = time.time() if now is None else now
        jobs = st['jobs']
        done = sorted(((j.get('finished_at') or 0, mid) for mid, j in jobs.items()
                       if j.get('state') in ('done', 'failed')))
        for i, (finished_at, mid) in enumerate(done):
            if now - finished_at > FINISHED_JOB_TTL or len(done) - i > MAX_FINISHED_JOBS:
                jobs.pop(mid, None)

    @staticmethod
    def _media_finish(job, state):
        job['finished_at'] = time.time()
        job['state'] = state

    # ------------------------------------------------------------ entry points
    def media_start(self, payload):
        """POST /theater-gen/media {text, lines?, want: ['bg', 'bgm'], lang?}"""
        payload = payload or {}
        text = str(payload.get('text') or '').strip()
        if not text:
            return 400, {'ok': False, 'reason': 'text_required'}
        if len(text) > 600:
            return 400, {'ok': False, 'reason': 'text_too_long'}
        want = [w for w in (payload.get('want') or ['bg', 'bgm']) if w in ('bg', 'bgm')]
        if not want:
            return 400, {'ok': False, 'reason': 'want_required'}
        if not self.allow_model_calls:
            return 403, {'ok': False, 'reason': 'model_calls_disabled'}
        # A source the user switched off (or that is unavailable) is not generated;
        # what is already cached is still returned.
        gen_ok = {'bg': self.source_allows('image'), 'bgm': self.source_allows('music')}
        key = norm_key(text)
        cached0 = self._media_state()['index'].get(key) or {}
        have0 = [w for w in want if (cached0.get(w) or {}).get('url')]
        want = [w for w in want if gen_ok[w] or w in have0]
        if not want:
            return 403, {'ok': False, 'reason': 'source_disabled'}
        st = self._media_state()
        with st['lock']:
            cached = st['index'].get(key)
            if cached:
                have = [w for w in want if cached.get(w) and cached[w].get('url')]
                if len(have) == len(want):
                    return 200, {'ok': True, 'cached': True, 'media_id': None, 'key': key, 'result': cached}
                # Reuse what exists and only fill the gaps; a background that failed
                # (quota / config) is not retried for 10 minutes.
                want = [w for w in want if w not in have]
                if want == ['bg'] and cached.get('bg_failed_at') and time.time() - cached['bg_failed_at'] < 600:
                    return 200, {'ok': True, 'cached': True, 'media_id': None, 'key': key, 'result': cached}
            for j in st['jobs'].values():
                # Only a job that makes every kind asked for now is shared; otherwise queue one.
                if (j['key'] == key and j['state'] in ('queued', 'card', 'bg', 'bgm')
                        and set(want) <= set(j.get('want') or ())):
                    return 200, {'ok': True, 'cached': False, 'media_id': j['id'], 'key': key}
            self._media_prune_jobs(st)
            mid = 'md-' + uuid.uuid4().hex[:10]
            job = {'id': mid, 'key': key, 'text': text, 'lines': payload.get('lines'),
                   'lang': str(payload.get('lang') or '')[:16],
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

    # ------------------------------------------------------------ jobs
    def _media_note(self, job, text):
        job['notes'].append('%s %s' % (time.strftime('%H:%M:%S'), text))
        self.log('media %s: %s' % (job['id'], text))

    def _media_run(self, job):
        st = self._media_state()
        try:
            job['state'] = 'card'
            card = self._media_card(job['text'], job.get('lang'))
            job['result']['card'] = card
            if card.get('fallback'):
                # Visible in the job notes and in result.card.fallback.
                self._media_note(job, '场景卡由本地规则生成（模型：%s）' % card['fallback'])
            self._media_note(job, '场景卡：%s' % card.get('title'))
            if 'bg' in job['want']:
                job['state'] = 'bg'
                try:
                    job['result']['bg'] = self._media_bg(job['key'], card)
                    self._media_note(job, '背景完成')
                except Exception as e:  # a failed background does not stop the music
                    code = _error_code(e)
                    job['result']['bg'] = {'error': code, 'why': image_why(code)}
                    job['result']['bg_failed_at'] = time.time()
                    self._media_note(job, '背景失败：%s' % image_why(code)[:80])
            if 'bgm' in job['want']:
                job['state'] = 'bgm'
                try:
                    secs = bgm_seconds(job.get('lines'))
                    job['result']['bgm'] = self._media_bgm(job['key'], card, secs)
                    self._media_note(job, 'BGM 完成（%d 秒）' % secs)
                except Exception as e:
                    job['result']['bgm'] = {'error': str(e)[:120]}
                    self._media_note(job, 'BGM 失败：%s' % str(e)[:80])
            with st['lock']:
                old = st['index'].get(job['key']) or {}
                merged = dict(old)
                merged.update({k: v for k, v in job['result'].items()
                               if not (isinstance(v, dict) and v.get('error'))})
                merged['updated'] = _now()
                self._media_commit_index(job['key'], merged)
            self._media_finish(job, 'done')   # only once the index that makes it reusable is on disk
        except Exception as e:
            job['error'] = str(e)[:160]
            self._media_finish(job, 'failed')
            self._media_note(job, '失败：%s' % str(e)[:100])

    # ------------------------------------------------------------ (1) scene card
    def _media_card(self, text, lang=None):
        if self._model_config is None and not getattr(self, '_profile_captured', False):
            self.capture_user_profile()
        if self._model_config is None:
            raise RuntimeError('model_not_configured')
        # Models may return empty / truncated JSON or 429: parse leniently and retry; after
        # three failures build the card locally so every scene still gets its own music.
        # Reasoning models spend most of the budget before the answer, so allow the full
        # service output limit rather than a small one.
        card_tokens = max(1600, int(getattr(self, 'max_output_tokens', 8192) or 8192))
        system = CARD_SYSTEM.format(language=language_name(lang))
        data, reason = None, 'bad_card'
        for attempt in range(3):
            try:
                reply = self._call_real_model(
                    [{'role': 'system', 'content': system},
                     {'role': 'user', 'content': 'Scene description: ' + text}],
                    operation='scene_card', max_tokens=card_tokens)
                content = getattr(reply, 'content', reply) or ''
                data, _rep = repair_json(content)
                # Nested objects are checked here, so a wrong-typed answer is retried and
                # then replaced by the local card instead of failing the whole job.
                if (isinstance(data, dict) and isinstance(data.get('bg'), dict)
                        and isinstance(data['bg'].get('prompt'), str) and data['bg']['prompt'].strip()
                        and isinstance(data.get('bgm') or {}, dict)):
                    break
                data, reason = None, 'bad_card'
            except Exception as e:  # noqa: BLE001
                data, reason = None, str(e)[:60] or type(e).__name__
                self.log('scene_card attempt %d failed: %s' % (attempt + 1, reason))
                time.sleep(4 if '429' in str(e) else 1)
        if data is None:
            self.log('scene_card fallback to local card (%s)' % reason)
            card = local_card(text)
            card['fallback'] = reason
            return card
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
        # Image models like to add a person: always append the no-people terms.
        bg['prompt'] = bg['prompt'].strip()[:1500] + \
            ', empty scene, no people, no characters, no text, no watermark'
        return {'title': str(data.get('title') or '')[:16], 'bg': bg, 'bgm': bgm}

    # ------------------------------------------------------------ (2) background
    def _gen_checked(self, prompt, note=None):
        """Render, check quality, re-render once in a plainer style; return (img, score, prompt, model).

        At most two paid requests per image: the first one plus either one 1024x1024
        request when the provider rejects the wide size, or one plainer redraw when the
        quality check fails. Timeouts and other errors are never retried.
        """
        cm = self.config_manager()
        size, spare = IMAGE_SIZE, True
        try:
            img, model = render_image(cm, prompt, size)
        except Exception as e:  # noqa: BLE001
            if _error_code(e) != 'provider_request_rejected':
                raise
            # Providers without wide sizes reject the request (usually unbilled); this uses
            # the one extra request, so no quality redraw follows.
            size, spare = FALLBACK_SIZE, False
            img, model = render_image(cm, prompt, size)
        sc = _score(img)
        if sc.get('ok') or not spare:
            return img, sc, prompt, model
        if note:
            note('质检不过（%s），换保守画风重画' % sc.get('why'))
        p2 = prompt.replace(IQ.STYLE_BASE, IQ.STYLE_BASE + ', ' + IQ.SAFE_RETRY)
        try:
            img2, _model = render_image(cm, p2, size)
            sc2 = _score(img2)
        except Exception:  # noqa: BLE001
            return img, sc, prompt, model
        return (img2, sc2, p2, model) if IQ.better(sc2, sc) is sc2 else (img, sc, prompt, model)

    @staticmethod
    def _compact_image(img):
        """-> (bytes, ext). Stored as JPEG when smaller (about 1/8 of a PNG), so scenes load fast."""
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
        return img, image_kind(img) or 'jpg'

    def _save_image(self, name_stem, img):
        """Write a checked image to GEN_DIR; returns (file name, bytes written)."""
        img, ext = self._compact_image(img)
        if image_kind(img) is None:   # defensive: never store anything but an image
            from utils.image_generation import ImageGenerationError
            raise ImageGenerationError('image_not_recognised')
        os.makedirs(GEN_DIR, exist_ok=True)
        name = '%s_%s.%s' % (name_stem, uuid.uuid4().hex[:6], ext)   # fresh name: no stale browser cache
        with open(os.path.join(GEN_DIR, name), 'wb') as f:
            f.write(img)
        return name, len(img)

    def _media_bg(self, key, card):
        # Keep only the core of the model's prompt; style and exclusions come from IQ.
        prompt, mk = IQ.build_bg_prompt(card['bg']['prompt'], card['bg'].get('summary') or card.get('title') or '')
        img, sc, prompt, model = self._gen_checked(prompt)
        name, size = self._save_image('bg_%s' % key, img)
        return {'url': GEN_URL + name, 'summary': card['bg'].get('summary'), 'prompt': prompt,
                'model': model, 'bytes': size, 'style': mk, 'quality': sc}

    # ------------------------------------------------------------ (3) music
    @staticmethod
    def _commit_free_gb():
        """Memory the system can still commit, in GB, or None when it cannot be read. ACE needs about 12 GB."""
        free = _windows_commit_free_gb()
        if free is not None:
            return free
        try:   # elsewhere: available RAM plus free swap
            import psutil
            return (psutil.virtual_memory().available + psutil.swap_memory().free) / 1024 ** 3
        except Exception:  # noqa: BLE001
            return None   # unknown is never read as "enough"

    def _wait_for_memory(self, need_gb=16.0, limit=600):
        """Wait up to ``limit`` seconds for other large jobs to free memory, then give up.

        Skipping one scene's music is better than pushing the machine out of memory.
        """
        t0 = time.time()
        while True:
            free = self._commit_free_gb()
            if free is None:
                raise RuntimeError('memory_unknown')
            if free >= need_gb:
                return free
            if time.time() - t0 > limit:
                raise RuntimeError('memory_low_%.1fGB' % free)
            self.log('bgm: %.1f GB free < %.0f GB, waiting for other jobs' % (free, need_gb))
            time.sleep(15)

    @staticmethod
    def _clean_ace_work(key, keep_log=False):
        """Remove one run's job / result / output files from ACE_WORK.

        The log of a failed run is kept as last_failed_log.txt (one file, overwritten).
        """
        log = os.path.join(ACE_WORK, 'log_%s.txt' % key)
        if keep_log and os.path.exists(log):
            try:
                os.replace(log, os.path.join(ACE_WORK, 'last_failed_log.txt'))
            except OSError:
                pass
        # The worker's own output files start with the job name; never touch GEN_DIR.
        stem = None if os.path.abspath(ACE_WORK) == os.path.abspath(GEN_DIR) else 'bgm_' + key
        try:
            names = os.listdir(ACE_WORK)
        except OSError:
            return
        for name in names:
            if name in ('job_%s.json' % key, 'result_%s.json' % key, 'log_%s.txt' % key) or (stem and name.startswith(stem)):
                path = os.path.join(ACE_WORK, name)
                try:
                    if os.path.isfile(path):
                        os.remove(path)
                except OSError:
                    pass

    def _media_bgm(self, key, card, seconds):
        ffmpeg = shutil.which('ffmpeg')
        if not ffmpeg:
            # Checked before the GPU run: without it the track could not be encoded anyway.
            raise RuntimeError('ffmpeg_missing (install ffmpeg and put it on PATH)')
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
               # text encoder goes back to CPU after use; batch 2 lets the worker pick the better take
               'guidance_scale': 7.0, 'batch_size': 2, 'offload_to_cpu': True, 'offload_dit_to_cpu': False}
        jf = os.path.join(ACE_WORK, 'job_%s.json' % key)
        rf = os.path.join(ACE_WORK, 'result_%s.json' % key)
        ok = False
        try:
            with open(jf, 'w', encoding='utf-8') as f:
                json.dump(job, f, ensure_ascii=False)
            env = dict(os.environ, PYTHONIOENCODING='utf-8')
            with self._media_state()['gpu']:      # one track at a time
                self._wait_for_memory()
                with open(os.path.join(ACE_WORK, 'log_%s.txt' % key), 'w', encoding='utf-8') as log:
                    rc = run_child([ACE_PY, ACE_WORKER, jf, rf], stdout=log, stderr=subprocess.STDOUT,
                                   env=env, cwd=ACE_WORK, timeout=900)
            if rc != 0 or not os.path.exists(rf):
                raise RuntimeError('ace_failed_rc%s' % rc)
            with open(rf, 'r', encoding='utf-8') as f:
                res = json.load(f)
            wav = res.get('wav')
            if not (res.get('ok') and wav and os.path.exists(wav)):
                raise RuntimeError('ace_no_output')
            # Normalise to -20 LUFS, fade in / out for looping, encode as ogg.
            os.makedirs(GEN_DIR, exist_ok=True)
            name = 'bgm_%s.ogg' % key
            out = os.path.join(GEN_DIR, name)
            fade_out_at = max(1, int(seconds) - 3)
            af = 'loudnorm=I=-20:TP=-1.5:LRA=11,afade=t=in:d=1.5,afade=t=out:st=%d:d=3' % fade_out_at
            rc = run_child([ffmpeg, '-y', '-loglevel', 'error', '-i', wav, '-af', af, '-c:a', 'libvorbis',
                            '-q:a', '5', out], stdin=subprocess.DEVNULL, timeout=180)
            if rc != 0:
                raise RuntimeError('ffmpeg_failed_rc%s' % rc)
            ok = True
        finally:
            self._clean_ace_work(key, keep_log=not ok)
        return {'url': GEN_URL + name, 'seconds': int(seconds), 'mood': b.get('mood'), 'key': b.get('key'),
                'bpm': b['bpm'], 'instruments': b.get('instruments'), 'energy': b.get('energy'),
                'arc': b.get('arc'), 'prompt': prompt}


# ================================================================ illustrations
# Each illustration belongs to one line of the show; its prompt is built from the scene,
# the two lines before it, the line itself and the shot, so picture and dialogue agree.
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
# {language} is the user's language for the "check" field.
CG_SYSTEM = (
    'You are the illustration director of a visual novel. You get: the scene, the two lines before the '
    'illustration, the line the illustration belongs to, and the shot and reason the writer gave. Turn '
    'them into one English prompt for an image model. The picture must show exactly what is happening '
    'in that line; add no action or object the story does not have. The heroine is the character on '
    'stage: describe her only through what the lines and the shot say (pose, expression, what she '
    'holds), never invent her hair, ears, outfit or colors. The player (the viewpoint character) never '
    'shows the face, only hands, back or shoulders. State what the characters do, where they stand '
    'relative to each other, what they hold, the place, the time, the weather and the light. No text, '
    'no watermark. Output JSON only: {{"prompt": "English prompt", "check": "one sentence in {language}: '
    'which event of which line this picture shows"}}')


class SceneCGMixin(object):
    """POST /theater-gen/cg {heroine?, scene, before: [lines], line, cg: {kind, show, because}, lang?} (async, shares the media job table)."""

    def cg_start(self, payload):
        payload = payload or {}
        cg = payload.get('cg') or {}
        heroine = str(payload.get('heroine') or '').strip()[:40]
        if not heroine:
            # Playback may send no name (snapshot without catgirlName); use the same identity
            # pre-generation used, so both sides land on one cache key.
            heroine = str(self.authoring_names().get('catgirl_name') or '').strip()[:40]
        kind = cg.get('kind')
        show = str(cg.get('show') or '').strip()
        because = str(cg.get('because') or '').strip()
        line = str(payload.get('line') or '').strip()
        if kind not in CG_STYLE or not show or not because or not line:
            return 400, {'ok': False, 'reason': 'cg_needs_kind_show_because_line'}
        if not self.allow_model_calls:
            return 403, {'ok': False, 'reason': 'model_calls_disabled'}
        if not self.source_allows('image'):
            return 403, {'ok': False, 'reason': 'source_disabled'}
        before = [str(x)[:120] for x in (payload.get('before') or [])][-2:]
        scene = str(payload.get('scene') or '')[:200]
        show, because, line = show[:300], because[:300], line[:300]
        key = 'cg_' + norm_key('|'.join([scene, line, kind, show, heroine]))
        st = self._media_state()
        with st['lock']:
            cached = st['index'].get(key)
            if cached and (cached.get('cg') or {}).get('url'):
                return 200, {'ok': True, 'cached': True, 'media_id': None, 'key': key, 'result': cached}
            for j in st['jobs'].values():
                if j['key'] == key and j['state'] in ('queued', 'card', 'cg'):
                    return 200, {'ok': True, 'cached': False, 'media_id': j['id'], 'key': key}
            self._media_prune_jobs(st)
            mid = 'md-' + uuid.uuid4().hex[:10]
            job = {'id': mid, 'key': key, 'state': 'queued', 'created': _now(), 'notes': [],
                   'lang': str(payload.get('lang') or '')[:16],
                   'result': {'key': key, 'kind': kind, 'show': show, 'because': because, 'line': line}}
            st['jobs'][mid] = job
        threading.Thread(target=self._cg_run, args=(job, scene, before, line, kind, show, because),
                         daemon=True).start()
        return 202, {'ok': True, 'cached': False, 'media_id': mid, 'key': key}

    def _cg_run(self, job, scene, before, line, kind, show, because):
        try:
            job['state'] = 'card'
            # A rate-limited / empty / broken model answer falls back to a local prompt.
            try:
                data = self._cg_prompt(scene, before, line, kind, show, because, lang=job.get('lang'))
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
            code = _error_code(e)
            job['error'] = code
            job['why'] = image_why(code)
            self._media_finish(job, 'failed')
            self._media_note(job, '插图失败：%s' % image_why(code)[:100])

    def _cg_prompt(self, scene, before, line, kind, show, because, lang=None):
        if self._model_config is None and not getattr(self, '_profile_captured', False):
            self.capture_user_profile()
        user = ('Scene: %s\nThe two lines before the illustration: %s\nThe line it belongs to: %s\n'
                'Kind: %s\nShot: %s\nReason for the illustration: %s'
                % (scene or '(none)', ' / '.join(before) or '(none)', line, kind, show, because))
        reply = self._call_real_model(
            [{'role': 'system', 'content': CG_SYSTEM.format(language=language_name(lang))},
             {'role': 'user', 'content': user}],
            operation='cg_prompt', max_tokens=4000)   # reasoning models spend much of it first
        return repair_json(getattr(reply, 'content', reply) or '')[0]

    def _cg_image(self, job, body, kind, data):
        st = self._media_state()
        prompt, mk = IQ.build_cg_prompt(body, kind, job.get('scene') or '')
        job['result']['body'] = body
        job['result']['prompt'] = prompt
        job['result']['check'] = str(data.get('check') or '')[:120]
        self._media_note(job, '插图提示词：%s' % job['result']['check'])
        job['state'] = 'cg'
        img, sc, prompt, model = self._gen_checked(prompt, note=lambda t: self._media_note(job, t))
        job['result']['prompt'] = prompt
        job['result']['quality'] = sc
        name, size = self._save_image(job['key'], img)
        job['result']['cg'] = {'url': GEN_URL + name, 'model': model, 'bytes': size}
        with st['lock']:
            entry = dict(job['result'])
            entry['updated'] = _now()
            self._media_commit_index(job['key'], entry)
        self._media_finish(job, 'done')   # only once the index that makes it reusable is on disk
        self._media_note(job, '插图完成')
