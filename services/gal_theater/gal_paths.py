# -*- coding: utf-8 -*-
"""小剧场 GAL 外挂的路径表（M45）。

所有目录都可以用环境变量改；没设时用外置 demo（_demo_env）原来的位置，3200 那套照旧能跑。
插件（neko_gal_theater）启动服务时会把这些变量设成插件自己的目录。

  NEKO_GAL_HOME      外挂根目录（含 app/、data/、actions/、presets/）；demo 下就是 _demo_env
  NEKO_GAL_APP       网页根目录（index.html + static/vn/…）；demo 下是 _demo_env/yui_demo
  NEKO_GAL_DATA      用户数据（保存的剧本、进度、语音缓存、表情绑定…）；demo 下是 _demo_env/gen_workspace
  NEKO_GAL_NEKO_SRC  主程序源码根（读模型配置 / 记忆用，只读）
  NEKO_GAL_UPSTREAM  主程序地址（默认 http://127.0.0.1:48911）
  NEKO_GAL_ACE_*     「为她而唱」的 ACE-Step 环境（背景配乐用；没有就不生成配乐）
  NEKO_GAL_PYENV     截全身图用的 Python（带 playwright）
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
    """M50：主程序用 start_noproxy 起（NO_PROXY=*），生成服务子进程跟着不走代理，连不上境外图像接口。
    只在本进程里：环境里没配代理、而 Windows 系统代理开着且端口能连上时，外网请求走系统代理，本机地址照旧直连。"""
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
