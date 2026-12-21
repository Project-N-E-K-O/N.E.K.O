# -*- coding: utf-8 -*-
"""Theater stage media: scene backgrounds, music, illustrations and expression bindings.

An in-process part of the Numeric v2 theater. ``main_routers.numeric_theater_stage``
creates one ``StageMediaService`` per process and serves it under
``/api/theater-numeric/stage/*``; long jobs (image requests, ACE-Step music) run on the
service's own worker threads, and the routes call the short synchronous entry points
through ``asyncio.to_thread``.

Model use: the text model is the user's conversation slot (``utils.llm_client``), the
image model is the one set under the main app's API settings
(``utils.image_generation``), music comes from the music_synth plugin. Nothing is
generated until the user agrees once per source (see ``sources.py``). Keys are never
logged or returned, and prompt bodies are never returned: they stay in the media index
(a later regeneration reuses them) but every response that hands a result or an index
entry to the page is cleaned by ``scene_media._public_media()``.

Data lives under ``theater_root(config_manager) / "stage"``:
  sources.json       the user's source choices
  expr_bindings/     per-model expression bindings
  media/             generated images / music and their index.json
  scene_bgm/         ACE-Step work files (removed after each run)
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path

from services.theater.paths import theater_root
from utils import plugin_host_state

from .expr_binding import ExprBindingMixin
from .scene_media import SceneCGMixin, SceneMediaMixin, SourceDisabled
from .sources import SourcesMixin

logger = logging.getLogger(__name__)

# Per-request output cap. Some providers (DeepSeek) reject more than 8192.
DEFAULT_MAX_OUTPUT_TOKENS = 8192
MODEL_SLOT = 'conversation'


class _Reply(object):
    """Model reply: content, model, usage and finish_reason."""
    __slots__ = ('content', 'model', 'usage', 'finish_reason')

    def __init__(self, content, model, usage=None):
        self.content, self.model, self.usage, self.finish_reason = content, model, usage, None

    def __str__(self):
        return self.content


def find_music_synth(user_root, *, honor_env_overrides=None):
    """ACE-Step environment of the music_synth plugin, or {} when it is missing.

    Resolves the active installation from ``plugin_host_state.json`` (e.g.
    ``.neko-plugin-installations/plugins/.g/<8hex>/music_synth``) and falls back
    to the legacy flat ``.neko-plugin-installations/plugins/music_synth`` path
    when ``plugin_host_state.json`` is missing or valid without an active entry.
    Fails closed (returns ``{}``) when ``plugin_host_state.json`` exists on disk
    but is corrupt or unsupported.
    Its paths come from its own data/config.json (compute_root / envs_dir / synth_python).
    Returns {'plugin_dir', 'worker', 'python', 'root'}; without the plugin music is unavailable.
    """
    if not user_root:
        return {}
    root = Path(user_root)
    plugin = None
    worker = None
    for candidate in plugin_host_state.find_active_user_plugin_dirs(
        root, 'music_synth', honor_env_overrides=honor_env_overrides
    ):
        workers_dir = candidate / 'workers'
        w = workers_dir / 'ace_worker.py'
        if (
            plugin_host_state.is_symlink_or_reparse_point(workers_dir)
            or plugin_host_state.is_symlink_or_reparse_point(w)
        ):
            continue
        try:
            w.resolve(strict=False).relative_to(candidate.resolve(strict=False))
        except (OSError, ValueError):
            continue
        if w.is_file():
            plugin = candidate
            worker = w
            break
    if plugin is None or worker is None:
        return {}
    cfg = {}
    for p in (root / 'plugins' / 'music_synth' / 'data' / 'config.json', plugin / 'data' / 'config.json'):
        try:
            loaded = json.loads(p.read_text(encoding='utf-8'))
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
    return {'plugin_dir': str(plugin), 'worker': str(worker), 'python': str(py), 'root': ace.as_posix()}


class StageMediaService(SourcesMixin, SceneMediaMixin, SceneCGMixin, ExprBindingMixin):
    """Paths, the model-call gate and the media / binding mixins."""

    def __init__(self, config_manager_getter, *, max_output_tokens=DEFAULT_MAX_OUTPUT_TOKENS):
        self._get_config_manager = config_manager_getter
        self.max_output_tokens = int(max_output_tokens)
        self.lock = threading.RLock()

    def log(self, line):
        logger.info('theater stage: %s', line)

    def config_manager(self):
        """The main app's config manager (resolved on every use)."""
        return self._get_config_manager()

    # ------------------------------------------------------------ paths
    @property
    def data_dir(self):
        return str(Path(theater_root(self.config_manager())) / 'stage')

    @property
    def media_dir(self):
        return os.path.join(self.data_dir, 'media')

    @property
    def index_file(self):
        return os.path.join(self.media_dir, 'index.json')

    @property
    def prefs_file(self):
        return os.path.join(self.data_dir, 'sources.json')

    @property
    def bind_dir(self):
        return os.path.join(self.data_dir, 'expr_bindings')

    @property
    def ace_work(self):
        return os.path.join(self.data_dir, 'scene_bgm')

    def ace_settings(self):
        """music_synth's ACE-Step environment ({} when the plugin is missing)."""
        try:
            user_root = str(getattr(self.config_manager(), 'app_docs_dir', '') or '')
        except Exception:  # noqa: BLE001
            return {}
        return find_music_synth(user_root, honor_env_overrides=True)

    # ------------------------------------------------------------ chat model
    def chat_model_config(self):
        """Conversation-slot model config, or None when it is not configured (key in memory only)."""
        try:
            config = self.config_manager().get_model_api_config(MODEL_SLOT) or {}
        except Exception:  # noqa: BLE001
            return None
        model, base_url = config.get('model'), config.get('base_url')
        if not (model and base_url):
            return None
        return {'model': model, 'base_url': base_url, 'api_key': config.get('api_key') or '',
                'provider_type': config.get('provider_type') or 'openai_compatible',
                **({'api_protocol': config['api_protocol']} if config.get('api_protocol') else {})}

    def _call_real_model(self, messages, allowed=None, **options):
        """Call the conversation-slot model through a global gate.

        Many scene cards / illustration prompts can arrive at once and providers answer
        429 quickly: at most 2 concurrent requests, at least 1.2 s apart, and a 429 is
        retried with backoff (up to 3 times). ``allowed()`` (the caller's consent check)
        is asked right before every request, after the gate, spacing and backoff waits.
        """
        gate = self.__dict__.setdefault('_model_gate', threading.BoundedSemaphore(2))
        pace = self.__dict__.setdefault('_model_pace', {'t': 0.0, 'lk': threading.Lock()})
        last_err = None
        attempts = 4
        for attempt in range(attempts):
            with gate:
                with pace['lk']:
                    # Monotonic time: a system clock that jumps backwards must not turn the
                    # spacing into a long wait while pace['lk'] is held (every other scene
                    # card would queue behind it). The 1.2 s spacing itself is unchanged.
                    now = time.monotonic()
                    wait = pace['t'] + 1.2 - now
                    if wait > 0:
                        time.sleep(wait)
                    # The release time, not the time before the sleep: recording the pre-sleep
                    # reading (while two calls may run together) let the next call start only
                    # ~0.1 s after this one and lose the 1.2 s spacing.
                    pace['t'] = time.monotonic()
                if allowed is not None and not allowed():
                    raise SourceDisabled()
                try:
                    return self._call_real_model_raw(messages, **options)
                except RuntimeError as e:
                    if 'model_http_429' not in str(e):
                        raise
                    last_err = e
            # Back off only when another attempt follows: the last failure must return at
            # once instead of delaying the error (and the caller's own fallback) by 10 s.
            if attempt < attempts - 1:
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
        config = self.chat_model_config()
        if not config:
            raise RuntimeError('model_not_configured')
        from utils.llm_client import create_chat_llm
        from utils.token_tracker import set_call_type
        # Tagged like the other theater calls, so token accounting can tell stage media apart.
        set_call_type('theater_stage_media')
        max_tokens = min(int(options.get('max_tokens') or self.max_output_tokens), self.max_output_tokens)
        # Only role and content go out; the callers built and framed each message.
        payload = [{k: m.get(k) for k in ('role', 'content')} for m in messages]
        client = None
        try:
            client = create_chat_llm(model=config['model'], base_url=config['base_url'],
                                     # A keyless endpoint must not inherit a process-wide key.
                                     api_key=config.get('api_key') or '',
                                     provider_type=config.get('provider_type'),
                                     api_protocol=config.get('api_protocol'),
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


def shutdown():
    """Kill every ACE / ffmpeg process tree the stage started (app shutdown)."""
    from .scene_media import kill_children
    kill_children()


def startup():
    """Undo a previous shutdown() when the app starts again in the same process."""
    from .scene_media import allow_children
    allow_children()


__all__ = ['StageMediaService', 'find_music_synth', 'shutdown', 'startup']
