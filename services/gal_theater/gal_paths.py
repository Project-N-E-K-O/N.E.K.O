# -*- coding: utf-8 -*-
"""Path table for the GAL curtain generation service.

Every location can be overridden by an environment variable; the router
(main_routers/gal_theater_router.py) sets them when it starts the service.

  NEKO_GAL_HOME       fallback root for the defaults below
  NEKO_GAL_DATA       service data (asset-source choice, expression bindings, music work dir)
  NEKO_GAL_NEKO_SRC   main app source root (read-only: model config, parent-death guard)
  NEKO_GAL_UPSTREAM   main app address (default http://127.0.0.1:48911)
  NEKO_GAL_USER_ROOT  main app user storage root (read-only: core_config.json)
  NEKO_GAL_GEN_IMG    generated backgrounds / illustrations / music (served at /static/vn/assets/gen/)
  NEKO_GAL_CAST_IMG   character reference sheets (served at /static/vn/assets/cast/)
  NEKO_GAL_ACE_*      ACE-Step environment of the music_synth plugin; empty means no scene music
"""
import os

_HERE = os.path.dirname(os.path.abspath(__file__))


def _env(name, default):
    v = os.environ.get(name)
    return v if v else default


HOME = _env('NEKO_GAL_HOME', os.path.dirname(_HERE))
DATA = _env('NEKO_GAL_DATA', os.path.join(HOME, 'gen_workspace'))
# Main app source root: two levels above services/gal_theater.
NEKO_SRC = _env('NEKO_GAL_NEKO_SRC', os.path.dirname(os.path.dirname(_HERE)))
UPSTREAM = _env('NEKO_GAL_UPSTREAM', 'http://127.0.0.1:48911')
# Main app user storage root (read-only); passed in by the router (ConfigManager.app_docs_dir).
USER_ROOT = _env('NEKO_GAL_USER_ROOT', '')
# Generated media and character reference sheets are user data; the router mounts
# these two directories at /static/vn/assets/gen and /static/vn/assets/cast.
GEN_IMG = _env('NEKO_GAL_GEN_IMG', os.path.join(DATA, 'images', 'gen'))
CAST_IMG = _env('NEKO_GAL_CAST_IMG', os.path.join(DATA, 'images', 'cast'))

# Scene music uses the ACE-Step environment of the music_synth plugin. The router looks
# the plugin up and passes these in; when it is missing they stay empty and music is off.
ACE_PY = _env('NEKO_GAL_ACE_PY', '')
ACE_PLUGIN_DIR = _env('NEKO_GAL_ACE_PLUGIN', '')
ACE_WORKER = os.path.join(ACE_PLUGIN_DIR, 'workers', 'ace_worker.py') if ACE_PLUGIN_DIR else ''
ACE_ROOT = _env('NEKO_GAL_ACE_ROOT', '')
ACE_WORK = _env('NEKO_GAL_ACE_WORK', os.path.join(DATA, 'scene_bgm'))


def use_system_proxy():
    """Route external requests through the Windows system proxy when no proxy is set.

    The main app may run with NO_PROXY=*, which leaves this child unable to reach an
    overseas image API. Only in this process: if the environment has no proxy but the
    system proxy is enabled and reachable, use it for external hosts; loopback still
    connects directly. A proxy set explicitly for a scheme is kept (only a missing
    scheme gets the system proxy), and so are the user's direct-connect hosts in NO_PROXY.
    """
    missing = [scheme for scheme in ('http', 'https')
               if not (os.environ.get(scheme.upper() + '_PROXY') or os.environ.get(scheme + '_proxy'))]
    if not missing:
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
        # NO_PROXY=* (set by the main app) is what this replaces; other hosts the user
        # listed for direct connection stay on the list.
        loopback = ['localhost', '127.0.0.1', '::1']
        listed = os.environ.get('NO_PROXY') or os.environ.get('no_proxy') or ''
        hosts = [h.strip() for h in listed.split(',') if h.strip() and h.strip() != '*']
        no_proxy = ','.join(dict.fromkeys(loopback + hosts))
        for k in ('NO_PROXY', 'no_proxy'):
            os.environ[k] = no_proxy
        for scheme in missing:
            os.environ[scheme.upper() + '_PROXY'] = os.environ[scheme + '_proxy'] = url
        return url
    except Exception:  # noqa: BLE001
        return None
