# -*- coding: utf-8 -*-
"""GAL curtain for the built-in theater: generation-service host and media mounts.

The numeric theater itself (stories, sessions, input, memory archive) is unchanged.
This module only adds, next to it:

* media: ``/static/vn/assets/gen`` (stored under the user's theater data root, not the
  program directory);
* ``/theater-gen/*``: forwarded to the generation service (scene backgrounds,
  illustrations, music, asset sources, per-model expression bindings).

The generation service changes its own storage-root environment at runtime, so it
runs as a separate child process bound to 127.0.0.1 on an OS-assigned port. It is
started on the first ``/theater-gen/*`` request from a local page, every request to
it carries a per-run token only this process knows, and it stops (with the ACE /
ffmpeg processes it started) when the main process exits.
In packaged builds the child is the launcher itself with ``--neko-gal-gen-service``.

Register with ``register_gal_theater(app)`` before ``app.mount('/static', ...)``.
"""
from __future__ import annotations

import atexit
import logging
import os
import re
import secrets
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

# Per-run token shared only with the child process; every forwarded request carries it.
_HOST_TOKEN = secrets.token_hex(16)
_TOKEN_HEADER = 'X-Gal-Service-Token'
_gen_port = 0
_REPO = Path(__file__).resolve().parent.parent
_SERVICE_DIR = _REPO / 'services' / 'gal_theater'

router = APIRouter(tags=['gal-theater'])
# Seconds to wait for a starting child to publish its port (cold starts import the
# config manager and the theater package); override with NEKO_GAL_START_TIMEOUT.
_DEFAULT_START_TIMEOUT = 90.0


def _start_timeout() -> float:
    try:
        value = float(os.environ.get('NEKO_GAL_START_TIMEOUT') or _DEFAULT_START_TIMEOUT)
    except ValueError:
        value = _DEFAULT_START_TIMEOUT
    return min(max(value, 5.0), 600.0)


# ---------------------------------------------------------------- paths
def _data_root() -> Path:
    try:
        from utils.config_manager import get_config_manager
        from services.theater.paths import theater_root
        return (Path(theater_root(get_config_manager())) / 'gal').absolute()
    except Exception:  # noqa: BLE001
        # Absolute, so the mounts here and the child (which runs from _SERVICE_DIR)
        # use the same directory and the same port file.
        return (Path('data') / 'theater' / 'gal').absolute()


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
            loaded = _json.loads(p.read_text(encoding='utf-8'))
        except Exception:  # noqa: BLE001
            continue
        if isinstance(loaded, dict):   # a non-object file is skipped like a missing one
            cfg = loaded
            break
    compute = str(cfg.get('compute_root') or '').strip()
    if not compute:
        return {}
    envs = Path(str(cfg.get('envs_dir') or '').strip() or (Path(compute) / 'envs'))
    # A venv / conda env keeps its interpreter in Scripts\python.exe on Windows, bin/python elsewhere.
    default_py = (envs / 'ddsp' / 'Scripts' / 'python.exe') if os.name == 'nt' else (envs / 'ddsp' / 'bin' / 'python')
    py = Path(str(cfg.get('synth_python') or '').strip() or default_py)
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
    args = ['--port', '0', '--port-file', str(port_file), '--allow-model-calls', '--quiet',
            '--parent-pid', str(os.getpid())]
    if _is_packaged():
        # The packaged launcher dispatches this flag to gen_service.main (see launcher.py).
        return [sys.executable, '--neko-gal-gen-service', *args]
    return [sys.executable, '-I', str(_SERVICE_DIR / 'gen_service.py'), *args]


def _dirs():
    root = _data_root()
    d = {'root': root, 'work': root / 'workspace', 'gen': root / 'images' / 'gen'}
    for p in d.values():
        p.mkdir(parents=True, exist_ok=True)
    return d


# ---------------------------------------------------------------- generation-service child process
_proc = None
_port_file = None
# A child that is starting: requests arriving meanwhile wait on this event instead of
# holding _proc_lock, so the lock is only ever held for short bookkeeping.
_starting = None
_proc_lock = threading.Lock()


def _port_open(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex(('127.0.0.1', port)) == 0


def _kill_tree(p):
    """Kill the child's descendants (ACE / ffmpeg, a venv launcher's real python)."""
    try:
        import psutil
        kids = psutil.Process(p.pid).children(recursive=True)
    except Exception:  # noqa: BLE001
        return
    for kid in kids:
        try:
            kid.kill()
        except Exception:  # noqa: BLE001
            pass


def _stop_service():
    """Stop the child and everything it started; remove its port file."""
    global _proc, _gen_port, _port_file
    p, _proc, _gen_port = _proc, None, 0
    port_file, _port_file = _port_file, None
    if p is not None and p.poll() is None:
        # On Windows terminate() is TerminateProcess: the child runs no cleanup of its
        # own, so its process tree is taken down from here first.
        _kill_tree(p)
        try:
            p.terminate()
            p.wait(5)
        except Exception:  # noqa: BLE001
            try:
                p.kill()
                p.wait(5)   # reap it, so no orphan keeps running
            except Exception:  # noqa: BLE001
                pass
    if port_file is not None:
        try:
            port_file.unlink()
        except OSError:
            pass


def _remove_stale_port_files(root):
    """Remove port files left by main processes that are gone (killed before atexit ran)."""
    try:
        import psutil
    except ImportError:
        return
    for path in root.glob('gen_service.*.port'):
        try:
            pid = int(path.name.split('.')[1])
        except (IndexError, ValueError):
            continue
        if pid != os.getpid() and not psutil.pid_exists(pid):
            try:
                path.unlink()
            except OSError:
                pass


def _live_port():
    """Port of a running, reachable child, or 0. Call with _proc_lock held."""
    if _proc is not None and _proc.poll() is None and _gen_port:
        # A busy child can miss one short probe; only a child that stays
        # unreachable is replaced, so other requests' long calls survive.
        for attempt in range(3):
            if _port_open(_gen_port):
                return _gen_port
            if _proc.poll() is not None:
                break
            if attempt < 2:
                time.sleep(0.2)
    return 0


def _spawn_service_child():
    """Start a new child; returns (proc, port_file) or None. Call with _proc_lock held."""
    global _proc, _port_file
    if not _is_packaged() and not (_SERVICE_DIR / 'gen_service.py').is_file():
        logger.warning('gal theater: services/gal_theater/gen_service.py missing')
        return None
    try:
        d = _dirs()
    except OSError as e:
        logger.warning('gal theater: data dirs unavailable: %s', e)
        return None
    port = _main_port()
    env = dict(os.environ)
    env.pop('NEKO_STORAGE_SELECTED_ROOT', None)   # the service resolves the user's root itself
    env.update({
        'NEKO_GAL_HOME': str(d['root']),
        'NEKO_GAL_DATA': str(d['work']),
        'NEKO_GAL_GEN_IMG': str(d['gen']),
        'NEKO_GAL_NEKO_SRC': str(_REPO),
        'NEKO_GAL_USER_ROOT': _user_root(),
        'PYTHONIOENCODING': 'utf-8',
        'NEKO_GAL_HOST_TOKEN': _HOST_TOKEN,
        'NEKO_GAL_UPSTREAM': 'http://127.0.0.1:%d' % port,
    })
    env.update(_music_synth_env())
    port_file = d['root'] / ('gen_service.%d.port' % os.getpid())
    _remove_stale_port_files(d['root'])
    try:
        port_file.unlink()
    except OSError:
        pass
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    log = None
    try:
        log = open(d['root'] / 'gen_service.log', 'ab')
        cwd = _SERVICE_DIR if _SERVICE_DIR.is_dir() else d['root']
        # stdin is a pipe only this process holds: if the main app is killed (atexit
        # never runs) the child sees EOF; on Windows it waits on our process handle,
        # and under the launcher it also shares the launcher's kill-on-close Job.
        _proc = subprocess.Popen(_service_command(port_file), cwd=str(cwd), env=env, stdin=subprocess.PIPE,
                                 stdout=log, stderr=subprocess.STDOUT, creationflags=flags)
    except OSError as e:
        logger.warning('gal theater: gen service failed to start: %s', e)
        return None
    finally:
        if log is not None:
            log.close()   # the child has its own handle; keeping ours leaked one per restart
    _port_file = port_file
    logger.info('gal theater: gen service started pid=%s', _proc.pid)
    return _proc, port_file


def _wait_ready(proc, port_file, timeout):
    """Poll (without any lock) until the child publishes a listening port; 0 on failure."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return 0
        try:
            port = int(port_file.read_text(encoding='utf-8').strip() or 0)
        except (OSError, ValueError):
            port = 0
        if port and _port_open(port):
            return port
        time.sleep(0.25)
    return 0


def ensure_service() -> int:
    """Start the generation service if needed; return its ready port, or 0 if unavailable.

    Runs in a worker thread (asyncio.to_thread). Only one caller starts a child; the
    wait for its port happens outside _proc_lock and concurrent callers wait on the
    same event, so a slow cold start never serialises every request behind the lock
    (each waiting request still occupies one worker thread until the start ends).
    """
    global _gen_port, _starting
    with _proc_lock:
        port = _live_port()
        if port:
            return port
        event = _starting
        if event is None:
            # Anything else left from an earlier attempt (port not listening, exited)
            # is stopped before a new child is started: at most one service per main process.
            _stop_service()
            started = _spawn_service_child()
            if started is None:
                return 0
            proc, port_file = started
            event = _starting = threading.Event()
            owner = True
        else:
            owner = False
    timeout = _start_timeout()
    if not owner:
        event.wait(timeout + 5)
        with _proc_lock:
            return _gen_port if (_proc is not None and _proc.poll() is None) else 0
    port = 0
    try:
        port = _wait_ready(proc, port_file, timeout)
    finally:
        with _proc_lock:
            if _proc is proc:
                if port:
                    _gen_port = port
                else:
                    if proc.poll() is None:
                        logger.warning('gal theater: gen service not ready in %.0f s; stopping it '
                                       '(raise NEKO_GAL_START_TIMEOUT for slow machines)', timeout)
                    _stop_service()
            elif port:
                port = 0   # replaced meanwhile
            _starting = None
            event.set()
    return port


atexit.register(_stop_service)


# ---------------------------------------------------------------- only local pages may use it
def _origin_ok(request: Request) -> bool:
    origin = request.headers.get('origin') or request.headers.get('referer') or ''
    if not origin:
        return False
    try:
        from main_routers.system_router._shared import _get_allowed_local_origins, _normalize_origin_value
        return _normalize_origin_value(origin) in _get_allowed_local_origins(request)
    except Exception:  # noqa: BLE001
        return bool(re.match(r'^https?://(127\.0\.0\.1|localhost)(:\d+)?(/|$)', origin))


def _read_ok(request: Request) -> bool:
    """GETs (which may start the child) only from the app's own pages or local clients.

    Same rule as the main app's other local resources (main_routers.local_access):
    a cross-site / same-site fetch, or a foreign Origin / Referer, is refused. A
    same-origin page GET carries ``Sec-Fetch-Site: same-origin`` and usually no Origin;
    a native local client sends neither and is allowed (it can reach 127.0.0.1 anyway).
    """
    try:
        from main_routers.local_access import validate_local_browser_request
        return validate_local_browser_request(request) is None
    except Exception:  # noqa: BLE001
        site = (request.headers.get('sec-fetch-site') or '').strip().lower()
        if site and site not in ('same-origin', 'none'):
            return False
        if request.headers.get('origin') or request.headers.get('referer'):
            return _origin_ok(request)
        return True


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


async def _run(fn):
    import asyncio
    return await asyncio.to_thread(fn)


# ---------------------------------------------------------------- forwarding
@router.api_route('/theater-gen/{rest:path}', methods=['GET', 'POST'])
async def theater_gen(rest: str, request: Request):
    path = '/theater-gen/' + rest
    if '..' in rest:
        return JSONResponse({'ok': False, 'reason': 'bad_path'}, status_code=400)
    if request.method == 'POST' and not _origin_ok(request):
        return JSONResponse({'ok': False, 'reason': 'csrf_validation_failed'}, status_code=403)
    if request.method == 'GET' and not _read_ok(request):
        return JSONResponse({'ok': False, 'reason': 'csrf_validation_failed'}, status_code=403)
    # Use the port that passed the readiness check (read under _proc_lock), never the
    # global again: a concurrent restart may have reset it while the body is read.
    gen_port = await _run(ensure_service)
    if not gen_port:
        return JSONResponse({'ok': False, 'reason': 'gen_unavailable'}, status_code=503)
    body = await request.body() if request.method == 'POST' else None
    url = 'http://127.0.0.1:%d' % gen_port + path + (('?' + request.url.query) if request.url.query else '')
    headers = {'Accept': '*/*', _TOKEN_HEADER: _HOST_TOKEN}
    if request.headers.get('content-type'):
        # Pass the page's own type through, so the service's JSON check stays meaningful.
        headers['Content-Type'] = request.headers['content-type']
    try:
        resp = await _forward(request.method, url, body, headers, 30.0)
    except httpx.HTTPError:
        return JSONResponse({'ok': False, 'reason': 'gen_unavailable'}, status_code=503)
    return _relay(resp)


# ---------------------------------------------------------------- app wiring
def register_gal_theater(app):
    """Mount the media dirs and routes; never raises (the curtain is optional)."""
    try:
        root = _data_root()
        root.joinpath('images', 'gen').mkdir(parents=True, exist_ok=True)
        app.mount('/static/vn/assets/gen', StaticFiles(directory=str(root / 'images' / 'gen'), check_dir=False),
                  name='gal_media_gen')
    except Exception as e:  # noqa: BLE001
        logger.warning('gal theater: media dirs unavailable, curtain media disabled: %s', e)
    app.include_router(router)


__all__ = ['register_gal_theater', 'ensure_service', 'router']
