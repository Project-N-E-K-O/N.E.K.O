# -*- coding: utf-8 -*-
"""小剧场 GAL 幕布：主程序内置部分（同源接口、媒体目录、生成服务托管）。

主程序的小剧场（Numeric v2：剧本、会话、输入框、记忆归档）是底层，这里一行不改它的判定，只在旁边加：
  · 媒体  /static/vn/assets/gen|cast/ 生成的背景、插图（实际存在用户数据目录 <存储根>/theater/gal/images，不进程序目录）
  · 接口  /theater-gen/*              转给生成服务（场景背景 / 插图 / 配乐、素材来源）
          /theater-bridge/*           转给主程序自己的 /api/theater-numeric/*（同源，令牌由服务端补，不下发给页面）
  · 页面  GET /gal                    独立 GAL 工作台页面（本 PR 不带页面文件，访问返回 404）
桌宠页面里的幕布（static/gal/gal-curtain.js）和走位（static/gal/gal-stage.js）通过 /theater-gen/* 取素材。
生成服务（services/gal_theater/gen_service.py）运行时会改自己进程的存储根环境变量，所以单独一个子进程、只听 127.0.0.1；
第一次有人访问 /theater-gen/* 时才拉起，主程序退出时一起结束。

在 web_app.py 里只需要：
    from main_routers.gal_theater_router import register_gal_theater
    register_gal_theater(app)        # 必须放在 app.mount('/static', …) 之前：两个媒体目录挂在 /static/vn/assets/ 下面
"""
from __future__ import annotations

import atexit
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

logger = logging.getLogger(__name__)

GEN_PORT = int(os.environ.get('NEKO_GAL_GEN_PORT') or 3210)
# 生成服务回调主程序用的口令（每次启动随机；只给子进程，页面拿不到）
_HOST_TOKEN = os.environ.get('NEKO_GAL_HOST_TOKEN') or __import__('secrets').token_hex(16)
GEN_BASE = 'http://127.0.0.1:%d' % GEN_PORT
_REPO = Path(__file__).resolve().parent.parent
_SERVICE_DIR = _REPO / 'services' / 'gal_theater'
_PAGE = _REPO / 'static' / 'gal' / 'index.html'

router = APIRouter(tags=['gal-theater'])


# ---------------------------------------------------------------- 路径
def _data_root() -> Path:
    try:
        from utils.config_manager import get_config_manager
        from services.theater.paths import theater_root
        return Path(theater_root(get_config_manager())) / 'gal'
    except Exception:  # noqa: BLE001
        return Path('data') / 'theater' / 'gal'


def _user_root() -> str:
    try:
        from utils.config_manager import get_config_manager
        cm = get_config_manager()
        return str(getattr(cm, 'app_docs_dir', '') or '')
    except Exception:  # noqa: BLE001
        return ''


def _music_synth_env() -> dict:
    """「为她而唱」插件（music_synth）装了的话，把它的 ACE-Step 环境告诉生成服务（场景配乐用）。
    插件目录在用户存储根的 .neko-plugin-installations/plugins/music_synth，路径设置在它自己的 data/config.json
    （compute_root / envs_dir）；没装、没设好就什么也不传，生成服务会把配乐来源标成不可用。"""
    root = _user_root()
    if not root:
        return {}
    plugin = Path(root) / '.neko-plugin-installations' / 'plugins' / 'music_synth'
    if not (plugin / 'workers' / 'ace_worker.py').is_file():
        return {}
    cfg = {}
    for p in (Path(root) / 'plugins' / 'music_synth' / 'data' / 'config.json', plugin / 'data' / 'config.json'):
        try:
            import json as _json
            cfg = _json.loads(p.read_text(encoding='utf-8')) or {}
            break
        except Exception:  # noqa: BLE001
            continue
    compute = str(cfg.get('compute_root') or '').strip()
    if not compute:
        return {}
    envs = Path(str(cfg.get('envs_dir') or '').strip() or (Path(compute) / 'envs'))
    py = Path(str(cfg.get('synth_python') or '').strip() or (envs / 'ddsp' / 'Scripts' / 'python.exe'))
    ace = Path(compute) / 'acestep'
    if not py.is_file() or not ace.is_dir():
        return {}
    return {'NEKO_GAL_ACE_PLUGIN': str(plugin), 'NEKO_GAL_ACE_PY': str(py), 'NEKO_GAL_ACE_ROOT': ace.as_posix()}


def _dirs():
    root = _data_root()
    d = {'root': root, 'home': root / 'home', 'work': root / 'workspace',
         'gen': root / 'images' / 'gen', 'cast': root / 'images' / 'cast'}
    for p in d.values():
        p.mkdir(parents=True, exist_ok=True)
    seed = _SERVICE_DIR / 'data_seed'
    for sub in ('actions', 'presets'):
        if (seed / sub).is_dir() and not (d['home'] / sub).is_dir():
            shutil.copytree(seed / sub, d['home'] / sub)
    # 内置角色卡（Yui）随程序带，第一次拷进用户的角色卡目录
    builtin = _REPO / 'static' / 'vn' / 'cast_builtin'
    if builtin.is_dir():
        for c in builtin.iterdir():
            if c.is_dir() and not (d['cast'] / c.name).exists():
                shutil.copytree(c, d['cast'] / c.name)
    return d


# ---------------------------------------------------------------- 生成服务子进程
_proc = None
_proc_lock = threading.Lock()


def _port_open(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex(('127.0.0.1', port)) == 0


def _stop_service():
    global _proc
    p, _proc = _proc, None
    if p is not None and p.poll() is None:
        try:
            p.terminate()
            p.wait(5)
        except Exception:  # noqa: BLE001
            try:
                p.kill()
            except Exception:  # noqa: BLE001
                pass


def ensure_service():
    """生成服务没在跑就拉起来；端口已有人（例如开发时手动起的）就直接用。"""
    global _proc
    if _port_open(GEN_PORT):
        return True
    with _proc_lock:
        if _proc is not None and _proc.poll() is None:
            return True
        if not (_SERVICE_DIR / 'gen_service.py').is_file():
            logger.warning('gal theater: services/gal_theater/gen_service.py missing')
            return False
        d = _dirs()
        static_vn = _REPO / 'static' / 'vn'
        env = dict(os.environ)
        env.pop('NEKO_STORAGE_SELECTED_ROOT', None)   # 生成服务先读用户默认根的模型配置，再自己切到隔离根
        env.update({
            'NEKO_GAL_HOME': str(d['home']),
            'NEKO_GAL_APP': str(_REPO),
            'NEKO_GAL_DATA': str(d['work']),
            'NEKO_GAL_GEN_IMG': str(d['gen']),
            'NEKO_GAL_CAST_IMG': str(d['cast']),
            'NEKO_GAL_TEMPLATES': str(static_vn / 'scripts' / 'templates.json'),
            'NEKO_GAL_NEKO_SRC': str(_REPO),
            'NEKO_GAL_USER_ROOT': _user_root(),
            'NEKO_GAL_PAGE': 'http://127.0.0.1:%s/gal' % (os.environ.get('MAIN_SERVER_PORT') or '48911'),
            'PYTHONIOENCODING': 'utf-8',
            'NEKO_GAL_HOST_TOKEN': _HOST_TOKEN,
            'NEKO_GAL_UPSTREAM': 'http://127.0.0.1:%s' % (os.environ.get('MAIN_SERVER_PORT') or '48911'),
        })
        env.update(_music_synth_env())
        log = open(d['root'] / 'gen_service.log', 'ab')
        flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        _proc = subprocess.Popen([sys.executable, '-I', str(_SERVICE_DIR / 'gen_service.py'), '--port', str(GEN_PORT),
                                  '--allow-model-calls', '--quiet'],
                                 cwd=str(_SERVICE_DIR), env=env, stdout=log, stderr=subprocess.STDOUT, creationflags=flags)
        logger.info('gal theater: gen service started pid=%s', _proc.pid)
    for _ in range(60):
        if _port_open(GEN_PORT):
            return True
        if _proc is None or _proc.poll() is not None:
            return False
        time.sleep(0.25)
    return _port_open(GEN_PORT)


atexit.register(_stop_service)


# ---------------------------------------------------------------- 安全：只接本机页面的修改请求
def _origin_ok(request: Request) -> bool:
    origin = request.headers.get('origin') or request.headers.get('referer') or ''
    if not origin:
        return False
    try:
        from main_routers.system_router._shared import _get_allowed_local_origins, _normalize_origin_value
        return _normalize_origin_value(origin) in _get_allowed_local_origins(request)
    except Exception:  # noqa: BLE001
        return bool(re.match(r'^https?://(127\.0\.0\.1|localhost)(:\d+)?(/|$)', origin))


_LONG = re.compile(r'^/theater-gen/(talk|edit|expand|script|compose|story)$')


async def _forward(method, url, body, headers, timeout):
    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=5.0), trust_env=False) as client:
        return await client.request(method, url, content=body, headers=headers)


def _relay(resp):
    keep = {k: v for k, v in resp.headers.items() if k.lower().startswith('x-')}
    keep['Cache-Control'] = resp.headers.get('cache-control') or 'no-store'
    return Response(content=resp.content, status_code=resp.status_code,
                    media_type=resp.headers.get('content-type') or 'application/json', headers=keep)


# ---------------------------------------------------------------- 页面
@router.get('/gal')
async def gal_page():
    await _run(ensure_service)
    if not _PAGE.is_file():   # v0.01 只带幕布，不带独立的 GAL 页面
        return JSONResponse({'ok': False, 'reason': 'gal_page_not_included'}, status_code=404)
    return FileResponse(str(_PAGE), media_type='text/html; charset=utf-8',
                        headers={'Cache-Control': 'no-store'})


async def _run(fn):
    import asyncio
    return await asyncio.to_thread(fn)


# ---------------------------------------------------------------- 生成服务转发
@router.api_route('/theater-gen/{rest:path}', methods=['GET', 'POST'])
async def theater_gen(rest: str, request: Request):
    path = '/theater-gen/' + rest
    if '..' in rest:
        return JSONResponse({'ok': False, 'reason': 'bad_path'}, status_code=400)
    if request.method == 'POST' and not _origin_ok(request):
        return JSONResponse({'ok': False, 'reason': 'csrf_validation_failed'}, status_code=403)
    if not await _run(ensure_service):
        return JSONResponse({'ok': False, 'reason': 'gen_unavailable'}, status_code=503)
    body = await request.body() if request.method == 'POST' else None
    timeout = 200.0 if _LONG.match(path) else (130.0 if path.endswith('/tts') else 30.0)
    url = GEN_BASE + path + (('?' + request.url.query) if request.url.query else '')
    try:
        resp = await _forward(request.method, url, body, {'Content-Type': 'application/json', 'Accept': '*/*'}, timeout)
    except httpx.HTTPError:
        return JSONResponse({'ok': False, 'reason': 'gen_unavailable'}, status_code=503)
    return _relay(resp)


# ---------------------------------------------------------------- 小剧场接口转发（同一个主程序，补上令牌）
_BRIDGE_GET = re.compile(r'^(stories|session/active|session/[^/]+)$')
_BRIDGE_POST = {'session/start', 'session/input', 'session/end', 'session/release', 'session/speak-block',
                'session/archive', 'session/archive/skip'}


@router.api_route('/theater-bridge/{rest:path}', methods=['GET', 'POST'])
async def theater_bridge(rest: str, request: Request):
    if rest == 'health':
        return JSONResponse({'ok': True, 'upstream': 'ok', 'app': 'N.E.K.O'})
    if request.method == 'GET' and not _BRIDGE_GET.match(rest):
        return JSONResponse({'ok': False, 'reason': 'bridge_route_not_allowed'}, status_code=404)
    if request.method == 'POST':
        if rest not in _BRIDGE_POST:
            return JSONResponse({'ok': False, 'reason': 'bridge_route_not_allowed'}, status_code=404)
        if not _origin_ok(request):
            return JSONResponse({'ok': False, 'reason': 'csrf_validation_failed'}, status_code=403)
    from config import AUTOSTART_CSRF_TOKEN
    base = str(request.base_url).rstrip('/')
    url = base + '/api/theater-numeric/' + rest + (('?' + request.url.query) if request.url.query else '')
    headers = {'Accept': 'application/json', 'Origin': base, 'Referer': base + '/'}
    if request.method == 'POST':
        headers['Content-Type'] = 'application/json; charset=utf-8'
        headers['X-CSRF-Token'] = AUTOSTART_CSRF_TOKEN
    act = request.headers.get('X-Neko-Theater-Activity')
    if act:
        headers['X-Neko-Theater-Activity'] = act
    timeout = 670.0 if rest == 'session/input' else (190.0 if rest == 'session/start' else 60.0)
    try:
        resp = await _forward(request.method, url, await request.body() if request.method == 'POST' else None, headers, timeout)
    except httpx.HTTPError:
        return JSONResponse({'ok': False, 'reason': 'runtime_unavailable'}, status_code=503)
    return _relay(resp)


# ---------------------------------------------------------------- 她自己说一句（M54：她写的剧本好了 / 想问能不能写）
@router.post('/gal-host/say')
async def gal_host_say(request: Request):
    """只给生成服务用（口令 + 本机）。和插件 push_message(ai_behavior='respond') 走同一条主动消息通道：
    text 是给她的提示，她用自己的话在聊天里说出来。"""
    if request.headers.get('X-Gal-Host-Token') != _HOST_TOKEN or (request.client and request.client.host not in ('127.0.0.1', '::1')):
        return JSONResponse({'ok': False, 'reason': 'forbidden'}, status_code=403)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    text = str((body or {}).get('text') or '').strip()[:800]
    if not text:
        return JSONResponse({'ok': False, 'reason': 'text_required'}, status_code=400)
    try:
        from app.main_server.character_runtime import _handle_agent_event, _select_fallback_session_manager, _get_session_manager
        name, mgr = _select_fallback_session_manager()
        if mgr is None:
            # 不止一个窗口连着：给当前角色（characters.json「当前猫娘」）
            try:
                from utils.config_manager import get_config_manager
                cur = (get_config_manager().load_characters() or {}).get('当前猫娘')
            except Exception:  # noqa: BLE001
                cur = None
            mgr = _get_session_manager(cur) if cur else None
            name = cur
        if mgr is None:
            return JSONResponse({'ok': False, 'reason': 'no_session'}, status_code=409)
        await _handle_agent_event({
            'event_type': 'proactive_message', 'lanlan_name': name, 'text': text, 'summary': text, 'detail': text,
            'channel': 'plugin:gal_theater', 'task_id': '', 'success': True, 'status': 'completed',
            'delivery_mode': 'proactive', 'source_kind': 'plugin', 'source_name': 'gal_theater',
            'timestamp': time.time(), 'metadata': {}, 'parts': [{'type': 'text', 'text': text}],
            'visibility': [], 'ai_behavior': 'respond', 'priority': 2, 'coalesce_key': 'gal_theater_her',
        })
        return JSONResponse({'ok': True, 'lanlan': name})
    except Exception as e:  # noqa: BLE001
        logger.warning('gal theater: say failed: %s', e)
        return JSONResponse({'ok': False, 'reason': type(e).__name__}, status_code=500)


# ---------------------------------------------------------------- 接到主程序
def register_gal_theater(app):
    """把 /gal 页面、两个媒体目录、两个转发接口挂到主程序（要在 /static 挂载之前调用）。"""
    d = _dirs()
    app.mount('/static/vn/assets/gen', StaticFiles(directory=str(d['gen'])), name='gal_media_gen')
    app.mount('/static/vn/assets/cast', StaticFiles(directory=str(d['cast'])), name='gal_media_cast')
    app.include_router(router)


__all__ = ['register_gal_theater', 'ensure_service', 'router']
