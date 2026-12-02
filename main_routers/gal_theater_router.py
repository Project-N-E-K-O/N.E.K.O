# -*- coding: utf-8 -*-
"""GAL curtain for the built-in theater: generation-service host and media mounts.

The numeric theater itself (stories, sessions, input, memory archive) is unchanged.
This module only adds, next to it:

* media: ``/static/vn/assets/gen`` and ``/static/vn/assets/cast`` (stored under the
  user's theater data root, not the program directory);
* ``/theater-gen/*``: forwarded to the generation service (scene backgrounds,
  illustrations, music, asset sources);
* ``/gal-host/say``: lets the generation service ask the character to say a line.

The generation service changes its own storage-root environment at runtime, so it
runs as a separate child process bound to 127.0.0.1 on an OS-assigned port. It is
started on the first ``/theater-gen/*`` request, every request to it carries a
per-run token only this process knows, and it stops when the main process exits.
In packaged builds the child is the launcher itself with ``--neko-gal-gen-service``.

Register with ``register_gal_theater(app)`` before ``app.mount('/static', ...)``.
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
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles

logger = logging.getLogger(__name__)

# Per-run token shared only with the child process: it authenticates both
# directions (requests to the service, and its /gal-host/say callback).
_HOST_TOKEN = __import__('secrets').token_hex(16)
_TOKEN_HEADER = 'X-Gal-Service-Token'
_gen_port = 0
_REPO = Path(__file__).resolve().parent.parent
_SERVICE_DIR = _REPO / 'services' / 'gal_theater'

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
    """Pass the music_synth plugin's ACE-Step environment to the service (scene music).

    The plugin lives under the user storage root in .neko-plugin-installations/plugins/music_synth;
    its paths come from its own data/config.json (compute_root / envs_dir). When the plugin is
    missing or not configured nothing is passed and the service marks music as unavailable.
    """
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


def _main_port() -> int:
    try:
        from config import MAIN_SERVER_PORT
        return int(MAIN_SERVER_PORT)
    except Exception:  # noqa: BLE001
        return 48911


def _is_packaged() -> bool:
    return bool(getattr(sys, 'frozen', False)) or '__compiled__' in globals()


def _service_command(port_file: Path) -> list[str]:
    args = ['--port', '0', '--port-file', str(port_file), '--allow-model-calls', '--quiet']
    if _is_packaged():
        # The packaged launcher dispatches this flag to gen_service.main (see launcher.py).
        return [sys.executable, '--neko-gal-gen-service', *args]
    return [sys.executable, '-I', str(_SERVICE_DIR / 'gen_service.py'), *args]


def _dirs():
    root = _data_root()
    d = {'root': root, 'home': root / 'home', 'work': root / 'workspace',
         'gen': root / 'images' / 'gen', 'cast': root / 'images' / 'cast'}
    for p in d.values():
        p.mkdir(parents=True, exist_ok=True)
    seed = _SERVICE_DIR / 'data_seed'
    for sub in ('actions', 'presets'):
        if (seed / sub).is_dir() and not (d['home'] / sub).is_dir():
            shutil.copytree(seed / sub, d['home'] / sub, dirs_exist_ok=True)
    # 内置角色卡（Yui）随程序带，第一次拷进用户的角色卡目录
    builtin = _REPO / 'static' / 'vn' / 'cast_builtin'
    if builtin.is_dir():
        for c in builtin.iterdir():
            if c.is_dir() and not (d['cast'] / c.name).exists():
                shutil.copytree(c, d['cast'] / c.name, dirs_exist_ok=True)
    return d


# ---------------------------------------------------------------- 生成服务子进程
_proc = None
_proc_lock = threading.Lock()


def _port_open(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex(('127.0.0.1', port)) == 0


def _stop_service():
    global _proc, _gen_port
    p, _proc, _gen_port = _proc, None, 0
    if p is not None and p.poll() is None:
        try:
            p.terminate()
            p.wait(5)
        except Exception:  # noqa: BLE001
            try:
                p.kill()
                p.wait(5)   # reap it, so no orphan keeps running
            except Exception:  # noqa: BLE001
                pass


def ensure_service():
    """Start the generation service if this process has not started it yet."""
    global _proc, _gen_port
    with _proc_lock:
        if _proc is not None and _proc.poll() is None and _gen_port and _port_open(_gen_port):
            return True
        # Anything else left from an earlier attempt (still starting, or port not listening)
        # is stopped before a new child is started: at most one service per main process.
        _stop_service()
        if not _is_packaged() and not (_SERVICE_DIR / 'gen_service.py').is_file():
            logger.warning('gal theater: services/gal_theater/gen_service.py missing')
            return False
        try:
            d = _dirs()
        except OSError as e:
            logger.warning('gal theater: data dirs unavailable: %s', e)
            return False
        static_vn = _REPO / 'static' / 'vn'
        port = _main_port()
        env = dict(os.environ)
        env.pop('NEKO_STORAGE_SELECTED_ROOT', None)   # the service reads the default root first, then isolates itself
        env.update({
            'NEKO_GAL_HOME': str(d['home']),
            'NEKO_GAL_APP': str(_REPO),
            'NEKO_GAL_DATA': str(d['work']),
            'NEKO_GAL_GEN_IMG': str(d['gen']),
            'NEKO_GAL_CAST_IMG': str(d['cast']),
            'NEKO_GAL_TEMPLATES': str(static_vn / 'scripts' / 'templates.json'),
            'NEKO_GAL_NEKO_SRC': str(_REPO),
            'NEKO_GAL_USER_ROOT': _user_root(),
            'NEKO_GAL_PAGE': 'http://127.0.0.1:%d/' % port,
            'PYTHONIOENCODING': 'utf-8',
            'NEKO_GAL_HOST_TOKEN': _HOST_TOKEN,
            'NEKO_GAL_UPSTREAM': 'http://127.0.0.1:%d' % port,
        })
        env.update(_music_synth_env())
        port_file = d['root'] / ('gen_service.%d.port' % os.getpid())
        try:
            port_file.unlink()
        except OSError:
            pass
        flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        try:
            log = open(d['root'] / 'gen_service.log', 'ab')
            cwd = _SERVICE_DIR if _SERVICE_DIR.is_dir() else d['root']
            _proc = subprocess.Popen(_service_command(port_file), cwd=str(cwd), env=env,
                                     stdout=log, stderr=subprocess.STDOUT, creationflags=flags)
        except OSError as e:
            logger.warning('gal theater: gen service failed to start: %s', e)
            return False
        logger.info('gal theater: gen service started pid=%s', _proc.pid)
        _gen_port = 0
        for _ in range(80):
            if _proc.poll() is not None:
                return False
            try:
                _gen_port = int(port_file.read_text(encoding='utf-8').strip() or 0)
            except (OSError, ValueError):
                _gen_port = 0
            if _gen_port and _port_open(_gen_port):
                return True
            time.sleep(0.25)
        logger.warning('gal theater: gen service not ready in time; stopping it')
        _stop_service()
        return False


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
    from utils.internal_http_client import internal_service_event_hooks
    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=5.0), trust_env=False,
                                 event_hooks=internal_service_event_hooks()) as client:
        return await client.request(method, url, content=body, headers=headers)


def _relay(resp):
    keep = {k: v for k, v in resp.headers.items() if k.lower().startswith('x-')}
    keep['Cache-Control'] = resp.headers.get('cache-control') or 'no-store'
    return Response(content=resp.content, status_code=resp.status_code,
                    media_type=resp.headers.get('content-type') or 'application/json', headers=keep)


# ---------------------------------------------------------------- 页面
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
    url = 'http://127.0.0.1:%d' % _gen_port + path + (('?' + request.url.query) if request.url.query else '')
    try:
        resp = await _forward(request.method, url, body, {'Content-Type': 'application/json', 'Accept': '*/*',
                                                          _TOKEN_HEADER: _HOST_TOKEN}, timeout)
    except httpx.HTTPError:
        return JSONResponse({'ok': False, 'reason': 'gen_unavailable'}, status_code=503)
    return _relay(resp)


# ---------------------------------------------------------------- 她自己说一句（M54：她写的剧本好了 / 想问能不能写）
@router.post('/gal-host/say')
async def gal_host_say(request: Request):
    """Generation-service callback (token + loopback only): the character voices a hint.

    Goes through the same proactive-message path as plugin push_message(ai_behavior='respond').
    """
    import hmac
    if (not hmac.compare_digest(request.headers.get('X-Gal-Host-Token', ''), _HOST_TOKEN)
            or (request.client and request.client.host not in ('127.0.0.1', '::1'))):
        return JSONResponse({'ok': False, 'reason': 'forbidden'}, status_code=403)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    text = str((body or {}).get('text') or '').strip()[:800]
    if not text:
        return JSONResponse({'ok': False, 'reason': 'text_required'}, status_code=400)
    if _say_hook is None:
        return JSONResponse({'ok': False, 'reason': 'no_session'}, status_code=409)
    try:
        name = await _say_hook(text)
        if not name:
            return JSONResponse({'ok': False, 'reason': 'no_session'}, status_code=409)
        return JSONResponse({'ok': True, 'lanlan': name})
    except Exception as e:  # noqa: BLE001
        logger.warning('gal theater: say failed: %s', e)
        return JSONResponse({'ok': False, 'reason': type(e).__name__}, status_code=500)


# ---------------------------------------------------------------- 接到主程序
# Set by the app layer (web_app.py): async (text) -> character name or None.
# The router must not import app.* itself (module layering).
_say_hook = None


def register_gal_theater(app, *, say=None):
    """Mount the media dirs and routes; never raises (the curtain is optional)."""
    global _say_hook
    _say_hook = say
    try:
        root = _data_root()
        for sub in (('images', 'gen'), ('images', 'cast')):
            root.joinpath(*sub).mkdir(parents=True, exist_ok=True)
        app.mount('/static/vn/assets/gen', StaticFiles(directory=str(root / 'images' / 'gen'), check_dir=False),
                  name='gal_media_gen')
        app.mount('/static/vn/assets/cast', StaticFiles(directory=str(root / 'images' / 'cast'), check_dir=False),
                  name='gal_media_cast')
    except Exception as e:  # noqa: BLE001
        logger.warning('gal theater: media dirs unavailable, curtain media disabled: %s', e)
    app.include_router(router)


__all__ = ['register_gal_theater', 'ensure_service', 'router']
