# -*- coding: utf-8 -*-
"""GAL curtain generation service: scene backgrounds, music, illustrations, expression bindings.

A small local HTTP service the main app starts on demand (see
main_routers/gal_theater_router.py). It binds to 127.0.0.1 on an OS-assigned port,
answers only requests that carry the per-run token from NEKO_GAL_HOST_TOKEN, and exits
when the main app does (--parent-pid).

Model use: the text model is the user's conversation slot, the image model is the one
set under the main app's API settings, music comes from the music_synth plugin. Without
--allow-model-calls every generating request answers 403. Keys and prompt bodies are
never logged or returned.

Endpoints (all under /theater-gen):
  GET  /health
  GET  /sources                 POST /sources
  GET  /media                   POST /media
  GET  /media/<md-id>           POST /cg
  GET  /expr-binding/<mb-key>   POST /expr-binding/<mb-key>
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import re
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Imported as services.gal_theater.gen_service (packaged launcher, tests) the siblings
# come from the package; run from source as a script (python -I gen_service.py) they are
# top-level modules next to this file.
if __package__:
    from . import gal_paths
    from . import gen_scene_media
    from .gen_expr_binding import ExprBindingMixin
    from .gen_scene_media import SceneCGMixin, SceneMediaMixin
    from .gen_sources import SourcesMixin
else:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import gal_paths  # noqa: E402
    import gen_scene_media  # noqa: E402
    from gen_expr_binding import ExprBindingMixin  # noqa: E402
    from gen_scene_media import SceneCGMixin, SceneMediaMixin  # noqa: E402
    from gen_sources import SourcesMixin  # noqa: E402

BIND_HOST = '127.0.0.1'
DEFAULT_PORT = 0   # 0 = let the OS pick a free port (written to --port-file)
DEFAULT_UPSTREAM = os.environ.get('NEKO_GAL_UPSTREAM') or 'http://127.0.0.1:48911'
# Per-request output cap. Some providers (DeepSeek) reject more than 8192; raise it with
# --max-output-tokens for providers that allow more.
DEFAULT_MAX_OUTPUT_TOKENS = 8192
API_PREFIX = '/theater-gen'
NEKO_SRC = gal_paths.NEKO_SRC


class _Reply(object):
    """Model reply: content, model, usage and finish_reason."""
    __slots__ = ('content', 'model', 'usage', 'finish_reason')

    def __init__(self, content, model, usage=None):
        self.content, self.model, self.usage, self.finish_reason = content, model, usage, None

    def __str__(self):
        return self.content


def _json_bytes(obj):
    return json.dumps(obj, ensure_ascii=False).encode('utf-8')


def host_of(base_url):
    """Hostname of base_url only (for /health; never the full URL)."""
    try:
        return urllib.parse.urlparse(str(base_url)).hostname or None
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------- service core

class GenService(SourcesMixin, SceneMediaMixin, SceneCGMixin, ExprBindingMixin):
    """Model config snapshot, the model-call gate and the media / binding mixins."""

    def __init__(self, *, root, allow_model_calls, model_slot, upstream, logger=None,
                 max_output_tokens=DEFAULT_MAX_OUTPUT_TOKENS):
        self.root = root                  # user storage root (read-only: config)
        self.allow_model_calls = bool(allow_model_calls)
        self.max_output_tokens = int(max_output_tokens)
        self.model_slot = model_slot
        self.upstream = upstream.rstrip('/')
        self.log = logger or (lambda line: None)
        self.lock = threading.RLock()
        self._cm = None
        self._model_config = None
        # In-memory snapshot of the user's model and names; never written anywhere.
        self._user_profile = None
        self._profile_captured = False

    def capture_user_profile(self):
        """Read the model config and character / player names from the user's storage root.

        The API key stays in _model_config (memory only); the profile keeps the model name,
        host and names for /health and illustration prompts.
        """
        with self.lock:   # main() captures in the background while requests may capture lazily
            return self._capture_user_profile()

    def _capture_user_profile(self):
        gal_paths.ensure_main_app_importable()
        profile = {'catgirl_name': None, 'player_name': None,
                   'model': None, 'host': None, 'model_configured': False}
        model_config = None
        cm = self.config_manager()
        try:
            config = cm.get_model_api_config(self.model_slot) or {}
        except Exception:  # noqa: BLE001
            config = {}
        model, base_url = config.get('model'), config.get('base_url')
        if model and base_url:
            model_config = {'model': model, 'base_url': base_url, 'api_key': config.get('api_key') or '',
                            'provider_type': config.get('provider_type') or 'openai_compatible'}
            profile.update(model=model, host=host_of(base_url), model_configured=True)
        try:
            from services.theater.numeric_v2_identity import numeric_v2_authoring_names
            names = numeric_v2_authoring_names(cm) or {}
            profile['catgirl_name'] = names.get('catgirl_name')
            profile['player_name'] = names.get('player_name')
        except Exception:  # noqa: BLE001
            pass
        self._user_profile = profile
        self._profile_captured = True
        if model_config is not None:
            self._model_config = model_config
        return dict(profile)

    def authoring_names(self):
        """Character / player names from the in-memory snapshot ('' when unknown).

        An unknown name stays empty: no placeholder enters cache keys or prompts.
        """
        profile = self._user_profile or {}
        return {'catgirl_name': profile.get('catgirl_name') or '',
                'player_name': profile.get('player_name') or ''}

    def make_config_manager(self):
        """ConfigManager of the main app (replaceable in tests)."""
        gal_paths.ensure_main_app_importable()
        from utils.config_manager import ConfigManager
        return ConfigManager()

    def config_manager(self):
        """The one ConfigManager this service uses (created on first use)."""
        with self.lock:
            if self._cm is None:
                self._cm = self.make_config_manager()
            return self._cm

    def health(self):
        profile = self._user_profile or {}
        return {
            'ok': True,
            'model_configured': bool(self._model_config),
            'model': profile.get('model'),
            'model_host': profile.get('host') or host_of((self._model_config or {}).get('base_url') or ''),
            'catgirl': profile.get('catgirl_name'),
            'player': profile.get('player_name'),
            'allow_model_calls': self.allow_model_calls,
            'profile_captured': self._profile_captured,
        }

    def _call_real_model(self, messages, **options):
        """Call the conversation-slot model (OpenAI-compatible) through a global gate.

        Many scene cards / illustration prompts can arrive at once and providers answer
        429 quickly: at most 2 concurrent requests, at least 1.2 s apart, and a 429 is
        retried with backoff (up to 3 times).
        """
        gate = self.__dict__.setdefault('_model_gate', threading.BoundedSemaphore(2))
        pace = self.__dict__.setdefault('_model_pace', {'t': 0.0, 'lk': threading.Lock()})
        last_err = None
        for attempt in range(4):
            with gate:
                with pace['lk']:
                    wait = pace['t'] + 1.2 - time.time()
                    if wait > 0:
                        time.sleep(wait)
                    pace['t'] = time.time()
                try:
                    return self._call_real_model_raw(messages, **options)
                except RuntimeError as e:
                    if 'model_http_429' not in str(e):
                        raise
                    last_err = e
            time.sleep(2.5 * (attempt + 1))
        raise last_err

    def _call_real_model_raw(self, messages, **options):
        """One request through the repo's chat client (utils.llm_client.create_chat_llm).

        Provider specifics (thinking switches via MODELS_EXTRA_BODY_MAP, the token-limit
        field via get_token_limit_field, Anthropic endpoints) are resolved there. No SDK
        retries: 429 is retried by _call_real_model's gate. Errors become
        RuntimeError('model_http_<status>' / 'model_timeout' / 'model_unreachable' /
        'model_bad_response'); prompts and keys are never logged.
        """
        config = self._model_config
        if not config:
            raise RuntimeError('model_not_configured')
        gal_paths.ensure_main_app_importable()
        from utils.llm_client import create_chat_llm
        max_tokens = min(int(options.get('max_tokens') or self.max_output_tokens), self.max_output_tokens)
        payload = [{'role': m.get('role'), 'content': m.get('content')} for m in messages]
        client = None
        try:
            client = create_chat_llm(model=config['model'], base_url=config['base_url'],
                                     # A keyless endpoint must not inherit a process-wide key.
                                     api_key=config.get('api_key') or '',
                                     provider_type=config.get('provider_type'),
                                     max_completion_tokens=max_tokens, timeout=180, max_retries=0)
            # Inputs are length-capped at the HTTP entry points (scene text <= 600 chars,
            # lines <= 120 chars, shot / reason <= 300 chars), and the system prompts are constants.
            response = client.invoke(payload)  # noqa: LLM_INPUT_BUDGET
        except Exception as error:  # noqa: BLE001
            name, status = type(error).__name__, getattr(error, 'status_code', None)
            if isinstance(status, int):
                self.log('model http %s (%s)' % (status, name))
                raise RuntimeError('model_http_%s' % status) from None
            if isinstance(error, TimeoutError) or 'Timeout' in name:
                raise RuntimeError('model_timeout') from None
            if 'Connection' in name or isinstance(error, OSError):
                raise RuntimeError('model_unreachable') from None
            self.log('model call failed (%s)' % name)
            raise RuntimeError('model_bad_response') from None
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:  # noqa: BLE001
                    pass
        content = getattr(response, 'content', None)
        if content is not None and not isinstance(content, str):
            raise RuntimeError('model_bad_response')
        meta = getattr(response, 'response_metadata', None) or {}
        usage = meta.get('token_usage') if isinstance(meta, dict) else None
        usage = usage if isinstance(usage, dict) else {}
        reply_usage = {k: usage.get(k) for k in ('prompt_tokens', 'completion_tokens', 'total_tokens')
                       if isinstance(usage.get(k), int)}
        reply = _Reply(content or '', config['model'], reply_usage)
        reply.finish_reason = meta.get('finish_reason') if isinstance(meta, dict) else None
        return reply


# ---------------------------------------------------------------- HTTP

# Only the main process that spawned this service knows the token (passed via
# NEKO_GAL_HOST_TOKEN); every request must carry it. Without it any web page could
# drive the service through simple cross-origin requests to 127.0.0.1.
SERVICE_TOKEN = os.environ.get('NEKO_GAL_HOST_TOKEN', '')
TOKEN_HEADER = 'X-Gal-Service-Token'
_MEDIA_ID = re.compile(re.escape(API_PREFIX) + r'/media/(md-[a-f0-9]+)')
_BIND_KEY = re.compile(re.escape(API_PREFIX) + r'/expr-binding/(mb-[a-z0-9]+)')


class Handler(BaseHTTPRequestHandler):
    server_version = 'NekoGenService/1'
    protocol_version = 'HTTP/1.1'

    def log_message(self, fmt, *args):
        pass

    def _authorized(self):
        # Compared as bytes: compare_digest raises TypeError on non-ASCII str input.
        got = (self.headers.get(TOKEN_HEADER) or '').encode('utf-8', 'surrogateescape')
        if not SERVICE_TOKEN or not hmac.compare_digest(got, SERVICE_TOKEN.encode('utf-8')):
            self._json(403, {'ok': False, 'reason': 'forbidden'})
            return False
        return True

    def _json_post(self):
        ctype = (self.headers.get('Content-Type') or '').split(';', 1)[0].strip().lower()
        if ctype != 'application/json':
            self._json(415, {'ok': False, 'reason': 'json_required'})
            return False
        return True

    @property
    def svc(self):
        return self.server.service

    def _json(self, status, obj):
        body = _json_bytes(obj)
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)
        self.server.record('%s %s %s', self.command, self.path, status)

    def _body(self):
        try:
            size = int(self.headers.get('Content-Length') or 0)
        except ValueError:
            size = 0
        if size <= 0:
            return {}
        try:
            return json.loads(self.rfile.read(size).decode('utf-8', 'replace')) or {}
        except ValueError:
            return {}

    def do_GET(self):
        if not self._authorized():
            return
        path = self.path.split('?', 1)[0]
        if path == API_PREFIX + '/health':
            self._json(200, self.svc.health())
            return
        if path == API_PREFIX + '/sources':
            self._json(*self.svc.sources_get())
            return
        if path == API_PREFIX + '/media':
            self._json(*self.svc.media_list())
            return
        match = _MEDIA_ID.fullmatch(path)
        if match:
            self._json(*self.svc.media_status(match.group(1)))
            return
        match = _BIND_KEY.fullmatch(path)
        if match:
            self._json(*self.svc.expr_binding_get(match.group(1)))
            return
        self._json(404, {'ok': False, 'reason': 'gen_route_not_allowed'})

    def do_POST(self):
        if not self._authorized() or not self._json_post():
            return
        path = self.path.split('?', 1)[0]
        if path == API_PREFIX + '/sources':
            self._json(*self.svc.sources_put(self._body()))
            return
        if path == API_PREFIX + '/media':
            self._json(*self.svc.media_start(self._body()))
            return
        if path == API_PREFIX + '/cg':
            self._json(*self.svc.cg_start(self._body()))
            return
        match = _BIND_KEY.fullmatch(path)
        if match:
            self._json(*self.svc.expr_binding_put(match.group(1), self._body()))
            return
        self._json(404, {'ok': False, 'reason': 'gen_route_not_allowed'})


class GenServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, service, log_sink=None):
        super().__init__(addr, Handler)
        self.service = service
        self._sink = log_sink

    def record(self, fmt, *args):
        if callable(self._sink):
            self._sink(fmt % args if args else fmt)


# ---------------------------------------------------------------- CLI

def build_parser():
    ap = argparse.ArgumentParser(description='GAL curtain generation service')
    ap.add_argument('--port', type=int, default=DEFAULT_PORT)
    ap.add_argument('--root', default=gal_paths.USER_ROOT,
                    help='user storage root (read-only: config)')
    ap.add_argument('--upstream', default=DEFAULT_UPSTREAM)
    ap.add_argument('--port-file', default='', help='write the bound port here (use with --port 0)')
    ap.add_argument('--allow-model-calls', action='store_true',
                    help='allow real model calls (refused by default)')
    ap.add_argument('--max-output-tokens', type=int, default=DEFAULT_MAX_OUTPUT_TOKENS,
                    help='per-request output token cap (provider limit, default 8192)')
    ap.add_argument('--model-slot', default='conversation')
    ap.add_argument('--quiet', action='store_true')
    ap.add_argument('--parent-pid', type=int, default=0,
                    help='exit when this process exits (the main app passes its own pid)')
    return ap


def _watch_parent(parent_pid, on_gone):
    """Exit with the main app even when it is killed and its atexit hook never runs.

    Uses the repo's parent-death guard: a handle wait on Windows, stdin EOF (the
    parent holds our stdin pipe) and a ppid poll on POSIX. Returns the armed
    mechanisms; an empty tuple means nothing could be armed.
    """
    if not parent_pid:
        return ()
    if NEKO_SRC not in sys.path:
        sys.path.insert(0, NEKO_SRC)   # from source the child runs with -I: utils/ is not on the path
    try:
        from utils import parent_guard
    except ImportError:
        return ()
    guard = parent_guard.install(on_gone, parent_pid=int(parent_pid))
    return guard.mechanisms


def main(argv=None):
    args = build_parser().parse_args(argv)

    def say(line):
        print(line, flush=True)

    def _parent_gone(mechanism):
        say('gen_service: main app is gone (%s), exiting' % mechanism)
        gen_scene_media.kill_children()   # ACE / ffmpeg must not keep the GPU busy
        os._exit(0)   # serve_forever may be mid-request; nothing here needs a graceful flush
    # Armed first, so a main app that dies while we are still starting is noticed too.
    _watch_parent(args.parent_pid, _parent_gone)
    gal_paths.use_system_proxy()   # external image APIs only; loopback stays direct

    service = GenService(
        root=args.root,
        allow_model_calls=args.allow_model_calls,
        max_output_tokens=args.max_output_tokens,
        model_slot=args.model_slot,
        upstream=args.upstream,
        logger=None if args.quiet else say,
    )
    # Bind and publish the port first: the parent waits for the port file, and reading the
    # user's config (ConfigManager, services.theater) can take long on a cold start.
    server = GenServer((BIND_HOST, args.port), service, log_sink=None if args.quiet else say)
    host, port = server.server_address[:2]
    if args.port_file:
        # Port 0 asks the OS for a free port; the parent reads it from here.
        tmp = args.port_file + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write(str(port))
        os.replace(tmp, args.port_file)   # never a half-written port
    say('gen_service listening on http://%s:%d  model_calls=%s'
        % (host, port, 'allowed' if args.allow_model_calls else 'blocked'))

    def _capture():
        try:
            service.capture_user_profile()
        except Exception as e:  # noqa: BLE001  - retried lazily on the first model call
            say('gen_service: model config unavailable (%s)' % type(e).__name__)
    threading.Thread(target=_capture, name='gal-capture-profile', daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        gen_scene_media.kill_children()
    return 0


if __name__ == '__main__':
    sys.exit(main())
