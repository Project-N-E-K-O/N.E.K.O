# -*- coding: utf-8 -*-
"""S2 generation service: a local HTTP service that turns "one description" into an installable story package.

Runs in the source copy's .venv (the workshop depends on source-side modules such as pydantic):
  python gen_service.py ^
      --allow-model-calls --max-calls-per-job 20

Safety and quota rules:
  - Listens only on 127.0.0.1:3210;
  - **Without --allow-model-calls, job creation always returns 403**; the model is never called behind your back;
  - Only one job at a time (otherwise 409 gen_busy);
  - Each job has a hard call limit and aborts when exceeded;
  - Keys / base_url / prompt bodies are never logged or returned in responses;
  - Generation uses the conversation slot (same as playback); override with --model-slot.

Endpoints (see docs/theater-gen-plan-20261122.md section 4, S2):
  GET  /theater-gen/health
  POST /theater-gen/jobs
  GET  /theater-gen/jobs/{id}
  POST /theater-gen/jobs/{id}/install
  POST /theater-gen/jobs/{id}/resume
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# The service modules import each other as top-level names (gen_story, gal_paths ...).
# In a packaged build they live in the compiled ``services.gal_theater`` package, so
# alias those names before the sibling imports below; from source the directory is
# simply put on sys.path.
if '__compiled__' in globals() or getattr(sys, 'frozen', False):
    import importlib.abc as _iabc
    import importlib.util as _iutil

    _SIBLINGS = frozenset(('gal_paths', 'gen_image_quality', 'gen_memory', 'gen_story', 'gen_saved',
                           'gen_progress', 'gen_scene_media', 'gen_expr_binding', 'gen_story_assets',
                           'gen_talk', 'gen_sources', 'gen_her_works', 'gen_cast', 'action_match',
                           'capture_fullbody'))

    class _SiblingAlias(_iabc.MetaPathFinder, _iabc.Loader):
        """Resolve a bare sibling name to the compiled services.gal_theater module."""

        def find_spec(self, name, path=None, target=None):
            return _iutil.spec_from_loader(name, self) if name in _SIBLINGS else None

        def create_module(self, spec):
            import importlib
            return importlib.import_module('services.gal_theater.' + spec.name)

        def exec_module(self, module):
            pass

    sys.meta_path.insert(0, _SiblingAlias())
else:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from gen_story import StoryGenMixin  # noqa: E402  M5 剧情图生成
try:  # M16 口型：在启动时导入（运行中会切到隔离存储根，之后再 import 可能失败）
    from pypinyin import pinyin as _py, Style as _Style  # noqa: E402
    _pinyin = (_py, _Style)
except Exception:  # noqa: BLE001
    _pinyin = None
from gen_scene_media import SceneMediaMixin, SceneCGMixin
from gen_saved import SavedStoryMixin  # noqa: E402  M21 剧本收藏 + 语音预热
from gen_progress import ProgressMixin  # noqa: E402  M26 游玩进度（存档 / 已读 / CG / 结局，按剧本分开）
from gen_expr_binding import ExprBindingMixin  # noqa: E402  M34 任意模型的表情绑定
from gen_story_assets import StoryAssetsMixin  # noqa: E402  M23 剧本素材一次备齐
from gen_talk import TalkMixin  # noqa: E402  M41 剧本里的自由对话
from gen_sources import SourcesMixin  # noqa: E402  M52 素材来源（图像接口 / 为她而唱 / 自己上传）
from gen_her_works import HerWorksMixin  # noqa: E402  M54 她自己写的剧本（节日 / 生日礼物、记忆 GAL）
from gen_cast import CastMixin  # noqa: E402  M25 角色卡（主程序数据 + 三视图）  # noqa: E402  M10 场景背景图 + BGM

BIND_HOST = '127.0.0.1'
DEFAULT_PORT = 0   # 0 = let the OS pick a free port (written to --port-file)
DEFAULT_UPSTREAM = os.environ.get('NEKO_GAL_UPSTREAM') or 'http://127.0.0.1:48911'
DEFAULT_MAX_CALLS = 20
TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_MAX_INPUT_TOKENS = 24000
# 单次输出 token 上限。DeepSeek 系列硬上限就是 8192，工坊会请求 16000，必须在这里收口；
# 换成上限更高的供应商（如 step-3.5-flash）时可用 --max-output-tokens 放宽。
# M22：推理模型会把大半预算花在 reasoning 上，8192 有时仍不够写完整大纲，
# 此时 _json_call 会放大预算重试一次，并用 repair_json 截断修复，不会丢节点（实测 6/6 完整）。
DEFAULT_MAX_OUTPUT_TOKENS = 8192
API_PREFIX = '/theater-gen'

import gal_paths  # noqa: E402  M45 路径可配置
PROXY = gal_paths.use_system_proxy()  # noqa: E402  M50 外网（图像接口）走系统代理，本机直连
class _Reply(object):
    """Model reply (content / model / usage); same fields as the workshop SDK's ModelReply.

    The curtain's media / illustration calls must not depend on the workshop SDK, which
    packaged builds do not ship (build workflows exclude services.theater_workshop).
    """
    __slots__ = ('content', 'model', 'usage', 'finish_reason')

    def __init__(self, content, model, usage=None):
        self.content, self.model, self.usage, self.finish_reason = content, model, usage, None

    def __str__(self):
        return self.content


def _to_workshop_reply(reply):
    """Convert a _Reply into the workshop SDK's ModelReply at the workshop callback boundary.

    ModelAgent.call_llm only reads .content from SDK ModelReply instances; any other object is
    treated as the content itself and rejected (workshop_model_response_invalid). This path
    already runs inside the workshop, so the SDK is importable here.
    """
    if not isinstance(reply, _Reply):
        return reply
    out = _workshop('sdk').ModelReply(reply.content, reply.model, reply.usage)
    if reply.finish_reason is not None:
        object.__setattr__(out, 'finish_reason', reply.finish_reason)
    return out


def _workshop(sub):
    """M45: newer main app versions moved the story workshop from services/theater_workshop to top-level theater_workshop -- accept both layouts."""
    import importlib
    try:
        return importlib.import_module('theater_workshop.' + sub)
    except ImportError:
        return importlib.import_module('services.theater_workshop.' + sub)

NEKO_SRC = gal_paths.NEKO_SRC
DEMO_ENV = gal_paths.HOME
GEN_WS = gal_paths.DATA
TTS_DISK_CACHE = os.path.join(GEN_WS, 'tts_cache')   # M14：台词语音磁盘缓存（按 模型|音色|文本 的哈希）

JOB_STATES = ('queued', 'framing', 'writing', 'compiling', 'ready',
              'installing', 'installed', 'failed')

# 按篇幅估算的模型调用次数（README：N 幕约 2N+3 次）
ESTIMATED_CALLS = {'short': 15, 'standard': 23, 'long': 35}


# ---------------------------------------------------------------- 工具

def _now():
    return time.time()


def _json_bytes(obj):
    return json.dumps(obj, ensure_ascii=False).encode('utf-8')


def host_of(base_url):
    """Extract only the hostname from base_url (for /health diagnostics, without path or scheme details)."""
    try:
        parsed = urllib.request.urlparse(str(base_url))
        return parsed.hostname or None
    except Exception:
        return None


def _inject_authoring_names(config_manager, names):
    """Make numeric_v2_authoring_names(cm) return the given snapshot instead of reading from the isolated root.

    Only affects the config_manager instance passed to the workshop (the module-level function is temporarily replaced and restored right after);
    no source files are modified and other processes are unaffected.
    """
    try:
        import services.theater.numeric_v2_identity as identity

        original = identity.numeric_v2_authoring_names

        def patched(*args, **kwargs):
            return {'catgirl_name': names.get('catgirl_name') or '角色',
                    'player_name': names.get('player_name') or '你'}

        identity.numeric_v2_authoring_names = patched
        config_manager._gen_authoring_names_patch = original
        return original
    except Exception:
        return None


def _restore_authoring_names(config_manager):
    """Restore the module function temporarily replaced by _inject_authoring_names."""
    original = getattr(config_manager, '_gen_authoring_names_patch', None)
    if original is None:
        return
    try:
        import services.theater.numeric_v2_identity as identity
        identity.numeric_v2_authoring_names = original
    except Exception:
        pass
    try:
        delattr(config_manager, '_gen_authoring_names_patch')
    except Exception:
        pass


def redact(text, secrets):
    """Replace known secrets (key/base_url) so logs and responses never contain the originals."""
    out = str(text)
    for secret in secrets:
        if secret and len(str(secret)) >= 4:
            out = out.replace(str(secret), '***')
    return out


class _FakeStoryBuilder(object):
    """For trial imports: build a valid framework outline (character names taken from the provided snapshot).

    Same origin as the implementation in gen_probe.py, but kept as a separate copy so the service does not depend on the probe script.
    """

    CEILINGS = ('guarded', 'cooperative', 'trusted')

    def __init__(self, names, chapters=3):
        self.catgirl = names.get('catgirl_name') or '角色'
        self.player = names.get('player_name') or '你'
        self.chapters = chapters

    def outline(self):
        stages, states, chapters = [], [], []
        for i in range(self.chapters):
            stages.append({
                'chapter_index': i + 1,
                'stage_ceiling': self.CEILINGS[min(i, len(self.CEILINGS) - 1)],
                'address_state': ('introduced_in_scene' if i == 0
                                  else 'known_from_prior_scene'),
                'known_player_facts': ([] if i == 0
                                       else ['%s已经说明来意' % self.player]),
                'allowed_behaviors': ['保持礼貌并核对事实'],
                'forbidden_behaviors': ['把未来的承诺当成已经兑现'],
                'progress_opportunity': '%s拿出旧物，提供核对的机会。' % self.catgirl,
                'reset_reason': '',
            })
            states.append({
                'chapter_index': i + 1,
                'catgirl_state': '%s身体状态正常，记得已经成立的核对事实。'
                                 % self.catgirl,
                'player_state': '%s身体状态正常，尚未预设新的选择。' % self.player,
                'environment_state': '环境：便利店及其已经建立的物品状态不变。',
                'acting_contract': {
                    'cognition_state': 'normal',
                    'memory_state': 'available',
                    'self_reference_mode': 'persona_allowed',
                    'persona_scope': 'full',
                    'dialogue_policy': 'required',
                    'assertable_self_facts': [],
                    'allowed_behaviors': ['核对已经展示的旧物'],
                    'forbidden_behaviors': ['虚构未发生的共同经历'],
                },
                'continuity_from_previous': ([] if i == 0
                                             else ['旧照片仍在%s手里' % self.catgirl]),
                'scene_boundaries': ['不得把%s展示旧物的职责转交给玩家'
                                     % self.catgirl],
            })
            chapters.append({
                'title': '第 %d 章' % (i + 1),
                'narrative': ('雨声落在便利店的玻璃上，一张写着日期的旧收据摊在台面。'
                              '新的线索会改变两人的理解，但本章的冲突还没有结束。'),
                'narrative_focus': '旧收据上的日期把当年的误会引向可以核对的线索。',
                'expected_turns': 4,
                'opening_scene': '雨声落在便利店的玻璃上，写着日期的旧收据摊在台面。',
                'entry_bridge': ('' if i == 0
                                 else '雨声渐缓，门口的灯在下一次整点亮起。'),
                'transition_goal': '核对当前记录后，引出下一份可以交叉验证的证据。',
                'completion_facts': [{
                    'id': 'receipt_date_verified',
                    'description': '当前旧收据上的日期已经完成核对。',
                    'value_type': 'bool',
                    'target_value': True,
                    'visibility': 'public',
                }],
                'exit_plan': {
                    'trigger_fact': '当前旧收据上的日期已经完成核对。',
                    'trigger_fact_ids': ['receipt_date_verified'],
                    'proposal_owner': 'catgirl',
                    'proposal': '继续核对下一份记录。',
                    'player_decision': '是否现在继续核对。',
                    'fallback_offer': ('下一份记录准备好了。要现在一起核对吗？'
                                       if i < self.chapters - 1 else ''),
                    'accept_input': ('（把下一份记录移到台面）好，我们继续。'
                                     if i < self.chapters - 1 else ''),
                    'preserve_facts': ['当年离开的原因仍待解'],
                    'carry_props': ['dated_receipt'],
                },
                'ordered_goals': [{
                    'owner': 'catgirl',
                    'delivery_type': 'catgirl_action',
                    'description': '%s把写着日期的旧收据放到台面。' % self.catgirl,
                    'evidence_mode': 'semantic',
                    'anchors': [],
                    'sources': ['opening'],
                }],
                'catgirl_situation': '%s掌握旧收据，既想弄清真相又担心被隐瞒。'
                                     % self.catgirl,
            })
        return {
            'world': {
                'background': '雨夜的便利店与一张写着日期的旧收据。',
                'rules': ['旧物上的信息必须用现实证据交叉确认。'],
                'core_mystery': '当年的分别是否源于一场被隐瞒的误会。',
                'core_conflict': '两人都想要真相，却害怕再次被抛下。',
                'invitation': '雨还没停，檐下那盏灯又亮了……要跟我过去看看吗？',
            },
            'story_protagonist': {
                'identity': '%s，便利店夜班店员。' % self.catgirl,
                'secret_or_wound': '她一直以为玩家当年不告而别。',
                'motivation': '确认玩家是否值得再次信任。',
            },
            'player_role': {
                'identity': '%s，雨夜来避雨的常客。' % self.player,
                'entry_reason': '避雨时发现了与当年那张收据有关的线索。',
                'intervention_capacity': '可以调查旧物、兑现承诺并决定是否留下。',
            },
            'relationship': '多年未联系、仍保留旧日误会的旧识',
            'tone': ['克制', '温柔', '雨夜怀旧'],
            'relationship_arc': {
                'opening_relationship': '多年未联系、仍保留旧日误会的旧识',
                'long_term_direction': '通过核对旧收据和兑现承诺逐步重建信任。',
                'stages': stages,
            },
            'character_state_arc': {
                'stages': states,
                'ending_stage': {
                    'catgirl_state': '%s保留已经核对过的记忆。' % self.catgirl,
                    'player_state': '%s保留已经作出的选择。' % self.player,
                    'environment_state': '环境：雨停后已经整理完成的便利店现场。',
                    'acting_contract': {
                        'cognition_state': 'normal',
                        'memory_state': 'available',
                        'self_reference_mode': 'persona_allowed',
                        'persona_scope': 'full',
                        'dialogue_policy': 'required',
                        'assertable_self_facts': [],
                        'allowed_behaviors': ['承接已经核对过的旧物事实'],
                        'forbidden_behaviors': ['重新询问已确认的身份'],
                    },
                    'continuity_from_previous': ['旧收据上的日期已经由%s核对'
                                                 % self.catgirl],
                    'scene_boundaries': ['不得把这个结局演成初次相遇'],
                },
            },
            'key_props': [{
                'id': 'dated_receipt',
                'name': '写着日期的旧收据',
                'purpose': '核对当年的离开时间',
                'states': [{
                    'chapter_index': 1,
                    'owner': 'catgirl',
                    'state': '由%s保管，纸面日期可直接核对' % self.catgirl,
                }],
            }],
            'mainline_chapters': chapters,
            'ending': {
                'type': 'normal',
                'title': '带着理解分别',
                'summary': '真相揭开了一半。',
                'opening_scene': '雨停之后，摊开的旧收据留在便利店台面。',
                'entry_bridge': '最后一张收据核对完毕，雨声终于停了。',
            },
        }


def _prompt_payload(content):
    """Restore a workshop request prompt into a field dict (self-contained, no dependency on tests/)."""
    text = str(content)
    sections = {
        label: json.loads(payload)
        for label, payload in re.findall(
            r"======以下为([^\n=]+)======\n(.*?)\n======以上为\1======",
            text, re.DOTALL)
    }
    if not sections:
        return json.loads(text[text.index('{'):])
    merged = {}
    for data in sections.values():
        for key, value in data.items():
            if key in merged and isinstance(merged[key], dict) and isinstance(value, dict):
                merged[key] = {**merged[key], **value}
            else:
                merged[key] = value
    return merged


class Job(object):
    """State machine for one generation job."""

    def __init__(self, description, title, length_preset, use_memory,
                 tone, boundaries, max_calls):
        self.job_id = 'gen-' + uuid.uuid4().hex[:12]
        self.created_at = _now()
        self.updated_at = self.created_at
        self.state = 'queued'
        self.error = None
        self.project_id = None
        self.story_id = None
        self.package_title = None
        self.json_bytes = None
        self.calls = 0
        self.max_calls = max_calls
        # estimated_total：按篇幅估算的模型调用次数（short 2N+3=15，standard 2*10+3=23）
        self.estimated_total = ESTIMATED_CALLS.get(length_preset, 15)
        self.usage = {'calls': 0, 'input_tokens': 0, 'output_tokens': 0,
                      'estimated_total': self.estimated_total}
        self.progress = {'stage': 'queued', 'done': 0, 'total': 0}
        self.events = []

        self.description = description
        self.title = title
        self.length_preset = length_preset
        self.use_memory = use_memory
        self.tone = tone or []
        self.boundaries = boundaries or []

        self.resume_generation = 1   # 每次 resume 递增，用于取消旧线程
        self.cancel_token = False

    def note(self, stage, done=None, total=None):
        self.state = stage if stage in JOB_STATES else self.state
        self.progress['stage'] = stage
        if done is not None:
            self.progress['done'] = done
        if total is not None:
            self.progress['total'] = total
        self.touch()
        self.events.append({'at': _now(), 'stage': stage,
                            'done': self.progress['done'],
                            'total': self.progress['total']})

    def touch(self):
        self.updated_at = _now()

    def public(self):
        out = {
            'job_id': self.job_id,
            'state': self.state,
            'progress': dict(self.progress),
            'usage': dict(self.usage),
            'max_calls': self.max_calls,
            'created_at': self.created_at,
            'updated_at': self.updated_at,
        }
        if self.story_id:
            out['story_id'] = self.story_id
        if self.package_title:
            out['title'] = self.package_title
        if self.error:
            out['error'] = dict(self.error)
        return out


# ---------------------------------------------------------------- 服务核心

class GenService(HerWorksMixin, SourcesMixin, TalkMixin, StoryGenMixin, SceneMediaMixin, SceneCGMixin, SavedStoryMixin, StoryAssetsMixin, CastMixin, ProgressMixin, ExprBindingMixin):
    """Ties together the workshop, memory, and runtime import."""

    def __init__(self, *, root, allow_model_calls, max_calls_per_job,
                 max_input_tokens, model_slot, upstream, logger=None,
                 fake_model=False, max_output_tokens=DEFAULT_MAX_OUTPUT_TOKENS):
        self.root = root                  # 用户的存储根（只读：记忆与 config）
        # --fake-model：用本地脚本化模型走完整链路，**绝无真实网络调用**。
        # 它同时也允许创建任务（否则 403），因为不消耗任何额度。
        self.fake_model = bool(fake_model)
        self.allow_model_calls = bool(allow_model_calls) or self.fake_model
        self._last_atmosphere = {}
        self.max_calls_per_job = int(max_calls_per_job)
        self.max_input_tokens = int(max_input_tokens)
        self.max_output_tokens = int(max_output_tokens)
        self.model_slot = model_slot
        self.upstream = upstream.rstrip('/')
        self.log = logger or (lambda line: None)

        self.jobs = {}
        self.lock = threading.RLock()
        self.active_job_id = None
        self._model_config = None
        self._secrets = []
        self._tokens = None             # CSRF 令牌，只在内存
        self._catgirl = None
        self._workshop_ok = None

        # B1：从**用户默认根**捕获的创作身份快照（只存内存，绝不写隔离根）
        #   {'catgirl_name': str, 'player_name': str, 'model': str,
        #    'host': str, 'model_configured': bool}
        self._user_profile = None
        self._profile_captured = False
        self._matcher_cache = None
        self._matcher_loaded = False

        # 隔离的工作区：工坊项目不写进用户的存储根
        self.workspace_root = os.path.join(GEN_WS, 'root')
        self.anchor_root = os.path.join(GEN_WS, 'anchor')

    # ---- 环境准备 ----
    # ---- B1：读取用户真实配置（在切到隔离根之前）----
    def capture_user_profile(self):
        """Read model config and authoring names from the **user's default storage root**; results are kept in memory only.

        Must be called **before** prepare_storage_root(): once
        NEKO_STORAGE_SELECTED_ROOT is set, ConfigManager points at the isolated workspace,
        which has no user core_config, so the model would fall back to factory defaults (B1).

        Only 4 fields are taken; api_key is stored separately in _model_config;
        this snapshot is **never** written to the isolated root, to disk, or to logs.
        """
        if NEKO_SRC not in sys.path:
            sys.path.insert(0, NEKO_SRC)

        # 关键：临时清掉隔离环境变量，确保这次读到的是用户默认根
        saved = {}
        for key in ('NEKO_STORAGE_SELECTED_ROOT', 'NEKO_STORAGE_ANCHOR_ROOT'):
            if key in os.environ:
                saved[key] = os.environ.pop(key)

        profile = {'catgirl_name': None, 'player_name': None,
                   'model': None, 'host': None, 'model_configured': False}
        model_config = None
        try:
            # 用可替换的工厂，单测里注入假实现（绝不碰真实用户配置）
            cm = self.make_config_manager()

            try:
                config = cm.get_model_api_config(self.model_slot) or {}
            except Exception:
                config = {}
            model = config.get('model')
            base_url = config.get('base_url')
            api_key = config.get('api_key')
            provider_type = config.get('provider_type') or 'openai_compatible'
            if model and base_url:
                model_config = {
                    'model': model,
                    'base_url': base_url,
                    'api_key': api_key or '',
                    'provider_type': provider_type,
                    'max_input_tokens': self.max_input_tokens,
                }
                profile['model'] = model
                profile['host'] = host_of(base_url)
                profile['model_configured'] = True

            try:
                from services.theater.numeric_v2_identity import \
                    numeric_v2_authoring_names
                names = numeric_v2_authoring_names(cm) or {}
                profile['catgirl_name'] = names.get('catgirl_name')
                profile['player_name'] = names.get('player_name')
            except Exception:
                # 名字读不到时回落到 config/characters.json 的「当前猫娘」
                try:
                    import gen_memory
                    profile['catgirl_name'] = gen_memory.read_current_catgirl(
                        cm.app_docs_dir)
                except Exception:
                    pass
        finally:
            os.environ.update(saved)

        self._user_profile = profile
        self._profile_captured = True
        if model_config is not None:
            self._model_config = model_config
            self._secrets = [model_config['base_url'],
                             model_config.get('api_key') or '',
                             model_config['model']]
        return dict(profile)

    def authoring_names(self):
        """Authoring names for the workshop (from the in-memory snapshot, not read from the isolated root)."""
        profile = self._user_profile or {}
        return {
            'catgirl_name': profile.get('catgirl_name') or '角色',
            'player_name': profile.get('player_name') or '你',
        }

    def prepare_storage_root(self):
        """Set environment variables so ConfigManager points at the isolated root (user storage untouched)."""
        for path in (self.workspace_root, self.anchor_root):
            parent = os.path.dirname(path)
            if parent and not os.path.isdir(parent):
                os.makedirs(parent)
            if not os.path.isdir(path):
                os.makedirs(path)
        os.environ['NEKO_STORAGE_SELECTED_ROOT'] = self.workspace_root
        os.environ['NEKO_STORAGE_ANCHOR_ROOT'] = self.anchor_root

    def make_config_manager(self):
        """Create a ConfigManager pointing at the isolated root.

        Unit tests can replace this with a fake so the user's real storage root is **never** touched.
        """
        if NEKO_SRC not in sys.path:
            sys.path.insert(0, NEKO_SRC)
        from utils.config_manager import ConfigManager
        return ConfigManager()

    def load_model_config(self):
        """Read the conversation slot; the key stays in memory only."""
        if NEKO_SRC not in sys.path:
            sys.path.insert(0, NEKO_SRC)
        cm = self.make_config_manager()
        config = cm.get_model_api_config(self.model_slot) or {}
        model = config.get('model')
        base_url = config.get('base_url')
        api_key = config.get('api_key')
        provider_type = config.get('provider_type') or 'openai_compatible'
        if not (model and base_url):
            self._model_config = None
            return None
        self._model_config = {
            'model': model,
            'base_url': base_url,
            'api_key': api_key or '',
            'provider_type': provider_type,
            'max_input_tokens': self.max_input_tokens,
        }
        # 记录需要脱敏的值（绝不写日志）
        self._secrets = [base_url, api_key or '', model]
        return {'model': model, 'provider_type': provider_type}

    def health(self):
        workshop = 'unavailable'
        try:
            _workshop('host')
            workshop = 'ok'
        except Exception:
            workshop = 'unavailable'

        catgirl = None
        # 优先用默认根的内存快照（B1）；只有没捕获过才回落到调用方给的 root
        if self._user_profile:
            catgirl = self._user_profile.get('catgirl_name')
        if not catgirl:
            try:
                if NEKO_SRC not in sys.path:
                    sys.path.insert(0, NEKO_SRC)
                import gen_memory  # 同目录模块
                catgirl = gen_memory.read_current_catgirl(self.root)
            except Exception:
                catgirl = None

        configured = bool(self._model_config)
        profile = self._user_profile or {}

        # B1 复验用诊断字段：只给主机名，**绝不**返回 key 或完整 URL
        host = profile.get('host') or host_of(
            (self._model_config or {}).get('base_url') or '')
        return {
            'ok': True,
            'workshop': workshop,
            'model_configured': configured,
            'model': profile.get('model'),
            'model_host': host,
            'catgirl': profile.get('catgirl_name') or catgirl,
            'player': profile.get('player_name') or None,
            'allow_model_calls': self.allow_model_calls,
            'fake_model': self.fake_model,
            'profile_captured': self._profile_captured,
        }

    # ---- M8：用主程序的默认声音读台词（本地 TTS，OpenAI 兼容 /v1/audio/speech）----
    TTS_CACHE_MAX = 400

    def _tts_endpoint(self):
        """Read TTS URL / model / voice from the user's core_config (read-only; no secrets beyond the key; local services usually need no key)."""
        try:
            path = os.path.join(self.root, 'config', 'core_config.json')
            with open(path, 'r', encoding='utf-8') as f:
                cfg = json.load(f)
        except Exception:
            cfg = {}
        if cfg.get('disableTts'):
            return None
        url = str(cfg.get('ttsModelUrl') or '').strip().rstrip('/')
        if not url:
            return None
        host = host_of(url)
        if host not in ('127.0.0.1', 'localhost'):
            return None        # 只接本机 TTS，不向外部服务发送台词
        return {'url': url + '/audio/speech', 'model': cfg.get('ttsModelId') or 'tts-1',
                'voice': cfg.get('ttsVoiceId') or 'default', 'key': cfg.get('ttsModelApiKey') or ''}

    def tts(self, payload):
        """POST /theater-gen/tts {text} -> audio/wav (identical text is cached). On failure returns JSON explaining why."""
        import hashlib
        text = str((payload or {}).get('text') or '').strip()
        if not text:
            return 400, {'ok': False, 'reason': 'text_required'}, None
        if len(text) > 300:
            text = text[:300]
        ep = self._tts_endpoint()
        if not ep:
            return 503, {'ok': False, 'reason': 'tts_not_configured'}, None
        key = hashlib.sha1(('%s|%s|%s' % (ep['model'], ep['voice'], text)).encode('utf-8')).hexdigest()
        cache = self.__dict__.setdefault('_tts_cache', {})
        if key in cache:
            return 200, {'cached': True}, cache[key]
        # M14：磁盘缓存——服务重启后同一句台词不用再合成（内存缓存重启就没了）
        disk = os.path.join(TTS_DISK_CACHE, key + '.wav')
        if os.path.exists(disk):
            try:
                with open(disk, 'rb') as f:
                    audio = f.read()
                cache[key] = audio
                return 200, {'cached': True}, audio
            except OSError:
                pass
        body = json.dumps({'model': ep['model'], 'input': text, 'voice': ep['voice'],
                           'response_format': 'wav'}).encode('utf-8')
        headers = {'Content-Type': 'application/json', 'User-Agent': 'NEKO-Theater/1.0'}
        if ep['key']:
            headers['Authorization'] = 'Bearer ' + ep['key']
        req = urllib.request.Request(ep['url'], data=body, headers=headers, method='POST')
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=120) as resp:
                audio = resp.read()
                ctype = resp.headers.get('Content-Type', '')
        except urllib.error.HTTPError as e:
            return 502, {'ok': False, 'reason': 'tts_http_%s' % e.code}, None
        except Exception as e:
            return 503, {'ok': False, 'reason': 'tts_unreachable', 'detail': type(e).__name__}, None
        if not audio or (not audio.startswith(b'RIFF') and 'audio' not in ctype):
            return 502, {'ok': False, 'reason': 'tts_bad_audio'}, None
        if len(cache) >= self.TTS_CACHE_MAX:
            cache.pop(next(iter(cache)))
        cache[key] = audio
        try:
            os.makedirs(TTS_DISK_CACHE, exist_ok=True)
            with open(disk, 'wb') as f:
                f.write(audio)
        except OSError:
            pass
        return 200, {'cached': False}, audio

    # ---- M16：口型 —— 每个字的「口型类」，前端按语音实际时长铺开 ----
    # 中文的嘴型主要由韵母决定；类名对应前端 vn-voice.js 的 VISEME 表：
    #   a 大开（a/ia/ua/ang…）  o 圆唇中开（o/uo/ao/ong…）  e 半开扁（e/ei/en/eng/er）
    #   i 扁小（i/in/ing/ie）   u 嘟圆小（u/ü/un/ou/iu）    m 闭唇（b/p/m 声母，开口前先闭一下）
    #   . 停顿（标点 / 空白）
    def visemes(self, text):
        import urllib.parse
        if _pinyin is None:
            return ''
        pinyin, Style = _pinyin
        out = []
        t = str(text or '')[:300]
        fin = pinyin(t, style=Style.FINALS, strict=True, errors=lambda x: list(x))
        ini = pinyin(t, style=Style.INITIALS, strict=False, errors=lambda x: list(x))
        for (f,), (i,) in zip(fin, ini):
            if not f or not re.match(r'[a-zü]', f):
                out.append('.' if re.match(r'[\s，。！？、；：…,.!?;:~～—「」『』“”"]', f or ' ') else '')
                continue
            cls = self._final_class(f)
            glide = self._final_glide(f)   # M17：复韵母标成「起>止」，前端在字内滑过去
            if glide:
                cls = glide
            out.append(('m' if i in ('b', 'p', 'm') else '') + cls)
        return urllib.parse.quote(' '.join(x for x in out if x != '') or '', safe=' .')

    @staticmethod
    def _final_glide(f):
        f = f.replace('v', 'ü')
        return {'ai': 'a>i', 'uai': 'u>i', 'ei': 'e>i', 'uei': 'u>i', 'ui': 'u>i',
                'ao': 'a>o', 'iao': 'i>o', 'ou': 'o>u', 'iou': 'i>u', 'iu': 'i>u',
                'ia': 'i>a', 'ua': 'u>a', 'ie': 'i>e', 'üe': 'u>e', 'ue': 'u>e', 'uo': 'u>o'}.get(f)

    @staticmethod
    def _final_class(f):
        f = f.replace('v', 'ü')
        if f in ('a', 'ia', 'ua', 'an', 'ian', 'uan', 'ang', 'iang', 'uang', 'ai', 'uai'):
            return 'a' if f not in ('ian',) else 'e'
        if f in ('o', 'uo', 'ao', 'iao', 'ong', 'iong'):
            return 'o'
        if f in ('ou', 'iou', 'iu', 'u', 'ü', 'un', 'ün', 'üan', 'üe', 'ue'):
            return 'u'
        if f in ('i', 'in', 'ing', 'ie', 'ei', 'ui', 'uei'):
            return 'i'
        return 'e'   # e en eng er 等

    def warm_tts(self):
        """M14: after startup, synthesize a very short phrase in the background to get local TTS model loading / first inference (~30 s) out of the way,
        so the first line does not stall when the user starts a show. Only runs when local TTS is configured; failures are ignored."""
        def run():
            t0 = time.time()
            try:
                status, meta, _audio = self.tts({'text': '嗯。'})
                self.log('tts warm-up %s in %.1fs' % (status, time.time() - t0))
            except Exception as e:
                self.log('tts warm-up failed: %s' % type(e).__name__)
        threading.Thread(target=run, daemon=True).start()

    # ---- M6：界面上的「AI 写剧本」开关直接开关模型调用 ----
    def set_model_calls(self, payload):
        """POST /theater-gen/model-calls {enabled: bool}

        Only affects this process's in-memory switch; a restart reverts to the startup arguments. In fake-model mode it stays fake (no real calls).
        When enabling, reads the user's model config once (read-only) if not yet loaded. Returns the current state.
        """
        enabled = bool((payload or {}).get('enabled'))
        with self.lock:
            self.allow_model_calls = enabled or self.fake_model
        if enabled and self._model_config is None and not self._profile_captured:
            try:
                self.capture_user_profile()
            except Exception as e:
                self.log('capture profile failed: %s' % type(e).__name__)
        self.log('model calls %s via UI' % ('enabled' if enabled else 'disabled'))
        return 200, {'ok': True, 'allow_model_calls': self.allow_model_calls,
                     'model_configured': bool(self._model_config), 'fake_model': self.fake_model}

    # ---- 任务创建 ----
    def create_job(self, payload):
        with self.lock:
            if not self.allow_model_calls:
                return 403, {'ok': False, 'reason': 'model_calls_not_allowed'}
            if self.active_job_id:
                return 409, {'ok': False, 'reason': 'gen_busy'}

        description = str((payload or {}).get('description') or '').strip()
        if not description:
            return 400, {'ok': False, 'reason': 'description_required'}
        if len(description) > 4000:
            return 400, {'ok': False, 'reason': 'description_too_long'}

        preset = str((payload or {}).get('length_preset') or 'short')
        if preset not in ('short', 'standard'):
            return 400, {'ok': False, 'reason': 'length_preset_invalid'}

        title = str((payload or {}).get('title') or '').strip()
        if not title:
            title = description[:20]
        title = title[:60]

        use_memory = bool((payload or {}).get('use_memory', True))
        tone = [str(t) for t in ((payload or {}).get('tone') or [])
                if isinstance(t, str) and t.strip()][:6]
        boundaries = [str(b) for b in ((payload or {}).get('content_boundaries') or [])
                      if isinstance(b, str) and b.strip()][:6]

        job = Job(description, title, preset, use_memory, tone, boundaries,
                  self.max_calls_per_job)
        with self.lock:
            self.jobs[job.job_id] = job
            self.active_job_id = job.job_id

        thread = threading.Thread(target=self._run_job, args=(job,), daemon=True)
        thread.start()
        return 202, {'ok': True, 'job_id': job.job_id}

    def get_job(self, job_id):
        with self.lock:
            job = self.jobs.get(job_id)
        if not job:
            return 404, {'ok': False, 'reason': 'job_not_found'}
        return 200, {'ok': True, **job.public()}

    # ---- 生成主流程 ----
    def _run_job(self, job):
        """Background thread: memory -> workshop -> compile -> validate -> export."""
        try:
            self._run_job_impl(job)
            # 生成结束（ready / failed 等）就释放生成锁；安装是独立操作，
            # 由 install_job 自己的状态判断保护。之前 ready 不释放，
            # 导致「生成一次后再也不能生成」（M4 实测 B1）。
            with self.lock:
                if job.state != 'installing':
                    self._release_active(job)
        except Exception as e:
            with self.lock:
                job.state = 'failed'
                job.error = {
                    'code': 'internal_error',
                    'detail': redact(str(e)[:300], self._secrets),
                }
                job.touch()
                self._release_active(job)
            self.log('job %s failed: %s' % (job.job_id, type(e).__name__))

    def _release_active(self, job):
        if self.active_job_id == job.job_id:
            self.active_job_id = None

    def _run_job_impl(self, job):
        import asyncio
        from copy import deepcopy

        if NEKO_SRC not in sys.path:
            sys.path.insert(0, NEKO_SRC)
        self.prepare_storage_root()

        # --- 记忆 ---
        memory_text = ''
        relationship_text = ''
        if job.use_memory:
            job.note('queued')
            try:
                import gen_memory
                name = gen_memory.read_current_catgirl(self.root)
                built = gen_memory.build_memory_brief(
                    name, job.description, root=self.root, max_chars=3000)
                memory_text = built.get('memory_text') or ''
                relationship_text = built.get('relationship_text') or ''
            except Exception as e:
                # 记忆不可用不应阻断生成，只是不带记忆
                self.log('job %s memory skipped: %s' % (job.job_id, type(e).__name__))

        # --- 模型配置（B1：来自用户默认根的内存快照）---
        if self._model_config is None and not self._profile_captured:
            self.capture_user_profile()
        if self._model_config is None:
            with self.lock:
                job.state = 'failed'
                job.error = {'code': 'model_not_configured'}
                job.touch()
                self._release_active(job)
            return

        open_workshop = _workshop('host').open_workshop

        # B1：名字来自内存快照，绝不再从隔离根读（那里是测试角色 test）
        names = self.authoring_names()
        catgirl_name = names['catgirl_name']
        player_name = names['player_name']

        cm = self.make_config_manager()

        brief = self.compose_brief(job, memory_text)

        # 假/真模型统一走这里：真模型用 NekoWorkshopModel，这里直接注入 model_call
        def model_call(messages, **options):
            return self.guarded_model_call(job, messages, **options)

        # 工坊的 host.open_workshop 会用 authoring_names=lambda: numeric_v2_authoring_names(cm)
        # 从**隔离根**读名字（B1 的根源）。这里用内存快照覆盖该方法，
        # 让工坊拿到用户真实的猫娘/玩家名，而项目文件仍写在隔离工作区。
        _inject_authoring_names(cm, names)
        host = open_workshop(cm, model_call=model_call)

        async def flow():
            job.note('queued')
            project = await host.call('create_project')
            job.project_id = project['project_id']

            setup = {
                'brief': brief,
                'length_preset': job.length_preset,
                'metrics': [],
            }
            if relationship_text:
                setup['relationship'] = relationship_text[:2000]
            if job.tone:
                setup['tone'] = job.tone
            if job.boundaries:
                setup['content_boundaries'] = job.boundaries

            project = await host.call('update_project', project['project_id'],
                                      base_revision=project['revision'],
                                      changes={'title': job.title,
                                               'setup': setup})
            job.note('framing')

            result = await host.call('generate', project['project_id'],
                                     base_revision=project['revision'])
            proj = result.get('project') or project

            job.note('compiling')
            compiled = await host.call('compile', project['project_id'],
                                       base_revision=proj.get('revision'))
            rep = compiled if isinstance(compiled, dict) else {}
            proj2 = rep.get('project') or proj

            await host.call('validate', project['project_id'],
                            base_revision=proj2.get('revision'))
            validated = await host.call('get_project', project['project_id'])
            final_rev = validated.get('revision') if isinstance(validated, dict) else None

            exported = await host.call('export', project['project_id'],
                                       base_revision=final_rev)
            raw = getattr(exported, 'json_bytes', None)
            if raw is None and isinstance(exported, dict):
                raw = exported.get('json_bytes')
            story = json.loads(raw.decode('utf-8') if isinstance(raw, bytes) else raw)

            job.json_bytes = json.dumps(story, ensure_ascii=False).encode('utf-8')
            job.story_id = (story.get('meta') or {}).get('story_id')
            job.package_title = (story.get('meta') or {}).get('title')
            # 接口③：不在 ready 时把 done/total 设为调用次数（语义会混淆）。
            # 写作进度交给前端用 usage.calls / usage.estimated_total 计算。
            job.note('ready')
            return story

        try:
            asyncio.run(flow())
        finally:
            try:
                asyncio.run(host.close())
            except Exception:
                pass
            _restore_authoring_names(cm)

    def guarded_model_call(self, job, messages, **options):
        """Guarded model call: check the cancel flag and call budget, update progress, then call the real endpoint.

        Split out as its own method so it can be unit tested (the workshop's fake host never actually calls a model).
        """
        if job.cancel_token:
            raise RuntimeError('gen_job_cancelled')
        with self.lock:
            if job.calls >= job.max_calls:
                raise RuntimeError('gen_call_budget_exceeded')
            job.calls += 1
            job.usage['calls'] = job.calls
        op = options.get('operation') or ''
        if op == 'numeric_v2_story_frame':
            job.note('framing')
        elif op == 'numeric_v2_chapter_generation':
            job.note('writing')

        reply = self._call_real_model(messages, **options)
        self._accumulate_usage(job, reply)
        return _to_workshop_reply(reply)

    def _accumulate_usage(self, job, reply):
        """Interface (2): add the token usage from a model reply to the job state.

        Stays 0 for the fake model / when usage is not reported; does not affect the flow.
        """
        try:
            usage = getattr(reply, 'usage', None)
            if not isinstance(usage, dict):
                return
            prompt = usage.get('prompt_tokens')
            completion = usage.get('completion_tokens')
            if not isinstance(prompt, int) or isinstance(prompt, bool):
                prompt = 0
            if not isinstance(completion, int) or isinstance(completion, bool):
                completion = 0
            with self.lock:
                job.usage['input_tokens'] = int(job.usage.get('input_tokens') or 0) + max(0, prompt)
                job.usage['output_tokens'] = int(job.usage.get('output_tokens') or 0) + max(0, completion)
                job.touch()
        except Exception:
            pass

    def compose_brief(self, job, memory_text):
        parts = [job.description.strip()]
        if memory_text:
            parts.append('')
            parts.append('与当前角色有关的已知记忆（仅供构思参考，不要求全部用上，'
                         '不得改写为玩家义务）：')
            parts.append(memory_text)
        brief = '\n'.join(parts)
        return brief[:12000]

    def _call_real_model(self, messages, **options):
        """Call the model.

        fake_model mode: use the local scripted model (zero network, zero quota).
        Normal mode: call the conversation slot (OpenAI-compatible endpoint).
        M22: once a script arrives, every scene card / CG prompt fires at once and step-3.5-flash immediately returns 429.
        A global gate is added here: at most 2 concurrent requests, at least 1.2 s apart; back off and retry on 429 (up to 3 times).
        Calls the user is waiting on (story outline / dialogue) take priority (operations starting with story are not queued behind assets).
        """
        if self.fake_model:
            return self._fake_model_reply(messages, **options)
        if options.get('_gated'):
            return self._call_real_model_raw(messages, **options)
        gate = self.__dict__.setdefault('_model_gate', threading.BoundedSemaphore(2))
        pace = self.__dict__.setdefault('_model_pace', {'t': 0.0, 'lk': threading.Lock()})
        prio = str(options.get('operation') or '').startswith('story')
        last_err = None
        for attempt in range(4):
            with gate:
                with pace['lk']:
                    wait = pace['t'] + (0.3 if prio else 1.2) - time.time()
                    if wait > 0:
                        time.sleep(wait)
                    pace['t'] = time.time()
                try:
                    return self._call_real_model_raw(messages, **dict(options, _gated=True))
                except RuntimeError as e:
                    if 'model_http_429' not in str(e):
                        raise
                    last_err = e
            time.sleep(2.5 * (attempt + 1))   # 429：退避后重试
        raise last_err

    def _call_real_model_raw(self, messages, **options):
        options.pop('_gated', None)

        config = self._model_config
        if not config:
            raise RuntimeError('model_not_configured')
        payload = {
            'model': config['model'],
            'messages': [{'role': m.get('role'), 'content': m.get('content')}
                         for m in messages],
        }
        if options.get('max_tokens'):
            # 供应商输出上限适配：工坊会请求 16000，但 DeepSeek 单次上限为 8192。
            # 超出会直接被拒或截断成不完整 JSON（实测 2026-11-22）。
            requested = int(options['max_tokens'])
            payload['max_tokens'] = min(requested, self.max_output_tokens)
        if options.get('response_format'):
            payload['response_format'] = options['response_format']
        # 关键：工坊会传 thinking={"type":"disabled"} 关掉推理。
        # 不透传的话 DeepSeek 会走默认推理模式，reasoning_tokens 吃光输出预算，
        # 导致 JSON 被截断（实测 2026-11-22：15000 输出 token 仍解析失败）。
        if isinstance(options.get('thinking'), dict):
            payload['thinking'] = options['thinking']

        url = config['base_url'].rstrip('/') + '/chat/completions'
        # 部分供应商前置 Cloudflare，会以 1010 拒绝 Python-urllib 默认 UA（M3 实测）
        headers = {'Content-Type': 'application/json',
                   'User-Agent': 'NEKO-Theater/1.0'}
        if config.get('api_key'):
            headers['Authorization'] = 'Bearer ' + config['api_key']
        request = urllib.request.Request(url, data=_json_bytes(payload),
                                         headers=headers, method='POST')
        timeout = 180
        try:
            with urllib.request.urlopen(request, timeout=timeout) as resp:
                body = json.loads(resp.read().decode('utf-8', 'replace'))
        except urllib.error.HTTPError as e:
            detail = ''
            try:
                detail = e.read().decode('utf-8', 'replace')[:300]
            except Exception:
                pass
            # M22：把供应商的错误类型写进日志（只记类型，不记提示词正文），
            # 这类接口的 451 就是内容审核，之前只看到裸数字很难判断。
            try:
                kind = (json.loads(detail).get('error') or {}).get('type')
            except Exception:
                kind = None
            try:
                self.log('model http %s%s' % (e.code, (' (%s)' % kind) if kind else ''))
            except Exception:
                pass
            raise RuntimeError('model_http_%s' % e.code)
        except (TimeoutError, __import__('socket').timeout):
            raise RuntimeError('model_timeout')
        except urllib.error.URLError as e:
            # M7：区分「超时」和「连不上」，便于界面给出准确原因
            if 'timed out' in str(getattr(e, 'reason', '')):
                raise RuntimeError('model_timeout')
            raise RuntimeError('model_unreachable')
        except OSError:
            raise RuntimeError('model_unreachable')
        except ValueError:
            raise RuntimeError('model_bad_response')

        choices = body.get('choices') or []
        content = (choices[0].get('message') or {}).get('content') if choices else ''
        usage = body.get('usage') or {}
        reply_usage = {
            'prompt_tokens': usage.get('prompt_tokens'),
            'completion_tokens': usage.get('completion_tokens'),
            'total_tokens': usage.get('total_tokens'),
        }
        reply_usage = {k: v for k, v in reply_usage.items() if isinstance(v, int)}
        reply = _Reply(content or '', body.get('model') or config['model'], reply_usage)
        # M7：把截断信息带出去（finish_reason == 'length' 说明输出被上限截断）
        reply.finish_reason = choices[0].get('finish_reason') if choices else None
        return reply

    # ---- 假模型（试导入专用）----
    def _fake_model_reply(self, messages, **options):
        """Return the minimal valid JSON the workshop needs for each operation; no network reads or writes."""
        ModelReply = _Reply

        web = _FakeStoryBuilder(self.authoring_names())
        op = options.get('operation') or ''

        payload = {}
        human = ''
        for message in messages:
            if message.get('role') == 'user':
                human = message.get('content') or ''
                break
        if human:
            try:
                payload = _prompt_payload(human)
            except Exception:
                payload = {}

        outline = web.outline()
        if op == 'numeric_v2_story_frame':
            frame = dict(outline)
            frame.pop('character_state_arc', None)
            rel = dict(frame.get('relationship_arc') or {})
            rel.pop('stages', None)
            frame['relationship_arc'] = rel
            frame['mainline_chapters'] = [
                {k: ch[k] for k in ('title', 'narrative')}
                for ch in outline['mainline_chapters']]
            frame['ending'] = {k: outline['ending'][k]
                               for k in ('type', 'title', 'summary')}
            out = frame
        elif op == 'numeric_v2_chapter_generation':
            index = int(payload.get('chapter_index') or 1) - 1
            index = max(0, min(index, len(outline['mainline_chapters']) - 1))
            out = {
                'chapter': outline['mainline_chapters'][index],
                'relationship_stage': outline['relationship_arc']['stages'][index],
                'character_state_stage': outline['character_state_arc']['stages'][index],
            }
        elif op == 'numeric_v2_opening_state_extraction':
            opening = payload.get('opening_scene')
            found = None
            for i, ch in enumerate(outline['mainline_chapters']):
                if ch['opening_scene'] == opening:
                    found = i
                    break
            stage = (outline['character_state_arc']['ending_stage']
                     if found is None
                     else outline['character_state_arc']['stages'][found])
            out = {k: stage[k] for k in
                   ('catgirl_state', 'player_state', 'environment_state')}
            contract = payload.get('output_contract') or {}
            if (isinstance(contract, dict) and 'catgirl_situation' in contract
                    and found is not None):
                out['catgirl_situation'] = \
                    outline['mainline_chapters'][found]['catgirl_situation']
        elif op == 'numeric_v2_ending_generation':
            out = {'ending': outline['ending'],
                   'ending_stage': outline['character_state_arc']['ending_stage']}
        else:
            out = {}

        usage = {'prompt_tokens': 100, 'completion_tokens': 50}
        return ModelReply(json.dumps(out, ensure_ascii=False), 'fake-model', usage)

    # ---- A4：一句话 → 动作序列 ----
    # ---- M4 剧本生成：一句话 → 分场剧本（导演层在前端把它编译成分镜）----
    SCRIPT_EMOTIONS = ('neutral', 'happy', 'laugh', 'surprised', 'shy', 'sad',
                       'pout', 'speechless', 'flustered', 'sparkle')

    def _script_templates(self):
        path = os.path.join(gal_paths.STATIC_VN, 'scripts', 'templates.json')
        try:
            with open(path, 'r', encoding='utf-8') as f:
                return (json.load(f) or {}).get('scripts') or []
        except Exception:
            return []

    def _pick_template(self, text):
        best, best_score = None, -1
        for tpl in self._script_templates():
            score = sum(len(t) for t in (tpl.get('tags') or []) if t and t in text)
            if score > best_score:
                best, best_score = tpl, score
        return best, best_score

    def script(self, payload):
        """POST /theater-gen/script.

        {text, use_ai?, length?: short|standard, template_id?}
          - template_id: return that template directly (zero calls)
          - use_ai and real calls allowed: 1 model call generates a scene-by-scene script (source=ai)
          - otherwise / model failure: pick the closest template by keywords (source=template)
        The returned script only contains "who said what, emotion, action, climax, scene environment"; camera/effects are arranged by the frontend director layer.
        """
        payload = payload or {}
        text = str(payload.get('text') or '').strip()
        tid = str(payload.get('template_id') or '').strip()
        if tid:
            for tpl in self._script_templates():
                if tpl.get('id') == tid:
                    return 200, {'ok': True, 'source': 'template', 'script': tpl, 'repairs': []}
            return 404, {'ok': False, 'reason': 'template_not_found'}
        if not text:
            return 400, {'ok': False, 'reason': 'text_required'}
        if len(text) > 2000:
            return 400, {'ok': False, 'reason': 'text_too_long'}

        want_ai = bool(payload.get('use_ai'))
        reason = None
        if want_ai and not self.fake_model and self.allow_model_calls:
            if self._model_config is None and not self._profile_captured:
                self.capture_user_profile()
            if self._model_config is None:
                reason = 'model_not_configured'
            else:
                try:
                    script, repairs = self._script_with_model(
                        text, str(payload.get('length') or 'short'))
                    if script and script.get('scenes'):
                        return 200, {'ok': True, 'source': 'ai', 'script': script,
                                     'repairs': repairs}
                    reason = 'model_empty_script'
                except Exception as e:
                    self.log('script fallback to template: %s' % type(e).__name__)
                    reason = 'model_failed'
        elif want_ai:
            reason = 'model_calls_disabled'

        tpl, score = self._pick_template(text)
        if not tpl:
            return 503, {'ok': False, 'reason': 'no_templates'}
        return 200, {'ok': True, 'source': 'template', 'script': tpl,
                     'matched': score > 0, 'fallback_reason': reason, 'repairs': []}

    def _script_with_model(self, text, length):
        matcher = self._action_matcher()
        actions = []
        if matcher is not None:
            for a in matcher.actions:
                actions.append('%s(%s)' % (a['id'], a.get('name')))
        names = self.authoring_names()
        heroine = names.get('catgirl_name') or '她'
        player = names.get('player_name') or '我'
        n_scenes = '2-3' if length != 'standard' else '3-4'
        system = (
            '你是视觉小说（GAL）编剧。根据用户的一句话写一段短剧本，分 %s 个场景，每场 4-8 句。\n'
            '角色：heroine=%s（女主，唯一有立绘的角色）；player=%s（玩家，只有台词）；'
            '如需第三个人物可在 cast 里加一个 support 配角（只有名牌）；没有说话人的叙述写成旁白 who=null。\n'
            '每句 heroine 台词必须给 emotion，只能是：%s。\n'
            'action 可选，只能从动作库里选 id，不确定就不写。每场最多一句 peak=true（情绪最高点）。\n'
            '场景要写 setting（地点）、time（时间）、weather（天气，可空）、mood（氛围：日常/温暖/伤感/甜蜜/紧张/回忆/安静）。\n'
            '最多一句台词带 choice（2-3 个选项，每个选项 1 句 reply）。台词口语化，像真正的 GAL。\n'
            '只输出 JSON：{"title":"","cast":[{"id":"heroine","name":"{heroine}","role":"heroine"},'
            '{"id":"player","name":"{player}","role":"player"}],'
            '"scenes":[{"title":"","setting":"","time":"","weather":"","mood":"",'
            '"beats":[{"who":"heroine|player|null|配角id","text":"","emotion":"","action":"","peak":false}]}]}'
        ) % (n_scenes, heroine, player, ', '.join(self.SCRIPT_EMOTIONS))
        user = '动作库：%s\n\n用户的一句话：%s' % (', '.join(actions) or '（无）', text)
        reply = self._call_real_model(
            [{'role': 'system', 'content': system}, {'role': 'user', 'content': user}],
            # M22：推理模型会把输出预算大半花在 reasoning 上，4000 写不满剧本正文
            operation='script', max_tokens=self.max_output_tokens,
            response_format={'type': 'json_object'},
            thinking={'type': 'disabled'})
        content = getattr(reply, 'content', reply)
        data = json.loads(content)
        return self.sanitize_script(data, matcher)

    def sanitize_script(self, data, matcher=None):
        """Validate and repair the model's script: drop unknown emotions/actions, and turn speakers not in cast into narration."""
        repairs = []
        if not isinstance(data, dict):
            return None, ['not_object']
        cast = [c for c in (data.get('cast') or []) if isinstance(c, dict) and c.get('id')][:4]
        ids = {c['id'] for c in cast}
        for need, nm, role in (('heroine', '{heroine}', 'heroine'), ('player', '{player}', 'player')):
            if need not in ids:
                cast.append({'id': need, 'name': nm, 'role': role})
                ids.add(need)
        by_id = matcher.by_id if matcher is not None else {}

        def clean_beat(b, where):
            if not isinstance(b, dict):
                return None
            text = str(b.get('text') or '').strip()[:200]
            if not text:
                return None
            who = b.get('who')
            if who in (None, '', 'null', 'narrator', '旁白'):
                who = None
            elif who not in ids:
                repairs.append('%s：说话人「%s」不在角色表，改为旁白' % (where, who))
                text = '%s：「%s」' % (who, text)
                who = None
            out = {'who': who, 'text': text}
            emo = b.get('emotion')
            if who == 'heroine':
                if emo in self.SCRIPT_EMOTIONS:
                    out['emotion'] = emo
                elif emo:
                    repairs.append('%s：未知情绪「%s」已删除' % (where, emo))
            act = b.get('action')
            if act:
                if act in by_id:
                    out['action'] = act
                else:
                    repairs.append('%s：未知动作「%s」已删除' % (where, act))
            if b.get('peak') is True:
                out['peak'] = True
            ch = b.get('choice')
            if isinstance(ch, list) and ch:
                opts = []
                for i, o in enumerate(ch[:3]):
                    if not isinstance(o, dict):
                        continue
                    rep = [clean_beat(r, where + '选项') for r in (o.get('reply') or [])[:2]]
                    opts.append({'text': str(o.get('text') or '').strip()[:40] or '……',
                                 'reply': [r for r in rep if r]})
                if opts:
                    out['choice'] = opts
            return out

        scenes = []
        for si, sc in enumerate((data.get('scenes') or [])[:6]):
            if not isinstance(sc, dict):
                continue
            beats = []
            for bi, b in enumerate((sc.get('beats') or [])[:20]):
                cb = clean_beat(b, '第%d场第%d句' % (si + 1, bi + 1))
                if cb:
                    beats.append(cb)
            if beats:
                scenes.append({k: str(sc.get(k) or '')[:20] for k in
                               ('title', 'setting', 'time', 'weather', 'mood')})
                scenes[-1]['beats'] = beats
        script = {'title': str(data.get('title') or '小剧场')[:30], 'cast': cast, 'scenes': scenes}
        return script, repairs

    def compose(self, payload):
        """POST /theater-gen/compose.

        With an action library:
          - fake_model or real calls not allowed -> purely local matching (source=local)
          - real calls allowed -> one model call (source=ai)
        Either way, every final id must exist in the action library.
        """
        text = str((payload or {}).get('text') or '').strip()
        if not text:
            return 400, {'ok': False, 'reason': 'text_required'}
        if len(text) > 2000:
            return 400, {'ok': False, 'reason': 'text_too_long'}

        matcher = self._action_matcher()
        if matcher is None:
            return 503, {'ok': False, 'reason': 'action_library_unavailable'}

        local_ids = matcher.ids(text, max_actions=4)

        want_ai = bool((payload or {}).get('use_ai'))
        if not want_ai or self.fake_model or not self.allow_model_calls:
            return 200, {
                'ok': True,
                'source': 'local',
                'actions': [{'id': i} for i in local_ids],
                'text': text,
            }

        # ---- 真实模型编排（每句 1 次调用）----
        if self._model_config is None and not self._profile_captured:
            self.capture_user_profile()
        if self._model_config is None:
            return 503, {'ok': False, 'reason': 'model_not_configured'}

        try:
            picked = self._compose_with_model(text, matcher)
            source = 'ai'
        except Exception as e:
            # 模型失败时降级到本地匹配，不报错给用户
            self.log('compose fallback to local: %s' % type(e).__name__)
            picked = local_ids
            source = 'local_fallback'

        # 模型没选出任何有效动作时，用本地结果补上
        if not picked:
            picked = local_ids
            source = 'local_fallback'

        return 200, {
            'ok': True,
            'source': source,
            'actions': [{'id': i} for i in picked],
            'atmosphere': dict(self._last_atmosphere) if source == 'ai' else {},
            'text': text,
        }

    # ---- M4：预设目录（滤镜 / 粒子等），AI 只能从中选 id ----
    def _preset_catalog(self):
        cached = getattr(self, '_presets_cache', None)
        if cached is not None:
            return cached
        catalog = {}
        try:
            path = gal_paths.PRESETS
            with open(path, 'r', encoding='utf-8') as f:
                catalog = (json.load(f) or {}).get('categories') or {}
        except Exception:
            catalog = {}
        self._presets_cache = catalog
        return catalog

    def _action_matcher(self):
        """Lazily load the action matcher (a failure is cached as None and not retried)."""
        with self.lock:
            if self._matcher_loaded:
                return self._matcher_cache
        matcher = None
        try:
            if TOOLS_DIR not in sys.path:
                sys.path.insert(0, TOOLS_DIR)
            import action_match
            lib = action_match.load_library(action_match.default_library_path())
            matcher = action_match.ActionMatcher(lib)
        except Exception:
            matcher = None
        with self.lock:
            self._matcher_cache = matcher
            self._matcher_loaded = True
        return matcher

    def _compose_with_model(self, text, matcher):
        """Show the model the action library's id+name+intent and ask for an array of ids."""
        catalogue = []
        for action in matcher.actions:
            catalogue.append('%s | %s | %s' % (
                action['id'], action.get('name'), action.get('intent')))
        presets = self._preset_catalog()
        fx_lines = []
        for cat in ('filter', 'particles'):
            ids = ['%s(%s)' % (p.get('id'), p.get('name'))
                   for p in (presets.get(cat) or []) if p.get('id') != 'none']
            if ids:
                fx_lines.append('%s: %s' % (cat, ', '.join(ids)))
        system = (
            '你是分镜编排助手。从给定的动作库中，为这句台词/描写挑选 1-3 个动作；'
            '如果文本有明显的氛围（夜晚、回忆、下雨、下雪…），可再从预设里各选最多 1 个滤镜和粒子，没有就不选。'
            '只能使用给出的 id，不要编造。'
            '只输出 JSON：{"actions":["<id>", ...], "filter":"<id>或null", "particles":"<id>或null"}')
        user = '动作库：\n%s\n\n预设：\n%s\n\n文本：%s' % (
            '\n'.join(catalogue), '\n'.join(fx_lines) or '（无）', text)
        self._last_atmosphere = {}

        reply = self._call_real_model(
            [{'role': 'system', 'content': system},
             {'role': 'user', 'content': user}],
            operation='compose', max_tokens=400,
            response_format={'type': 'json_object'},
            thinking={'type': 'disabled'})

        content = getattr(reply, 'content', reply)
        try:
            data = json.loads(content)
        except (ValueError, TypeError):
            return []
        if isinstance(data, dict):
            atmo = {}
            for cat in ('filter', 'particles'):
                val = data.get(cat)
                known = {p.get('id') for p in (presets.get(cat) or [])}
                if isinstance(val, str) and val in known and val != 'none':
                    atmo[cat] = val
            self._last_atmosphere = atmo
        raw = data.get('actions') if isinstance(data, dict) else None
        if not isinstance(raw, list):
            return []
        valid = []
        for item in raw[:4]:
            aid = item if isinstance(item, str) else (
                item.get('id') if isinstance(item, dict) else None)
            if isinstance(aid, str) and aid in matcher.by_id:
                if aid not in valid:
                    valid.append(aid)
        return valid

    # ---- 安装 ----
    @staticmethod
    def ensure_runtime_compat(story):
        """Patch the package up to the minimal set accepted by runtime 0.9.1.

        Known difference (bisected on 2026-11-22):
          0.9.1 requires route_gates[].transition_contract.must_deliver to be **non-empty**;
          the source copy (11-19) and the official validator allow an empty array, so it only surfaces on runtime import.

        Only fills empty arrays; never changes existing content or any story text.
        Returns the number of gates modified.
        """
        fixed = 0
        for node in (story.get('nodes') or []):
            for gate in (node.get('route_gates') or []):
                tc = gate.get('transition_contract')
                if not isinstance(tc, dict):
                    continue
                if tc.get('must_deliver') == [] or 'must_deliver' not in tc:
                    tc['must_deliver'] = ['交付对应的剧情结果。']
                    fixed += 1
        return fixed

    def install_job(self, job_id):
        with self.lock:
            job = self.jobs.get(job_id)
            if not job:
                return 404, {'ok': False, 'reason': 'job_not_found'}
            if job.state != 'ready':
                return 409, {'ok': False, 'reason': 'job_not_ready',
                             'state': job.state}
            if not job.json_bytes:
                return 409, {'ok': False, 'reason': 'job_not_ready',
                             'state': job.state}
            job.state = 'installing'

        # 本体 0.9.1 兼容补全（空 must_deliver 会被拒，见 ensure_runtime_compat）
        try:
            story = json.loads(job.json_bytes.decode('utf-8'))
            patched = self.ensure_runtime_compat(story)
            payload = json.dumps(story, ensure_ascii=False).encode('utf-8')
            if patched:
                with self.lock:
                    job.compat_patched_gates = patched
        except Exception:
            payload = job.json_bytes

        try:
            status, body = self.post_to_runtime(
                '/api/theater-numeric/packages/import', payload)
        except Exception as e:
            with self.lock:
                job.state = 'failed'
                job.error = {'code': 'runtime_unreachable',
                             'detail': redact(str(e)[:200], self._secrets)}
                job.touch()
                self._release_active(job)
            return 503, {'ok': False, 'reason': 'runtime_unreachable'}

        with self.lock:
            if status == 200:
                job.state = 'installed'
                job.touch()
                self._release_active(job)
                return 200, {'ok': True, 'job_id': job.job_id,
                             'story_id': job.story_id,
                             'state': job.state}
            if status == 409:
                job.state = 'failed'
                job.error = {'code': 'story_exists'}
                job.touch()
                self._release_active(job)
                return 409, {'ok': False, 'reason': 'story_exists',
                             'error': job.error}
            reason = (body or {}).get('reason') or 'runtime_import_failed'
            job.state = 'failed'
            if status == 422:
                job.error = {'code': 'runtime_contract_rejected',
                             'detail': '本体 0.9.1 拒绝了生成的剧本包（源码编译器通过但本体规则更严，见计划 O1）'}
            else:
                job.error = {'code': reason}
            job.touch()
            self._release_active(job)
            return status, {'ok': False, 'reason': job.error['code'],
                            'error': job.error}

    def post_to_runtime(self, path, payload_bytes, method='POST'):
        """Call the runtime API with the in-memory CSRF token (also usable for DELETE)."""
        token = self.csrf_token()
        headers = {
            'Content-Type': 'application/json; charset=utf-8',
            'Origin': self.origin(),
            'Referer': self.origin() + '/',
            'X-CSRF-Token': token,
        }
        url = self.upstream + path
        request = urllib.request.Request(url, data=payload_bytes or None,
                                         headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=60) as resp:
                return resp.status, json.loads(resp.read().decode('utf-8', 'replace'))
        except urllib.error.HTTPError as e:
            try:
                body = json.loads(e.read().decode('utf-8', 'replace'))
            except Exception:
                body = {}
            return e.code, body

    def origin(self):
        parsed = urllib.request.urlparse(self.upstream)
        return '%s://%s:%d' % (parsed.scheme or 'http',
                               parsed.hostname or '127.0.0.1',
                               parsed.port or 48911)

    def csrf_token(self):
        with self.lock:
            if self._tokens:
                return self._tokens
        url = self.upstream + '/api/config/page_config'
        try:
            with urllib.request.urlopen(url, timeout=10) as resp:
                data = json.loads(resp.read().decode('utf-8', 'replace'))
        except Exception as e:
            raise RuntimeError('csrf_unavailable') from e
        token = data.get('autostart_csrf_token') or ''
        with self.lock:
            self._tokens = token
        return token

    # ---- 接口④：下载剧本包 ----
    def download_job(self, job_id):
        """Return the package only when ready, or when "failed with runtime_contract_rejected".

        This is the only way for the user to manually retrieve the package when the runtime rejects it.
        """
        with self.lock:
            job = self.jobs.get(job_id)
            if not job:
                return 404, {'ok': False, 'reason': 'job_not_found'}, None
            code = (job.error or {}).get('code')
            allowed = (job.state in ('ready', 'installed')
                       or (job.state == 'failed'
                           and code == 'runtime_contract_rejected'))
            if not allowed or not job.json_bytes:
                return 409, {'ok': False, 'reason': 'job_not_downloadable',
                             'state': job.state}, None
            payload = job.json_bytes
            name = job.story_id or job.job_id
        return 200, {
            'ok': True,
            'story_id': name,
            'filename': '%s.json' % name,
        }, payload

    # ---- 续写 ----
    def resume_job(self, job_id):
        with self.lock:
            job = self.jobs.get(job_id)
            if not job:
                return 404, {'ok': False, 'reason': 'job_not_found'}
            if job.state not in ('failed',):
                return 409, {'ok': False, 'reason': 'job_not_resumable',
                             'state': job.state}
            if job.error and job.error.get('code') in (
                    'model_not_configured', 'runtime_contract_rejected',
                    'story_exists', 'gen_call_budget_exceeded'):
                return 409, {'ok': False, 'reason': 'job_not_resumable',
                             'state': job.state,
                             'error': job.error}
            job.resume_generation += 1
            job.cancel_token = False
            job.error = None
            job.state = 'queued'
            job.touch()
            self.active_job_id = job.job_id

        threading.Thread(target=self._run_job, args=(job,), daemon=True).start()
        return 202, {'ok': True, 'job_id': job.job_id, 'state': job.state}


# ---------------------------------------------------------------- HTTP

# Only the main process that spawned this service knows the token (passed via
# NEKO_GAL_HOST_TOKEN); every request must carry it. Without it any web page could
# drive the service through simple cross-origin requests to 127.0.0.1.
SERVICE_TOKEN = os.environ.get('NEKO_GAL_HOST_TOKEN', '')
TOKEN_HEADER = 'X-Gal-Service-Token'


class Handler(BaseHTTPRequestHandler):
    server_version = 'NekoGenService/1'
    protocol_version = 'HTTP/1.1'

    def log_message(self, fmt, *args):
        pass

    def _authorized(self):
        import hmac
        if not SERVICE_TOKEN or not hmac.compare_digest(self.headers.get(TOKEN_HEADER, ''), SERVICE_TOKEN):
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

    def _raw(self, status, payload, headers):
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(payload)
        self.server.record('%s %s %s', self.command, self.path, status)

    def _body(self):
        n = self.headers.get('Content-Length')
        try:
            size = int(n) if n else 0
        except ValueError:
            size = 0
        if size <= 0:
            return {}
        raw = self.rfile.read(size)
        try:
            return json.loads(raw.decode('utf-8', 'replace')) or {}
        except ValueError:
            return {}

    def do_GET(self):
        if not self._authorized():
            return
        path = self.path.split('?', 1)[0]
        if path == API_PREFIX + '/health':
            self._json(200, self.svc.health())
            return
        match = re.fullmatch(API_PREFIX + r'/jobs/([A-Za-z0-9._-]+)/download', path)
        if match:
            status, meta, payload = self.svc.download_job(match.group(1))
            if payload is None:
                self._json(status, meta)
            else:
                filename = meta.get('filename') or 'package.json'
                headers = {
                    'Content-Type': 'application/json; charset=utf-8',
                    'Content-Disposition': 'attachment; filename="%s"' % filename,
                }
                self._raw(200, payload, headers)
            return
        match = re.fullmatch(API_PREFIX + r'/jobs/([A-Za-z0-9._-]+)', path)
        if match:
            self._json(*self.svc.get_job(match.group(1)))
            return
        match = re.fullmatch(API_PREFIX + r'/story/(st-[a-f0-9]+)', path)
        if match:
            self._json(*self.svc.story_status(match.group(1)))
            return
        if path == API_PREFIX + '/saved':
            self._json(*self.svc.saved_list())
            return
        if path == API_PREFIX + '/sources':
            self._json(*self.svc.sources_get())
            return
        if path == API_PREFIX + '/her':
            self._json(*self.svc.her_get())
            return
        match = re.fullmatch(API_PREFIX + r'/progress/([a-z0-9_-]+)', path)
        if match:
            self._json(*self.svc.progress_get(match.group(1)))
            return
        if path == API_PREFIX + '/expr-binding':
            self._json(*self.svc.expr_binding_list())
            return
        match = re.fullmatch(API_PREFIX + r'/expr-binding/(mb-[a-z0-9]+)', path)
        if match:
            self._json(*self.svc.expr_binding_get(match.group(1)))
            return
        if path == API_PREFIX + '/cast':
            self._json(*self.svc.cast_list())
            return
        match = re.fullmatch(API_PREFIX + r'/cast/job/(cj-[a-f0-9]+)', path)
        if match:
            self._json(*self.svc.cast_job(match.group(1)))
            return
        match = re.fullmatch(API_PREFIX + r'/cast/(yui|c[a-f0-9]{10})', path)
        if match:
            self._json(*self.svc.cast_get(match.group(1)))
            return
        match = re.fullmatch(API_PREFIX + r'/assets/(as-[a-f0-9]+)', path)
        if match:
            self._json(*self.svc.assets_status(match.group(1)))
            return
        match = re.fullmatch(API_PREFIX + r'/saved/(sv-[a-f0-9]+)', path)
        if match:
            self._json(*self.svc.saved_get(match.group(1)))
            return
        match = re.fullmatch(API_PREFIX + r'/voice/warm/([A-Za-z0-9_-]+)', path)
        if match:
            self._json(*self.svc.warm_status(match.group(1)))
            return
        match = re.fullmatch(API_PREFIX + r'/media/(md-[a-f0-9]+)', path)
        if match:
            self._json(*self.svc.media_status(match.group(1)))
            return
        if path == API_PREFIX + '/media':
            self._json(*self.svc.media_list())
            return
        self._json(404, {'ok': False, 'reason': 'gen_route_not_allowed'})

    def do_POST(self):
        if not self._authorized():
            return
        path = self.path.split('?', 1)[0]
        if path != API_PREFIX + '/upload' and not self._json_post():
            return
        if path == API_PREFIX + '/jobs':
            self._json(*self.svc.create_job(self._body()))
            return
        match = re.fullmatch(API_PREFIX + r'/jobs/([A-Za-z0-9._-]+)/install', path)
        if match:
            self._json(*self.svc.install_job(match.group(1)))
            return
        match = re.fullmatch(API_PREFIX + r'/jobs/([A-Za-z0-9._-]+)/resume', path)
        if match:
            self._json(*self.svc.resume_job(match.group(1)))
            return
        if path == API_PREFIX + '/compose':
            self._json(*self.svc.compose(self._body()))
            return
        if path == API_PREFIX + '/script':
            self._json(*self.svc.script(self._body()))
            return
        if path == API_PREFIX + '/tts':
            tts_body = self._body()
            status, meta, audio = self.svc.tts(tts_body)
            if audio is None:
                self._json(status, meta)
            else:
                self._raw(200, audio, {'Content-Type': 'audio/wav', 'Cache-Control': 'max-age=3600',
                                       'X-TTS-Cached': '1' if meta.get('cached') else '0',
                                       # M16：逐字的韵母序列（口型用），URL 编码避免非 ASCII 头
                                       'X-Visemes': self.svc.visemes(tts_body.get('text', '')),
                                       'Access-Control-Expose-Headers': 'X-Visemes'})
            return
        if path == API_PREFIX + '/model-calls':
            self._json(*self.svc.set_model_calls(self._body()))
            return
        if path == API_PREFIX + '/story':
            self._json(*self.svc.story(self._body()))
            return
        if path == API_PREFIX + '/story/start':
            self._json(*self.svc.story_start(self._body()))
            return
        if path == API_PREFIX + '/expand':
            self._json(*self.svc.expand(self._body()))
            return
        if path == API_PREFIX + '/media':
            self._json(*self.svc.media_start(self._body()))
            return
        if path == API_PREFIX + '/saved':
            self._json(*self.svc.saved_put(self._body()))
            return
        match = re.fullmatch(API_PREFIX + r'/progress/([a-z0-9_-]+)', path)
        if match:
            self._json(*self.svc.progress_post(match.group(1), self._body()))
            return
        match = re.fullmatch(API_PREFIX + r'/expr-binding/(mb-[a-z0-9]+)', path)
        if match:
            self._json(*self.svc.expr_binding_put(match.group(1), self._body()))
            return
        if path == API_PREFIX + '/assets':
            self._json(*self.svc.assets_start(self._body()))
            return
        if path == API_PREFIX + '/sources':
            self._json(*self.svc.sources_put(self._body()))
            return
        if path == API_PREFIX + '/upload':
            self._json(*self.svc.upload(self._body()))
            return
        if path == API_PREFIX + '/her':
            self._json(*self.svc.her_put(self._body()))
            return
        if path == API_PREFIX + '/her/run':
            self._json(*self.svc.her_run(self._body()))
            return
        if path == API_PREFIX + '/cast/build':
            self._json(*self.svc.cast_build(self._body()))
            return
        match = re.fullmatch(API_PREFIX + r'/saved/(sv-[a-f0-9]+)/delete', path)
        if match:
            self._json(*self.svc.saved_delete(match.group(1)))
            return
        match = re.fullmatch(API_PREFIX + r'/saved/(sv-[a-f0-9]+)/warm', path)
        if match:
            self._json(*self.svc.saved_warm(match.group(1)))
            return
        if path == API_PREFIX + '/voice/warm':
            self._json(*self.svc.warm_lines(self._body()))
            return
        if path == API_PREFIX + '/talk':
            self._json(*self.svc.talk(self._body()))
            return
        if path == API_PREFIX + '/edit':
            self._json(*self.svc.edit(self._body()))
            return
        if path == API_PREFIX + '/cg':
            self._json(*self.svc.cg_start(self._body()))
            return
        if path == API_PREFIX + '/cg/variant':
            self._json(*self.svc.cg_variant_start(self._body()))
            return
        self._json(404, {'ok': False, 'reason': 'gen_route_not_allowed'})


class GenServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, service, log_sink=None):
        super().__init__(addr, Handler)
        self.service = service
        self.logs = []
        self._sink = log_sink

    def record(self, fmt, *args):
        line = fmt % args if args else fmt
        self.logs.append(line)
        if callable(self._sink):
            self._sink(line)


# ---------------------------------------------------------------- CLI

def build_parser():
    ap = argparse.ArgumentParser(description='小剧场生成服务')
    ap.add_argument('--port', type=int, default=DEFAULT_PORT)
    ap.add_argument('--root', default=gal_paths.USER_ROOT,
                    help='用户存储根（只读：记忆与 config）')
    ap.add_argument('--upstream', default=DEFAULT_UPSTREAM)
    ap.add_argument('--port-file', default='', help='write the bound port here (use with --port 0)')
    ap.add_argument('--allow-model-calls', action='store_true',
                    help='允许真实调用模型（缺省一律拒绝）')
    ap.add_argument('--max-output-tokens', type=int,
                    default=DEFAULT_MAX_OUTPUT_TOKENS,
                    help='单次输出 token 上限（供应商硬限制，默认 8192）')
    ap.add_argument('--fake-model', action='store_true',
                    help='用本地脚本化模型走完整链路（零网络、零额度；试导入专用）')
    ap.add_argument('--max-calls-per-job', type=int, default=DEFAULT_MAX_CALLS)
    ap.add_argument('--max-input-tokens', type=int,
                    default=DEFAULT_MAX_INPUT_TOKENS)
    ap.add_argument('--model-slot', default='conversation')
    ap.add_argument('--quiet', action='store_true')
    return ap


def _ensure_venv():
    """M18: the generation service depends on pydantic / pypinyin in the source copy's .venv.
    When launched by another Python (e.g. Orkas's bundled runtime), re-exec automatically with the .venv interpreter;
    otherwise "AI story writing" fails at the outline step with No module named 'pydantic'."""
    try:
        import pydantic  # noqa: F401
        return
    except Exception:
        pass
    venv_py = os.path.join(NEKO_SRC, '.venv', 'Scripts', 'python.exe')
    if os.environ.get('GEN_SERVICE_REEXEC') or not os.path.exists(venv_py):
        print('警告：当前 Python 缺少 pydantic，AI 写剧本会失败；请用 %s 启动' % venv_py, flush=True)
        return
    import subprocess
    env = dict(os.environ, GEN_SERVICE_REEXEC='1')
    print('当前 Python 缺少 pydantic，改用 %s 重新启动' % venv_py, flush=True)
    sys.exit(subprocess.call([venv_py, '-I', os.path.abspath(__file__)] + sys.argv[1:], env=env))


def main(argv=None):
    _ensure_venv()
    args = build_parser().parse_args(argv)

    service = GenService(
        root=args.root,
        allow_model_calls=args.allow_model_calls,
        fake_model=args.fake_model,
        max_output_tokens=args.max_output_tokens,
        max_calls_per_job=args.max_calls_per_job,
        max_input_tokens=args.max_input_tokens,
        model_slot=args.model_slot,
        upstream=args.upstream,
        logger=None if args.quiet else (lambda line: print(line, flush=True)),
    )
    # B1：必须**先**从用户默认根读取配置与创作名字（内存快照），
    # 再切到隔离工作区；顺序反过来就会读到隔离根里的测试配置。
    service.capture_user_profile()
    service.warm_tts()
    service.prepare_storage_root()
    service.her_start()   # M54：她自己写剧本的调度（只有用户同意 / 打开开关才会真的写）

    server = GenServer((BIND_HOST, args.port), service,
                       log_sink=None if args.quiet else (lambda l: None))
    host, port = server.server_address[:2]
    if args.port_file:
        # Port 0 asks the OS for a free port; the parent reads it from here.
        with open(args.port_file, 'w', encoding='utf-8') as f:
            f.write(str(port))
    mode = ('fake-model' if args.fake_model else
            ('allowed' if args.allow_model_calls else 'blocked'))
    print('gen_service 监听 http://%s:%d  model_calls=%s  max_calls=%d'
          % (host, port, mode, args.max_calls_per_job), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
