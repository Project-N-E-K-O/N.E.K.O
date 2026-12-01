# -*- coding: utf-8 -*-
"""Path table for the GAL theater add-on (M45).

Every directory can be overridden by an environment variable; when unset, the external demo (_demo_env) locations are used so the 3200 setup keeps working.
The plugin (neko_gal_theater) sets these variables to its own directories when it starts the service.

  NEKO_GAL_HOME      add-on root (contains app/, data/, actions/, presets/); _demo_env in the demo
  NEKO_GAL_APP       web root (index.html + static/vn/...); _demo_env/yui_demo in the demo
  NEKO_GAL_DATA      user data (saved stories, progress, voice cache, expression bindings...); _demo_env/gen_workspace in the demo
  NEKO_GAL_NEKO_SRC  main app source root (read-only, for model config / memory)
  NEKO_GAL_UPSTREAM  main app address (default http://127.0.0.1:48911)
  NEKO_GAL_ACE_*     ACE-Step environment from the singing plugin (for background music; no music is generated without it)
  NEKO_GAL_PYENV     Python used for full-body captures (with playwright)
"""
import os

_HERE = os.path.dirname(os.path.abspath(__file__))


def _env(name, default):
    v = os.environ.get(name)
    return v if v else default


HOME = _env('NEKO_GAL_HOME', os.path.dirname(_HERE))
APP = _env('NEKO_GAL_APP', os.path.join(HOME, 'yui_demo'))
DATA = _env('NEKO_GAL_DATA', os.path.join(HOME, 'gen_workspace'))
STATIC_VN = os.path.join(APP, 'static', 'vn')
ASSETS = os.path.join(STATIC_VN, 'assets')
NEKO_SRC = _env('NEKO_GAL_NEKO_SRC', os.path.dirname(os.path.dirname(_HERE)))   # 主程序源码根（services/gal_theater 的上两级）
UPSTREAM = _env('NEKO_GAL_UPSTREAM', 'http://127.0.0.1:48911')
# 主程序的用户存储根（config/characters.json、记忆；只读）
USER_ROOT = _env('NEKO_GAL_USER_ROOT', '')   # 由主程序路由传入（ConfigManager.app_docs_dir）
# 生成的背景 / 插图、角色三视图：属于用户数据。URL 仍是 /static/vn/assets/gen|cast/…（桥按这两个目录托管）
GEN_IMG = _env('NEKO_GAL_GEN_IMG', os.path.join(ASSETS, 'gen'))
CAST_IMG = _env('NEKO_GAL_CAST_IMG', os.path.join(ASSETS, 'cast'))
ACTIONS_LIB = os.path.join(HOME, 'actions', 'library.json')
PRESETS = os.path.join(HOME, 'presets', 'catalog.json')
PYENV = _env('NEKO_GAL_PYENV', os.path.join(HOME, 'pyenv', 'Scripts', 'python.exe'))
TOOLS = _HERE

# 场景配乐用「为她而唱」插件（music_synth）的 ACE-Step 环境；没装插件时这些为空，配乐生成自动关闭。
# 路由（gal_theater_router）会在主程序的插件目录里找插件，把这几项通过环境变量传进来。
ACE_PY = _env('NEKO_GAL_ACE_PY', '')
ACE_PLUGIN_DIR = _env('NEKO_GAL_ACE_PLUGIN', '')
ACE_WORKER = os.path.join(ACE_PLUGIN_DIR, 'workers', 'ace_worker.py') if ACE_PLUGIN_DIR else ''
ACE_ROOT = _env('NEKO_GAL_ACE_ROOT', '')
ACE_WORK = _env('NEKO_GAL_ACE_WORK', os.path.join(DATA, 'scene_bgm'))


def use_system_proxy():
    """M50: the main app is started via start_noproxy (NO_PROXY=*), so the generation subprocess bypasses proxies and cannot reach overseas image APIs.
    In this process only: if no proxy is configured in the environment but the Windows system proxy is enabled and reachable, route external requests through it; local addresses still connect directly."""
    if os.environ.get('HTTPS_PROXY') or os.environ.get('https_proxy'):
        return None
    try:
        import socket
        import urllib.request
        server = (urllib.request.getproxies_registry() or {}).get('https') or \
            (urllib.request.getproxies_registry() or {}).get('http')
        if not server:
            return None
        hp = server.split('://', 1)[-1].rstrip('/')
        host, port = hp.rsplit(':', 1)
        with socket.create_connection((host, int(port)), timeout=0.8):
            pass
        url = server if '://' in server else 'http://' + server
        for k in ('NO_PROXY', 'no_proxy'):
            os.environ[k] = 'localhost,127.0.0.1,::1'
        for k in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy'):
            os.environ[k] = url
        return url
    except Exception:  # noqa: BLE001
        return None
