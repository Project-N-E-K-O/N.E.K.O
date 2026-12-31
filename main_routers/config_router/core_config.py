# -*- coding: utf-8 -*-
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Core API config endpoints (/core_api, /api_providers).

Split out of the former monolithic ``main_routers/config_router.py``.
"""

from ._shared import logger, router
from .connectivity import _auto_resolve_provider_urls_for_save

import asyncio
import json
from copy import deepcopy
from fastapi import Request
from fastapi.responses import JSONResponse
from ..shared_state import get_session_manager, get_initialize_character_data
from ..system_router._shared import _validate_local_mutation_request
from utils.asyncio_retirement import await_retirement
from utils.character_memory import character_config_mutation_lock
from utils.file_utils import read_json_async
from utils.cloudsave_runtime import MaintenanceModeError
from utils.config_manager import (
    _as_bool,
    ensure_default_yui_voice_for_free_api,
    get_reserved,
    set_reserved,
)
from utils.config_manager.core_config import custom_asr_slot_key
from utils.config_manager.tier_renames import migrate_renamed_tier_fields
from utils.config_manager.api_protocol_migration import migrate_custom_slot_protocols, normalize_migration_notices
from utils.config_manager.gptsovits_migration import migrate_legacy_gptsovits_provider
from utils.core_config_secrets import (
    CORE_CONFIG_SECRET_SENTINEL,
    is_core_config_secret_placeholder,
    normalize_usable_tts_api_key,
)
from utils.dashscope_region import (
    dashscope_http_url_from_base,
    dashscope_region_from_base,
)
from utils.decision_client.workspace import (
    InvalidWorkspaceHostError,
    normalize_workspace_host,
    stored_workspace_host,
    workspace_id_of,
)
from utils.voice_config import read_legacy_voice_id
from config.api_profiles import ASSIST_WORKSPACE_HOST_FIELDS, TTS_KEY_BOOK_FIELDS
from config.providers import API_PROTOCOL_SLOT_PREFIXES, normalize_api_protocol
from config.ws_events import WsEventType


# Absent-field marker (a stored value may be None).
_MISSING = object()

CORE_CONFIG_MODEL_TYPES = (
    'conversation', 'memory', 'gameMain', 'gameSummary', 'recognition',
    'decision', 'vision', 'agent', 'agentAdvanced', 'agentSmall', 'gameRecognition', 'omni', 'tts', 'image',
    # Speech-recognition slot (main_logic/asr_client/slot.py). Its transport
    # is stored separately in asrModelTransport.
    'asr',
)

# Model types merged away; their saved fields are dropped on the next save.
# 'correction' was merged into 'memory' (the summary slot wins, so nothing is
# carried over). Not listed in CORE_CONFIG_MODEL_TYPES, so GET never returns
# these fields and a stale key stays unreadable.
CORE_CONFIG_RETIRED_MODEL_TYPES = ('correction',)

def _drop_retired_model_fields(core_cfg: dict) -> None:
    """Remove the saved fields of merged-away model types, logging what was dropped.

    Only the provider and model id are logged, never the URL or the key.
    """
    for model_type in CORE_CONFIG_RETIRED_MODEL_TYPES:
        dropped = {
            suffix: core_cfg.pop(f'{model_type}Model{suffix}', None)
            for suffix in ('Provider', 'Url', 'Id', 'ApiKey')
        }
        if any(value not in (None, '') for value in dropped.values()):
            logger.info(
                "Dropped retired %s model slot on save (provider=%r, model=%r); "
                "its work now uses the summary slot",
                model_type, dropped['Provider'] or '', dropped['Id'] or '',
            )


CORE_CONFIG_ASSIST_API_KEY_FIELDS = (
    'assistApiKeyQwen', 'assistApiKeyQwenIntl', 'assistApiKeyOpenai',
    'assistApiKeyDeepseek', 'assistApiKeyGlm', 'assistApiKeyStep',
    'assistApiKeySilicon', 'assistApiKeyGemini', 'assistApiKeyKimi',
    'assistApiKeyDoubao', 'assistApiKeyDoubaoTts', 'assistApiKeyQwenTokenPlan',
    'assistApiKeyMinimax',
    'assistApiKeyMinimaxIntl', 'assistApiKeyMimo',
    'assistApiKeyMimoTokenPlan', 'assistApiKeyElevenlabs', 'assistApiKeyGrok',
    'assistApiKeyClaude', 'assistApiKeyKimiCode', 'assistApiKeyOpenrouter',
    'assistApiKeyOrcarouter',
    'assistApiKeyRequesty',
    'assistApiKeyOpper',
    'assistApiKeyAtlascloud',
    'assistApiKeyStandardcompute',
    'assistApiKeyCheaperinference',
    'assistApiKeyMartllm',
    'assistApiKeyWorldrouter',
    'assistApiKeyNodecode',
    'assistApiKeyHopscotch',
    'assistApiKeyQuicksilverpro',
)

# Bailian workspace API Hosts (core_config.json field names, legacy ID-only
# field names), one pair per provider.
CORE_CONFIG_WORKSPACE_HOST_FIELDS = tuple(
    (file_field, legacy_field) for file_field, legacy_field, _config_key in ASSIST_WORKSPACE_HOST_FIELDS.values()
)

CORE_CONFIG_MODEL_API_KEY_FIELDS = tuple(
    f'{model_type}ModelApiKey' for model_type in CORE_CONFIG_MODEL_TYPES
)

CORE_CONFIG_VOICE_MANAGEMENT_SECRET_FIELDS = (
    'doubaoVoiceManagementAccessKey', 'doubaoVoiceManagementSecretKey',
)
CORE_CONFIG_VOICE_MANAGEMENT_CONTEXT_FIELDS = (
    'doubaoVoiceManagementAppId', 'doubaoVoiceManagementProjectName',
)

CORE_CONFIG_PROVIDER_API_KEY_FIELDS = frozenset(
    CORE_CONFIG_ASSIST_API_KEY_FIELDS
)

# Config-file field names.  The GET response uses ``api_key`` for
# ``coreApiKey``; all other secret names are identical in both directions.
CORE_CONFIG_SECRET_FIELDS = (
    'coreApiKey',
    *CORE_CONFIG_ASSIST_API_KEY_FIELDS,
    'mcpToken',
    *CORE_CONFIG_MODEL_API_KEY_FIELDS,
    *CORE_CONFIG_VOICE_MANAGEMENT_SECRET_FIELDS,
)


def redact_core_config_secret(value, *, preserve_free_access: bool = False) -> str:
    """Replace a non-empty config secret with the public response sentinel."""
    if value is None or value == '':
        return ''
    if preserve_free_access and value == 'free-access':
        return 'free-access'
    return CORE_CONFIG_SECRET_SENTINEL


def mask_core_config_secret_for_display(value) -> str:
    """Return a safe, non-reversible partial display for a stored secret.

    Only the first and last three characters are exposed, and only when the
    secret is long enough that those fragments cannot disclose it in full.
    """
    if value is None or value == '' or value == 'free-access':
        return ''
    value = str(value)
    # A three-character prefix/suffix would disclose a short credential in full.
    if len(value) < 9:
        return '••••••••••••'
    prefix, suffix = value[:3], value[-3:]
    if '*' in prefix or '*' in suffix:
        return '••••••••••••'
    return f'{prefix}{"*" * (len(value) - 6)}{suffix}'


def apply_core_config_secret_update(target: dict, source: dict, field: str) -> bool:
    """Apply a submitted secret unless it is a keep-existing placeholder.

    Returns ``True`` only when the field was written.  In particular, an empty
    string is a real update so optional credentials can be explicitly cleared.
    """
    if field not in source or is_core_config_secret_placeholder(source[field]):
        return False
    target[field] = source[field]
    return True


def get_core_config_provider_api_key_field(provider, api_key_registry):
    """Resolve a provider's config field through the allowlisted registry."""
    if not isinstance(provider, str) or not isinstance(api_key_registry, dict):
        return None
    provider_config = api_key_registry.get(provider)
    if not isinstance(provider_config, dict):
        return None
    field = provider_config.get('config_field')
    if field not in CORE_CONFIG_PROVIDER_API_KEY_FIELDS:
        return None
    return field


_LEGACY_COSYVOICE_QWEN_SPEC = (
    ('domestic', 'qwen', 'assistApiKeyQwen'),
    ('intl', 'qwen_intl', 'assistApiKeyQwenIntl'),
)
_LEGACY_COSYVOICE_BY_BOOK_FIELD = {
    book_field: (region, provider_key)
    for region, provider_key, book_field in _LEGACY_COSYVOICE_QWEN_SPEC
}


def _legacy_cosyvoice_dashscope_key(cfg: dict, *, region: str = 'domestic') -> str:
    """Return a verified domestic or intl DashScope key stored only in an active legacy cosyvoice slot."""
    if not isinstance(cfg, dict):
        return ''
    if not _as_bool(cfg.get('enableCustomApi', False)):
        return ''
    slot_provider = str(cfg.get('ttsModelProvider') or '').strip().lower()
    if slot_provider != 'cosyvoice':
        return ''
    slot_url = str(cfg.get('ttsModelUrl') or '').strip()
    if not slot_url or dashscope_region_from_base(slot_url, require_https=True) != region:
        return ''
    return normalize_usable_tts_api_key(cfg.get('ttsModelApiKey'))


def _effective_intl_cosyvoice_key(cfg: dict) -> str:
    """Return the effective international CosyVoice key for ``cfg`` (Key Book > same-provider core)."""
    if not isinstance(cfg, dict):
        return ''
    dedicated = normalize_usable_tts_api_key(cfg.get('assistApiKeyQwenIntl'))
    if dedicated:
        return dedicated
    core_api = str(cfg.get('coreApi') or 'qwen').strip().lower()
    if core_api == 'qwen_intl':
        core_key = normalize_usable_tts_api_key(cfg.get('coreApiKey'))
        return '' if core_key == 'free-access' else core_key
    return ''


def _preserve_legacy_intl_cosyvoice_endpoint(core_cfg: dict, existing_core_cfg: dict) -> bool:
    """Pin a verified intl DashScope legacy slot endpoint in ``cosyvoiceIntlBaseUrl``.

    Stored independently from ``resolvedProviderUrls['assist:qwen_intl']`` so
    text-LLM connectivity probes and voice-rebinding previews cannot overwrite
    or clear the imported CosyVoice voice endpoint/scope_id.
    """
    pinned_url = dashscope_http_url_from_base(
        str(existing_core_cfg.get('ttsModelUrl') or ''),
        require_https=True,
    )
    if (
        pinned_url
        and dashscope_region_from_base(pinned_url, require_https=True) == 'intl'
    ):
        core_cfg['cosyvoiceIntlBaseUrl'] = pinned_url
        return True
    return False


def _provider_has_effective_core_fallback(cfg: dict, provider_key: str) -> bool:
    """Whether ``cfg`` already resolves ``provider_key`` via coreApi/assistApi -> coreApiKey."""
    if not isinstance(cfg, dict):
        return False
    core_api = str(cfg.get('coreApi') or 'qwen').strip().lower()
    assist_api = str(cfg.get('assistApi') or '').strip().lower()
    if not assist_api:
        assist_api = 'free' if core_api == 'free' else 'qwen'
    if provider_key not in (core_api, assist_api):
        return False
    core_key = str(cfg.get('coreApiKey') or '').strip()
    return bool(
        core_key
        and core_key != 'free-access'
        and not is_core_config_secret_placeholder(core_key)
    )


@router.get("/core_api")
async def get_core_config_api():
    """Get the core config (API keys)."""
    try:
        # Try reading core_config.json
        try:
            from utils.config_manager import get_config_manager
            config_manager = get_config_manager()
            core_config_path = str(config_manager.get_runtime_config_path('core_config.json'))
            core_cfg = await read_json_async(core_config_path)
            # Old tier names (emotion / summary) are shown under the new ones.
            migrate_renamed_tier_fields(core_cfg)
            migrate_custom_slot_protocols(core_cfg)
            migrate_legacy_gptsovits_provider(core_cfg)
            api_key = core_cfg.get('coreApiKey', '')
            runtime_core_config = await config_manager.aget_core_config()
        except FileNotFoundError:
            # If absent, return CORE_API_KEY from current configuration
            _config_manager = get_config_manager()
            core_config = await _config_manager.aget_core_config()
            runtime_core_config = core_config
            api_key = core_config.get('CORE_API_KEY','')
            # Create empty configuration for default returns
            core_cfg = {}
            runtime_core_api_provider = core_config.get('CORE_API_TYPE') or ''
            runtime_assist_api_provider = core_config.get('assistApi') or ''
        else:
            runtime_core_api_provider = ''
            runtime_assist_api_provider = ''
        
        # Old core_config.json may contain only coreApiKey without assistApiKey* fields;
        # match ConfigManager.get_core_config() fallback logic,
        # but only fall back to providers matching coreApi / assistApi,
        # avoiding incompatible keys populated into other providers.
        fallback_key = api_key if api_key != 'free-access' else ''
        _core_api_provider = core_cfg.get('coreApi') or runtime_core_api_provider or 'qwen'
        _assist_api_provider = core_cfg.get('assistApi') or runtime_assist_api_provider
        if not _assist_api_provider:
            _assist_api_provider = 'free' if _core_api_provider == 'free' else 'qwen'
        realtime_config = await config_manager.aget_model_api_config(
            'realtime',
            core_config=runtime_core_config,
        )
        _effective_core_api_provider = str(
            realtime_config.get('api_type')
            or runtime_core_config.get('CORE_API_TYPE')
            or _core_api_provider
        ).strip().lower()
        from main_logic.asr_client import (
            AsrConfigRead,
            get_asr_core_capabilities,
            is_local_asr_available,
            read_asr_config,
        )
        _core_asr_capabilities = get_asr_core_capabilities(
            _effective_core_api_provider
        )
        try:
            # The sessions' own strict read, so the panel reports what they
            # do: the plain snapshot above reads an unreadable file as the
            # defaults, where the slot is off.
            _asr_config = await asyncio.to_thread(read_asr_config)
        except Exception:
            logger.warning('Unable to resolve the speech-recognition slot', exc_info=True)
            _asr_config = AsrConfigRead(config=None)
        # Unreadable: unknown (None), never "no slot" -- sessions fail closed then.
        _asr_slot_known = _asr_config.config is not None
        _asr_slot = _asr_config.slot
        try:
            # find_spec walks sys.path finders; keep it off the event loop.
            _local_asr_available = await asyncio.to_thread(is_local_asr_available)
        except Exception:
            logger.warning('Unable to probe local ASR availability', exc_info=True)
            _local_asr_available = False
        # Assist-only providers never borrow coreApiKey, matching get_core_config().
        from utils.config_manager import get_core_api_profiles
        _core_capable_providers = set(await asyncio.to_thread(get_core_api_profiles))
        _fallback_providers = (
            {_core_api_provider, _assist_api_provider} & _core_capable_providers
        )
        # A TTS-only provider with its own Key Book entry shares the TTS slot key while selected.
        _tts_slot_provider = str(core_cfg.get('ttsModelProvider') or '').strip()

        def _tts_shared_key(provider: str) -> str:
            return core_cfg.get('ttsModelApiKey', '') if _tts_slot_provider == provider else ''

        def _fb(provider: str) -> str:
            """Fall back to coreApiKey only when the provider matches the user-selected coreApi/assistApi."""
            return fallback_key if provider in _fallback_providers else ''

        def _qwen_book_or_fb(raw_value: object, provider: str, legacy_region: str) -> str:
            raw_str = raw_value.strip() if isinstance(raw_value, str) else ''
            usable = normalize_usable_tts_api_key(raw_str)
            if usable:
                return usable
            # Match get_core_config(): a stale masked placeholder in the dedicated
            # Qwen field may fall back only to a same-provider coreApiKey (never a
            # cross-provider assist fallback), then to a verified legacy slot.
            fb_key = (
                (normalize_usable_tts_api_key(fallback_key) if _core_api_provider == provider else '')
                if raw_str
                else _fb(provider)
            )
            return fb_key or _legacy_cosyvoice_dashscope_key(core_cfg, region=legacy_region)

        response = {
            "api_key": api_key,
            "coreApi": _core_api_provider,
            "effectiveCoreApi": _effective_core_api_provider,
            "supportsIndependentAsr": (
                None
                if _core_asr_capabilities is None
                else _core_asr_capabilities.supports_independent_asr
            ),
            # Whether the optional local ASR dependency is installed. Packaged
            # builds do not ship it, so the settings UI hides the option.
            "localAsrAvailable": _local_asr_available,
            # The speech-recognition slot, when it overrides the Core's ASR
            # (on every Core, the free Core included). The microphone panel
            # shows it instead of the Core route and the local-ASR choice.
            # None while the core config cannot be read (unknown).
            "asrSlotActive": (_asr_slot is not None) if _asr_slot_known else None,
            "asrSlotProvider": _asr_slot.vendor if _asr_slot is not None else None,
            # "implemented", or why the active slot cannot run yet
            # ("missing_credentials", "misconfigured"); sessions fail closed.
            "asrSlotAvailability": _asr_slot.availability.value if _asr_slot is not None else None,
            "assistApi": _assist_api_provider,
            "assistApiKeyQwen": _qwen_book_or_fb(
                core_cfg.get('assistApiKeyQwen', ''), 'qwen', 'domestic',
            ),
            "assistApiKeyQwenIntl": _qwen_book_or_fb(
                core_cfg.get('assistApiKeyQwenIntl', ''), 'qwen_intl', 'intl',
            ),
            "assistApiKeyOpenai": core_cfg.get('assistApiKeyOpenai', '') or _fb('openai'),
            "assistApiKeyGlm": core_cfg.get('assistApiKeyGlm', '') or _fb('glm'),
            "assistApiKeyStep": core_cfg.get('assistApiKeyStep', '') or _fb('step'),
            "assistApiKeySilicon": core_cfg.get('assistApiKeySilicon', '') or _fb('silicon'),
            "assistApiKeyGemini": core_cfg.get('assistApiKeyGemini', '') or _fb('gemini'),
            "assistApiKeyKimi": core_cfg.get('assistApiKeyKimi', '') or _fb('kimi'),
            "assistApiKeyKimiCode": core_cfg.get('assistApiKeyKimiCode', '') or _fb('kimi_code'),
            "assistApiKeyDeepseek": core_cfg.get('assistApiKeyDeepseek', '') or _fb('deepseek'),
            "assistApiKeyDoubao": core_cfg.get('assistApiKeyDoubao', '') or _fb('doubao'),
            "assistApiKeyDoubaoTts": core_cfg.get('assistApiKeyDoubaoTts', '') or _tts_shared_key('doubao_tts'),
            "assistApiKeyQwenTokenPlan": core_cfg.get('assistApiKeyQwenTokenPlan', '') or _tts_shared_key('qwen_token_plan'),
            # MiniMax/MiMo are assist-only TTS providers, so coreApiKey may be incompatible;
            # do not fall back and inject an invalid TTS credential causing 401.
            "assistApiKeyMinimax": core_cfg.get('assistApiKeyMinimax', ''),
            "assistApiKeyMinimaxIntl": core_cfg.get('assistApiKeyMinimaxIntl', ''),
            "assistApiKeyMimo": core_cfg.get('assistApiKeyMimo', ''),
            "useMimoTokenPlan": core_cfg.get('useMimoTokenPlan', False) is True or str(core_cfg.get('useMimoTokenPlan', False)).lower() in ('true', '1', 'yes', 'on'),
            "assistApiKeyMimoTokenPlan": core_cfg.get('assistApiKeyMimoTokenPlan', ''),
            "assistApiKeyElevenlabs": core_cfg.get('assistApiKeyElevenlabs', ''),
            "assistApiKeyGrok": core_cfg.get('assistApiKeyGrok', '') or _fb('grok'),
            "assistApiKeyClaude": core_cfg.get('assistApiKeyClaude', '') or _fb('claude'),
            "assistApiKeyOpenrouter": core_cfg.get('assistApiKeyOpenrouter', '') or _fb('openrouter'),
            "assistApiKeyOrcarouter": core_cfg.get('assistApiKeyOrcarouter', '') or _fb('orcarouter'),
            "assistApiKeyRequesty": core_cfg.get('assistApiKeyRequesty', ''),
            "assistApiKeyOpper": core_cfg.get('assistApiKeyOpper', ''),
            "assistApiKeyAtlascloud": core_cfg.get('assistApiKeyAtlascloud', ''),
            "assistApiKeyStandardcompute": core_cfg.get('assistApiKeyStandardcompute', ''),
            "assistApiKeyCheaperinference": core_cfg.get('assistApiKeyCheaperinference', ''),
            "assistApiKeyMartllm": core_cfg.get('assistApiKeyMartllm', ''),
            "assistApiKeyWorldrouter": core_cfg.get('assistApiKeyWorldrouter', ''),
            "assistApiKeyNodecode": core_cfg.get('assistApiKeyNodecode', ''),
            "assistApiKeyHopscotch": core_cfg.get('assistApiKeyHopscotch', ''),
            "assistApiKeyQuicksilverpro": core_cfg.get('assistApiKeyQuicksilverpro', ''),
            # Bailian workspace hosts are not secrets; an invalid stored value reads as unset.
            **{
                file_field: stored_workspace_host(core_cfg, file_field, legacy_field)
                for file_field, legacy_field in CORE_CONFIG_WORKSPACE_HOST_FIELDS
            },
            # A settings page loaded before the host field existed reads only the
            # ID-only field and posts it back on save; give it the saved host's ID
            # so that save does not clear the workspace.
            **{
                legacy_field: workspace_id_of(stored_workspace_host(core_cfg, file_field, legacy_field))
                for file_field, legacy_field in CORE_CONFIG_WORKSPACE_HOST_FIELDS
            },
            "mcpToken": core_cfg.get('mcpToken', ''),
            "openclawUrl": core_cfg.get('openclawUrl'),
            "openclawTimeout": core_cfg.get('openclawTimeout'),
            "openclawDefaultSenderId": core_cfg.get('openclawDefaultSenderId'),
            "enableCustomApi": core_cfg.get('enableCustomApi', False),
            "resolvedProviderUrls": core_cfg.get('resolvedProviderUrls', {}) if isinstance(core_cfg.get('resolvedProviderUrls'), dict) else {},
            # Custom API fields: Provider / Url / Id / ApiKey per model type
            **{
                f'{mt}Model{suffix}': core_cfg.get(f'{mt}Model{suffix}', '')
                for mt in CORE_CONFIG_MODEL_TYPES
                for suffix in ('Provider', 'Url', 'Id', 'ApiKey')
            },
            # Interface protocol of each text slot ('' = OpenAI-compatible, no rewriting).
            **{
                f'{prefix}ModelApiProtocol': normalize_api_protocol(core_cfg.get(f'{prefix}ModelApiProtocol'))
                for prefix in API_PROTOCOL_SLOT_PREFIXES
            },
            # Old custom slots whose provider the page should ask the user to pick (shown once).
            "apiProtocolMigrationNotices": normalize_migration_notices(core_cfg.get('apiProtocolMigrationNotices')),
            "asrModelTransport": core_cfg.get('asrModelTransport', ''),
            "gptsovitsEnabled": core_cfg.get('gptsovitsEnabled'),
            "ttsProvider": core_cfg.get('ttsProvider', ''),
            "ttsVoiceId": core_cfg.get('ttsVoiceId', ''),
            "disableTts": core_cfg.get('disableTts', False) is True or str(core_cfg.get('disableTts', False)).lower() in ('true', '1', 'yes', 'on'),
            "success": True
        }
        for field in CORE_CONFIG_VOICE_MANAGEMENT_CONTEXT_FIELDS:
            response[field] = core_cfg.get(field, '')
        for field in CORE_CONFIG_VOICE_MANAGEMENT_SECRET_FIELDS:
            value = core_cfg.get(field, '')
            response[field] = redact_core_config_secret(value)
            response[f'{field}_display'] = mask_core_config_secret_for_display(value)
        response['api_key'] = redact_core_config_secret(
            response['api_key'],
            preserve_free_access=True,
        )
        # Keep the POST contract as a sentinel while offering a separate,
        # non-reversible value for settings-page display.
        response['api_key_display'] = mask_core_config_secret_for_display(api_key)
        # The assist input needs only its currently selected provider's mask.
        # Resolve through the canonical registry instead of exposing a display
        # fragment for every Key Book entry.
        response['assist_api_key_display'] = ''
        try:
            from utils.api_config_loader import get_config

            provider_config = await asyncio.to_thread(get_config)
            api_key_registry = (
                provider_config.get('api_key_registry', {})
                if isinstance(provider_config, dict)
                else {}
            )
            assist_key_field = get_core_config_provider_api_key_field(
                _assist_api_provider,
                api_key_registry,
            )
            if assist_key_field:
                response['assist_api_key_display'] = mask_core_config_secret_for_display(
                    response.get(assist_key_field, '')
                )
        except Exception:
            logger.warning('Unable to build assist API key display mask', exc_info=True)
        for field in (
            *CORE_CONFIG_ASSIST_API_KEY_FIELDS,
            'mcpToken',
            *CORE_CONFIG_MODEL_API_KEY_FIELDS,
        ):
            response[field] = redact_core_config_secret(response[field])
        return response
    except Exception as e:
        return {
            "success": False,
            "error": str(e)
        }


# Serialize /core_api saves at request level, separately from core_config.json file locking:
# each save computes derived fields from a snapshot (resolvedProviderUrls, Key Book slot migrations, etc.),
# then merges differences into the latest file. Interleaved /core_api requests can combine A's provider
# with B's resolvedProviderUrls based on the old provider, a combination nobody submitted. Serialization ensures
# each later snapshot contains the preceding save's result. Other writers such as memory switches use unrelated keys,
# remain outside this lock, and persist normally during URL resolution.
# Lock only snapshot read → disk write, releasing immediately afterward; frontend notification / session ending / configuration reload
# may block on slow WebSockets and must not delay subsequent saves.
_core_api_save_lock = asyncio.Lock()


def _characters_losing_voice(config_manager, old_core_cfg: dict, new_core_cfg: dict) -> dict[str, str]:
    """``{character: voice_id}`` this save takes the speaker away from (blocking; run in a thread)."""
    # Importing it also registers the TTS providers the dispatch rules are asked through.
    from main_logic.tts_client import chosen_settings_tts_voice_id
    from utils.config_manager.voice_rebinding import characters_losing_voice

    return characters_losing_voice(
        config_manager, old_core_cfg, new_core_cfg, settings_voice_of=chosen_settings_tts_voice_id,
    )


async def _clear_lost_voices(config_manager, lost_voices: dict[str, str]) -> None:
    """Clear the given characters' voices, skipping any that changed since they were judged."""
    async with character_config_mutation_lock:
        # Written back whole below, so it has to be what is on disk: an unreadable file must
        # fail here instead of being replaced by an older cached copy.
        characters = await config_manager.aload_characters(require_authoritative=True)
        cleared = 0
        for name, voice_id in lost_voices.items():
            character = (characters.get('猫娘') or {}).get(name)
            if not isinstance(character, dict):
                continue
            current = read_legacy_voice_id(
                get_reserved(character, 'voice_id', default='', legacy_keys=('voice_id',))
            )
            if current == voice_id:
                set_reserved(character, 'voice_id', '')
                cleared += 1
        if cleared:
            await config_manager.asave_characters(characters)
            logger.info("本次保存换掉了 %d 个角色音色的服务商或账号，已清空这些音色", cleared)


@router.post("/core_api")
async def update_core_config(request: Request):
    """Update the core config (API keys); the snapshot-to-write section runs one save at a time.

    With ``previewVoiceChanges: true`` nothing is saved: the answer lists, in
    ``voices_affected``, the characters whose voice this same save would clear.
    """
    save_lock_held = False
    try:
        media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if media_type != "application/json":
            return JSONResponse(
                {"success": False, "error": "Content-Type must be application/json"},
                status_code=415,
            )
        try:
            data = await request.json()
        except (ValueError, UnicodeDecodeError, RecursionError):
            return JSONResponse({"success": False, "error": "无效的JSON数据"}, status_code=400)
        if not isinstance(data, dict):
            return JSONResponse({"success": False, "error": "无效的数据"}, status_code=400)
        # Legacy desktop shell (N.E.K.O.-PC pet-preference-actions.js) posts
        # {"disableTts": bool} via same-origin JSON fetch without X-CSRF-Token (#4019 P2).
        is_legacy_disable_tts_toggle = (
            len(data) == 1
            and "disableTts" in data
            and isinstance(data["disableTts"], bool)
        )
        validation_error = _validate_local_mutation_request(
            request,
            payload=data,
            error_defaults={"success": False},
            require_csrf=not is_legacy_disable_tts_toggle,
        )
        if validation_error is not None:
            return validation_error
        if not data:
            return {"success": False, "error": "无效的数据"}
        # A settings page opened before the upgrade still posts the old tier names.
        migrate_renamed_tier_fields(data)
        # Not migrate_custom_slot_protocols(data): a posted body carries masked secrets
        # (the key match it needs cannot be checked) and only the fields the page sent.
        # The saved file is migrated below (existing_core_cfg / fresh_cfg), and the
        # page itself always posts every slot's protocol.
        
        enable_custom_api = data.get('enableCustomApi', False)

        # Save to core_config.json
        from utils.config_manager import get_config_manager
        config_manager = get_config_manager()
        
        # Read request bodies outside the lock so slow uploads do not delay other saves. Everything from here through persistence
        # depends on the configuration snapshot and must hold the lock.
        await _core_api_save_lock.acquire()
        save_lock_held = True

        # Build configuration by loading existing values, then overlaying this submission.
        # Match the frontend API-management book, avoiding accidental clearing of omitted fields.
        # Start empty only when the file is absent; reject saves when existing files cannot be read/parsed.
        # Previously swallowing these failures as {} overwrote the entire corrupt file with only this submission's few fields.
        # Use this snapshot only for decisions/diff calculation; actual writes use aupdate_json_config below.
        from utils.config_manager.json_update import (
            json_values_equal,
            load_json_config_snapshot,
        )
        try:
            existing_core_cfg = await asyncio.to_thread(
                load_json_config_snapshot, config_manager, 'core_config.json'
            )
        except Exception as exc:
            logger.warning(f"读取 core_config.json 失败，拒绝保存以免覆盖原文件: {exc}")
            return {
                "success": False,
                "error": "core_config.json 读取失败（文件可能已损坏），为避免覆盖现有配置，本次未保存",
            }
        # Everything below (connectivity targets included) reads the current tier names;
        # a partial update must see a file restored with the old ones the same way.
        migrate_renamed_tier_fields(existing_core_cfg)
        migrate_custom_slot_protocols(existing_core_cfg)
        _tts_provider_before_migration = existing_core_cfg.get('ttsModelProvider', _MISSING)
        _gptsovits_migrated = migrate_legacy_gptsovits_provider(existing_core_cfg) and (
            existing_core_cfg.get('ttsModelProvider', _MISSING) != _tts_provider_before_migration
        )
        core_cfg = deepcopy(existing_core_cfg)
        if _gptsovits_migrated and data.get('gptsovitsEnabled') is False and 'ttsModelProvider' not in data:
            # This very request turns the old switch off: it wins over the provider the
            # one-time migration just derived from the same old config. Once the provider
            # is stored (migrated earlier or picked by the user), it decides alone, as for
            # any explicit provider since #1830: the old switch no longer turns it off,
            # and no client in this repository sends that switch any more.
            # Startup already runs and persists the migration, so a normal save never
            # gets here: this only covers a config file replaced while the app runs
            # (or written before the migration existed) and saved by an old client.
            if _tts_provider_before_migration is _MISSING:
                core_cfg.pop('ttsModelProvider', None)
            else:
                core_cfg['ttsModelProvider'] = _tts_provider_before_migration

        def _incoming_provider(field, error_message):
            if field not in data:
                return None
            provider = data.get(field)
            if provider is not None and not isinstance(provider, str):
                raise TypeError(error_message)
            provider = (provider or "").strip()
            return provider or None

        def _stored_provider(field):
            provider = core_cfg.get(field)
            if not isinstance(provider, str):
                return None
            provider = provider.strip()
            return provider or None

        try:
            incoming_core_api = _incoming_provider('coreApi', 'coreApi must be a string')
            incoming_assist_api = _incoming_provider('assistApi', 'assistApi must be a string')
        except TypeError as exc:
            return {"success": False, "error": str(exc)}

        stored_core_api = _stored_provider('coreApi') or 'qwen'
        effective_core_api = incoming_core_api or stored_core_api
        core_uses_free_provider = effective_core_api == 'free'
        stored_assist_api = _stored_provider('assistApi')
        effective_assist_api = incoming_assist_api or stored_assist_api
        if not effective_assist_api:
            effective_assist_api = 'free' if core_uses_free_provider else 'qwen'

        def _usable_provider_api_key(value):
            if not isinstance(value, str):
                return ''
            normalized = value.strip()
            if (
                not normalized
                or normalized == 'free-access'
                or is_core_config_secret_placeholder(normalized)
            ):
                return ''
            return normalized

        provider_changed = bool(
            incoming_core_api and incoming_core_api != stored_core_api
        )
        core_key_is_placeholder = (
            'coreApiKey' in data
            and is_core_config_secret_placeholder(data['coreApiKey'])
        )
        stored_core_api_key = _usable_provider_api_key(
            core_cfg.get('coreApiKey', '')
        )
        needs_provider_key_promotion = (
            core_key_is_placeholder
            and (provider_changed or not stored_core_api_key)
        )
        promoted_core_api_key = None
        promoted_legacy_cosyvoice_region = ''

        if provider_changed or needs_provider_key_promotion:
            from utils.api_config_loader import get_config

            provider_config = await asyncio.to_thread(get_config)
            api_key_registry = (
                provider_config.get('api_key_registry', {})
                if isinstance(provider_config, dict)
                else {}
            )

            def _asr_slot_reads_key_book_field(field):
                """Whether the active speech-recognition slot sends ``field``.

                Asks the snapshot's own rule (``asr_slot_key_book_provider``)
                with this save's values over the stored ones, so the entry
                kept here is exactly the one the slot will send.
                """
                from utils.config_manager import _as_bool
                from utils.config_manager.core_config import asr_slot_key_book_provider

                custom_api_on = (
                    data['enableCustomApi'] if 'enableCustomApi' in data
                    else core_cfg.get('enableCustomApi', False)
                )
                # The snapshot's own switch rule, so 2 or "2" counts as on here too.
                if not _as_bool(custom_api_on):
                    return False
                asr_provider = asr_slot_key_book_provider({
                    'asrModelProvider': data.get('asrModelProvider', core_cfg.get('asrModelProvider')),
                })
                return bool(asr_provider) and get_core_config_provider_api_key_field(
                    asr_provider, api_key_registry,
                ) == field

            # Preserve the old core provider's authoritative key in its Key
            # Book slot before coreApiKey is repointed.  A distinct non-empty
            # key remains authoritative while another feature still reads it
            # (the assist provider, or the speech-recognition slot);
            # otherwise the old slot is stale and must be replaced.
            if provider_changed and stored_core_api != 'free' and stored_core_api_key:
                old_provider_field = get_core_config_provider_api_key_field(
                    stored_core_api,
                    api_key_registry,
                )
                old_provider_key = (
                    _usable_provider_api_key(core_cfg.get(old_provider_field, ''))
                    if old_provider_field
                    else ''
                )
                old_key_still_read_elsewhere = (
                    effective_assist_api == stored_core_api
                    or _asr_slot_reads_key_book_field(old_provider_field)
                )
                if (
                    old_provider_field
                    and (
                        not old_key_still_read_elsewhere
                        or not old_provider_key
                    )
                ):
                    core_cfg[old_provider_field] = stored_core_api_key

            if needs_provider_key_promotion:
                if core_uses_free_provider:
                    promoted_core_api_key = 'free-access'
                else:
                    target_provider_field = get_core_config_provider_api_key_field(
                        effective_core_api,
                        api_key_registry,
                    )
                    if target_provider_field:
                        submitted_target_key = data.get(target_provider_field)
                        if (
                            target_provider_field in data
                            and not is_core_config_secret_placeholder(submitted_target_key)
                        ):
                            target_key = submitted_target_key
                        else:
                            target_key = core_cfg.get(target_provider_field, '')
                            legacy_target = _LEGACY_COSYVOICE_BY_BOOK_FIELD.get(
                                target_provider_field
                            )
                            if (
                                legacy_target
                                and not normalize_usable_tts_api_key(target_key)
                                and not _provider_has_effective_core_fallback(
                                    existing_core_cfg, legacy_target[1],
                                )
                            ):
                                # GET /api/config/core_api only hydrates
                                # assistApiKeyQwen[_Intl] from an active legacy
                                # DashScope cosyvoice slot when no core fallback
                                # shadows that provider. Match that guard so
                                # switching coreApi with a masked sentinel never
                                # silently promotes an unshown slot key (nor
                                # cross-promotes the old core provider's key).
                                target_key = _legacy_cosyvoice_dashscope_key(
                                    existing_core_cfg, region=legacy_target[0],
                                )
                                if target_key:
                                    promoted_legacy_cosyvoice_region = legacy_target[0]
                        promoted_core_api_key = _usable_provider_api_key(target_key)

                    if promoted_core_api_key is None:
                        promoted_core_api_key = ''
                    if not promoted_core_api_key and not enable_custom_api:
                        return {"success": False, "error": "API Key不能为空"}

        def _normalize_core_api_key(value):
            if is_core_config_secret_placeholder(value):
                return promoted_core_api_key
            if value is None:
                raise ValueError("API Key不能为null")
            if not isinstance(value, str):
                raise TypeError("API Key必须是字符串类型")
            return value.strip()

        # Allow missing coreApiKey only when custom APIs are enabled or toggling disableTts alone
        if enable_custom_api:
            # coreApiKey is optional with custom APIs enabled
            if 'coreApiKey' in data:
                try:
                    api_key = _normalize_core_api_key(data['coreApiKey'])
                except (TypeError, ValueError) as exc:
                    return {"success": False, "error": str(exc)}
                if api_key is not None:
                    core_cfg['coreApiKey'] = api_key
        elif is_legacy_disable_tts_toggle:
            # Single-field disableTts toggle never edits provider/key fields; preserve stored credentials.
            pass
        else:
            # Require coreApiKey when custom APIs are disabled
            if 'coreApiKey' not in data and not core_uses_free_provider:
                return {"success": False, "error": "缺少coreApiKey字段"}
            try:
                api_key = (
                    _normalize_core_api_key(data['coreApiKey'])
                    if 'coreApiKey' in data
                    else None
                )
            except (TypeError, ValueError) as exc:
                return {"success": False, "error": str(exc)}
            effective_api_key = (
                core_cfg.get('coreApiKey', '')
                if api_key is None
                else api_key
            )
            if not core_uses_free_provider and not effective_api_key:
                return {"success": False, "error": "API Key不能为空"}
            if api_key is not None:
                core_cfg['coreApiKey'] = api_key
        # Empty coreApi / assistApi means submission before configuration finished loading, with cleared dropdowns.
        # Never overwrite valid saved providers with emptiness; reload would fall back to another provider,
        # silently moving free users away. Write only nonempty values; otherwise retain existing_core_cfg values.
        if incoming_core_api:
            core_cfg['coreApi'] = incoming_core_api
        if incoming_assist_api:
            core_cfg['assistApi'] = incoming_assist_api
        if 'resolvedProviderUrls' in data:
            resolved_urls = data.get('resolvedProviderUrls')
            if not isinstance(resolved_urls, dict):
                return {"success": False, "error": "resolvedProviderUrls must be an object"}
            sanitized_resolved_urls = {}
            for key, value in resolved_urls.items():
                if not isinstance(key, str) or not isinstance(value, str):
                    continue
                normalized_key = key.strip()
                normalized_value = value.strip()
                if normalized_key and normalized_value:
                    sanitized_resolved_urls[normalized_key] = normalized_value
            core_cfg['resolvedProviderUrls'] = sanitized_resolved_urls
        for field in (
            *CORE_CONFIG_ASSIST_API_KEY_FIELDS, 'mcpToken',
            *CORE_CONFIG_VOICE_MANAGEMENT_SECRET_FIELDS,
        ):
            if field in CORE_CONFIG_VOICE_MANAGEMENT_SECRET_FIELDS and field in data:
                if not isinstance(data[field], str) or len(data[field]) > 2048:
                    return {"success": False, "error": "INVALID_MANAGEMENT_CONFIG"}
            apply_core_config_secret_update(core_cfg, data, field)
        for field in CORE_CONFIG_VOICE_MANAGEMENT_CONTEXT_FIELDS:
            if field in data:
                if not isinstance(data[field], str) or len(data[field]) > 200:
                    return {"success": False, "error": "INVALID_MANAGEMENT_CONFIG"}
                core_cfg[field] = data[field].strip()
        for field, legacy_field in CORE_CONFIG_WORKSPACE_HOST_FIELDS:
            # A page loaded before the host field existed still sends the ID-only field.
            submitted_field = field if field in data else legacy_field if legacy_field in data else ""
            if not submitted_field:
                continue
            # The value becomes part of a hostname: reject anything that is not a
            # workspace ID or a Bailian workspace API Host instead of cleaning it up.
            try:
                submitted = normalize_workspace_host(data[submitted_field])
            except InvalidWorkspaceHostError:
                return {
                    "success": False,
                    "error": "INVALID_WORKSPACE_HOST",
                    "field": submitted_field,
                }
            if submitted_field == legacy_field:
                # An old page only knows the ID: the same bare ID it was given keeps
                # the saved full host (and its region) instead of replacing it. A full
                # host sent under the legacy name is saved as sent; it never equals a
                # bare ID, so its region is not dropped.
                current = stored_workspace_host(core_cfg, field, legacy_field)
                if submitted and submitted == workspace_id_of(current):
                    submitted = current
            core_cfg[field] = submitted
            # The host field replaces the legacy one, which would otherwise come back once it is cleared.
            core_cfg.pop(legacy_field, None)
        if 'openclawUrl' in data:
            # Frontend forms populate original saved values. If startup migration failed to persist (Windows antivirus may block
            # os.replace), this still receives old 8089; writing unchanged would persist the old port again,
            # preventing migration convergence. Normalize again at this save boundary,
            # allowing any user save to complete startup migration.
            _submitted_openclaw_url = data['openclawUrl']
            core_cfg['openclawUrl'] = (
                config_manager._migrated_openclaw_url(_submitted_openclaw_url)
                or _submitted_openclaw_url
            )
        if 'openclawTimeout' in data:
            core_cfg['openclawTimeout'] = data['openclawTimeout']
        if 'openclawDefaultSenderId' in data:
            core_cfg['openclawDefaultSenderId'] = data['openclawDefaultSenderId']
        if 'enableCustomApi' in data:
            core_cfg['enableCustomApi'] = data['enableCustomApi']
        if 'useMimoTokenPlan' in data:
            if not isinstance(data['useMimoTokenPlan'], bool):
                return {"success": False, "error": "useMimoTokenPlan must be a boolean"}
            core_cfg['useMimoTokenPlan'] = data['useMimoTokenPlan']
        if 'gptsovitsEnabled' in data:
            core_cfg['gptsovitsEnabled'] = data['gptsovitsEnabled']
        for field in (
            'ttsProvider',
        ):
            if field in data:
                core_cfg[field] = data[field]
        if 'disableTts' in data:
            if not isinstance(data['disableTts'], bool):
                return {"success": False, "error": "disableTts must be a boolean"}
            core_cfg['disableTts'] = data['disableTts']

        # Capture the stored provider and whether either credential of a TTS
        # provider with its own Key Book entry (Doubao Speech, Bailian Token Plan)
        # was explicitly changed before applying the submitted model fields.
        # A masked value means "keep existing"; an empty string is an explicit
        # clear and must remain distinguishable from that no-op.
        stored_tts_model_provider = str(
            core_cfg.get('ttsModelProvider') or ''
        ).strip().lower()
        # The slot key as stored, before the submitted model fields overwrite it.
        stored_tts_slot_key = str(core_cfg.get('ttsModelApiKey') or '').strip()
        _incoming_tts_provider = str(data.get('ttsModelProvider', '') or '').strip()
        # A partial update that omits ttsModelProvider keeps the stored provider.
        _effective_tts_provider = str(data.get('ttsModelProvider', stored_tts_model_provider) or '').strip().lower()
        _tts_book_field = TTS_KEY_BOOK_FIELDS.get(_effective_tts_provider, '')
        tts_book_key_was_explicitly_updated = bool(_tts_book_field) and (
            _tts_book_field in data
            and not is_core_config_secret_placeholder(data[_tts_book_field])
        )
        tts_model_key_was_explicitly_updated = (
            'ttsModelApiKey' in data
            and not is_core_config_secret_placeholder(data['ttsModelApiKey'])
        )

        # A retained custom credential must never follow an endpoint change.
        if any(field in data for field in (
            "imageModelProvider", "imageModelUrl", "imageModelId", "imageModelApiKey"
        )):
            from utils.image_generation.config import PROVIDERS, resolve_image_config
            if any(not isinstance(data[field], str) for field in (
                "imageModelProvider", "imageModelUrl", "imageModelId", "imageModelApiKey"
            ) if field in data):
                return {"success": False, "error": "Image settings must be strings"}
            candidate = {**core_cfg, **{
                field: data[field] for field in (
                    "imageModelProvider", "imageModelUrl", "imageModelId"
                ) if field in data
            }}
            apply_core_config_secret_update(candidate, data, "imageModelApiKey")
            stored_image_provider = core_cfg.get("imageModelProvider")
            preserve_unknown_image = (
                isinstance(stored_image_provider, str)
                and stored_image_provider not in ("", "disabled")
                and stored_image_provider not in PROVIDERS
                and all(candidate.get(field, "") == core_cfg.get(field, "") for field in (
                    "imageModelProvider", "imageModelUrl", "imageModelId", "imageModelApiKey"
                ))
            )
            # Older builds may retain a future provider, but must not create or edit it.
            if not preserve_unknown_image:
                if core_cfg.get("imageModelApiKey"):
                    old_url = core_cfg.get("imageModelUrl", "")
                    new_url = candidate.get("imageModelUrl", "")
                    from utils.http.url import same_endpoint
                    equivalent_url = (
                        isinstance(old_url, str) and isinstance(new_url, str)
                        and same_endpoint(old_url.strip(), new_url.strip())
                    )
                    if not equivalent_url and core_cfg.get("imageModelApiKey") and (
                        "imageModelApiKey" not in data
                        or is_core_config_secret_placeholder(data["imageModelApiKey"])
                    ):
                        return {"success": False, "error": "Changing image endpoint requires replacing or clearing its API key"}
                try:
                    resolve_image_config(candidate)
                except ValueError as exc:
                    return {"success": False, "error": str(exc)}

        # Speech-recognition slot: reject a selection that could not run (it
        # would only fail closed at session start), and like the image slot,
        # never let a retained key follow an endpoint change.
        _asr_fields = (
            "asrModelProvider", "asrModelTransport", "asrModelUrl", "asrModelId", "asrModelApiKey"
        )
        from utils.config_manager import _as_bool

        # With the master switch off the slot does not run, and the page
        # hides its card: a half-filled selection must not block turning the
        # switch off. Whenever the slot will run after this save it is checked,
        # and the key check below applies either way.
        asr_slot_can_run = _as_bool(
            data["enableCustomApi"] if "enableCustomApi" in data
            else core_cfg.get("enableCustomApi", False)
        )
        # Turning the switch on starts a slot saved while it was off, so it is
        # checked even when this save sends none of the slot's fields.
        asr_switch_turned_on = asr_slot_can_run and not _as_bool(
            existing_core_cfg.get("enableCustomApi", False)
        )
        if any(field in data for field in _asr_fields) or asr_switch_turned_on:
            from main_logic.asr_client.slot import (
                ASR_SLOT_CUSTOM,
                saved_custom_asr_key_may_go_to,
                validate_asr_slot_fields,
            )
            if any(not isinstance(data[field], str) for field in _asr_fields if field in data):
                return {"success": False, "error": "Speech-recognition settings must be strings"}
            asr_candidate = {**core_cfg, **{
                field: data[field] for field in _asr_fields[:-1] if field in data
            }}
            asr_error = validate_asr_slot_fields(
                asr_candidate.get("asrModelProvider"),
                asr_candidate.get("asrModelTransport"),
                asr_candidate.get("asrModelUrl"),
            ) if asr_slot_can_run else None
            if asr_error:
                return {"success": False, "error": asr_error}
            # The custom key may only go where it was saved, so a retained key
            # and the stored asrModelUrl always stay one pair. Only the custom
            # vendor sends asrModelApiKey: a save that stays on custom must
            # keep the key's address, and a save that leaves custom keeps the
            # stored address (a named vendor uses its own fixed URL and
            # follow_core none), so returning to custom later is compared
            # against the address the key was really saved for.
            # The rule the snapshot sends by: a hand-edited 0 is a key too.
            asr_key_retained = bool(custom_asr_slot_key(core_cfg)) and (
                "asrModelApiKey" not in data
                or is_core_config_secret_placeholder(data["asrModelApiKey"])
            )
            new_asr_vendor = str(asr_candidate.get("asrModelProvider") or "").strip().lower()
            if (
                asr_key_retained
                and new_asr_vendor == ASR_SLOT_CUSTOM
                # An unchanged address keeps the key where it was, even a
                # half-filled one saved with the master switch off.
                # (compared without surrounding blanks: the page trims what it sends)
                and str(asr_candidate.get("asrModelUrl") or "").strip()
                != str(core_cfg.get("asrModelUrl") or "").strip()
                and not saved_custom_asr_key_may_go_to(
                    core_cfg.get("asrModelUrl"), asr_candidate.get("asrModelUrl"),
                )
            ):
                return {
                    "success": False,
                    "error": "Changing speech-recognition endpoint requires replacing or clearing its API key",
                }
            if asr_key_retained and new_asr_vendor != ASR_SLOT_CUSTOM:
                data.pop("asrModelUrl", None)
            if "asrModelProvider" in data:
                # One spelling on disk; every reader also compares case-insensitively.
                data["asrModelProvider"] = data["asrModelProvider"].strip().lower()
            if "asrModelTransport" in data:
                core_cfg["asrModelTransport"] = data["asrModelTransport"].strip().lower()

        # Custom API configuration: Provider / Url / Id / ApiKey per model type
        for mt in CORE_CONFIG_MODEL_TYPES:
            for suffix in ['Provider', 'Url', 'Id', 'ApiKey']:
                if mt == 'tts' and suffix != 'Provider' and _effective_tts_provider == 'deepseek':
                    # Older clients may submit DeepSeek's display-only URL or credentials.
                    continue
                field = f'{mt}Model{suffix}'
                if field in data:
                    if suffix == 'ApiKey':
                        apply_core_config_secret_update(core_cfg, data, field)
                    else:
                        core_cfg[field] = data[field]
        for prefix in API_PROTOCOL_SLOT_PREFIXES:
            field = f'{prefix}ModelApiProtocol'
            if field in data:
                # Unknown values are stored as the default, which rewrites nothing.
                core_cfg[field] = normalize_api_protocol(data[field])
        if 'apiProtocolMigrationNotices' in data:
            # The page posts what is left to show (an empty list once the notice was seen).
            core_cfg['apiProtocolMigrationNotices'] = data['apiProtocolMigrationNotices']
        if 'apiProtocolMigrationNotices' in core_cfg:
            # A notice only concerns a slot that is still custom: once the user picked
            # a provider (e.g. the suggested one) it would be stale if the slot later
            # went back to custom with another address.
            notices = [
                n for n in normalize_migration_notices(core_cfg['apiProtocolMigrationNotices'])
                if str(core_cfg.get(f"{n['slot']}ModelProvider") or '').strip() == 'custom'
            ]
            if notices:
                core_cfg['apiProtocolMigrationNotices'] = notices
            else:
                core_cfg.pop('apiProtocolMigrationNotices', None)
        # ChatGPT (subscription) signs in with OAuth and has an account-specific model
        # catalog: only the slots it declares, an explicit model, its fixed endpoint, no key.
        from utils.api_config_loader import get_config as _get_api_config
        chatgpt_slots = set(
            _get_api_config().get('assist_api_providers', {}).get('chatgpt', {}).get('supported_model_types', [])
        )
        for mt in CORE_CONFIG_MODEL_TYPES:
            if core_cfg.get(f'{mt}ModelProvider') == 'chatgpt':
                if mt not in chatgpt_slots:
                    return {"success": False, "error": "ChatGPT plan usage supports text slots only"}
                model_id = core_cfg.get(f'{mt}ModelId')
                if not isinstance(model_id, str) or not model_id.strip():
                    return {"success": False, "error": "Select an available ChatGPT model before saving"}
                core_cfg[f'{mt}ModelUrl'] = 'https://api.openai.com/v1'
                core_cfg[f'{mt}ModelApiKey'] = ''
        _drop_retired_model_fields(core_cfg)
        # Lazy migration after retiring gptsovitsEnabled, at the save boundary, symmetric with #1842 voice_id:
        # ttsModelProvider=='gptsovits' is the sole GSV-enabled truth; old gptsovitsEnabled remains only
        # pre-#1830 compatibility fallback. Frontend loading pins enabled GSV dropdowns to 'gptsovits', so any submitted
        # other ttsModelProvider means an explicit user switch; set the leftover old flag False,
        # or get_core_config's follow_* fallback resurrects old true and even follow_assist cannot
        # disable GSV. Partial updates omitting ttsModelProvider retain the flag for legacy users who never resave.
        if _incoming_tts_provider and _incoming_tts_provider != 'gptsovits':
            core_cfg['gptsovitsEnabled'] = False
        preserved_legacy_intl_endpoint = False
        if (
            stored_tts_model_provider in TTS_KEY_BOOK_FIELDS
            and _effective_tts_provider != stored_tts_model_provider
        ):
            # Leaving a Key Book-backed provider: older configs kept its only key in
            # the shared slot. Move it to that provider's own Key Book field before
            # the slot is cleared or replaced, so switching back still works.
            previous_book_field = TTS_KEY_BOOK_FIELDS[stored_tts_model_provider]
            usable_slot_key = normalize_usable_tts_api_key(stored_tts_slot_key)
            previous_book_explicitly_updated = (
                previous_book_field in data
                and not is_core_config_secret_placeholder(data[previous_book_field])
            )
            if (
                usable_slot_key
                and not normalize_usable_tts_api_key(core_cfg.get(previous_book_field))
                and not previous_book_explicitly_updated
            ):
                core_cfg[previous_book_field] = usable_slot_key
        elif stored_tts_model_provider == 'cosyvoice' and _effective_tts_provider != 'cosyvoice':
            # Leaving an active legacy DashScope CosyVoice slot (domestic or international):
            # older configs could keep the only Alibaba key in ttsModelApiKey while
            # assistApiKeyQwen[_Intl] was empty. Preserve that verified DashScope key in
            # the matching Key Book field before the shared slot is cleared or replaced,
            # unless the same-provider Qwen/Qwen-Intl coreApiKey is active, its Key Book
            # field already has a usable key (including a backfilled old Qwen coreApiKey),
            # or it was explicitly edited/cleared here. A cross-provider assist fallback
            # (e.g. coreApi='grok', assistApi='qwen') is not a DashScope clone credential
            # and must never block preserving the verified DashScope slot key.
            for legacy_region, provider_key, book_field in _LEGACY_COSYVOICE_QWEN_SPEC:
                migrated_key = _legacy_cosyvoice_dashscope_key(
                    existing_core_cfg, region=legacy_region,
                )
                if not migrated_key:
                    continue
                book_explicitly_updated = (
                    book_field in data
                    and not is_core_config_secret_placeholder(data[book_field])
                )
                post_save_core_api = str(core_cfg.get('coreApi') or 'qwen').strip().lower()
                now_core_with_key = (
                    post_save_core_api == provider_key
                    and bool(_usable_provider_api_key(core_cfg.get('coreApiKey', '')))
                )
                if (
                    not normalize_usable_tts_api_key(core_cfg.get(book_field))
                    and not book_explicitly_updated
                    and not now_core_with_key
                ):
                    core_cfg[book_field] = migrated_key
                    if legacy_region == 'intl':
                        preserved_legacy_intl_endpoint = _preserve_legacy_intl_cosyvoice_endpoint(
                            core_cfg, existing_core_cfg,
                        )
                elif (
                    not book_explicitly_updated
                    and core_cfg.get(book_field)
                    and not normalize_usable_tts_api_key(core_cfg.get(book_field))
                ):
                    # Clear stale masked placeholders left in the Key Book field
                    # (e.g. when now_core_with_key skipped migration) so invalid masks
                    # are not kept on disk.
                    core_cfg[book_field] = ''
                break
        if promoted_legacy_cosyvoice_region == 'intl':
            preserved_legacy_intl_endpoint = (
                _preserve_legacy_intl_cosyvoice_endpoint(core_cfg, existing_core_cfg)
                or preserved_legacy_intl_endpoint
            )
        if not preserved_legacy_intl_endpoint and 'cosyvoiceIntlBaseUrl' in core_cfg:
            # Keep the pinned intl clone endpoint if and only if the actual
            # effective international CosyVoice key is unchanged (preserving it
            # when the same key moves between coreApiKey and assistApiKeyQwenIntl
            # or when a redundant duplicate is cleared); drop it whenever the
            # effective clone key changes or disappears.
            prev_intl_key = _effective_intl_cosyvoice_key(existing_core_cfg)
            next_intl_key = _effective_intl_cosyvoice_key(core_cfg)
            if not next_intl_key or next_intl_key != prev_intl_key:
                core_cfg.pop('cosyvoiceIntlBaseUrl', None)
        if _tts_book_field:
            book_key = str(core_cfg.get(_tts_book_field) or '').strip()
            if tts_book_key_was_explicitly_updated:
                # The dedicated Key Book field is authoritative when the user
                # explicitly edits it, including an explicit empty-string clear.
                core_cfg['ttsModelApiKey'] = book_key
            elif not tts_model_key_was_explicitly_updated:
                if book_key and not is_core_config_secret_placeholder(book_key):
                    core_cfg['ttsModelApiKey'] = book_key
                elif stored_tts_model_provider != _effective_tts_provider:
                    # Switching from another provider must not reuse its shared
                    # model key as this provider's credential. When already on
                    # it, however, masked/no-op saves preserve the legacy key
                    # stored only in ttsModelApiKey.
                    core_cfg['ttsModelApiKey'] = ''
        elif (
            stored_tts_model_provider in TTS_KEY_BOOK_FIELDS
            and _effective_tts_provider != stored_tts_model_provider
            # Still the stored value: omitted, masked, or ignored by the new provider
            # (DeepSeek drops submitted slot fields). A new key the user typed stays.
            and str(core_cfg.get('ttsModelApiKey') or '').strip() == stored_tts_slot_key
        ):
            # The slot holds the previous provider's mirrored Key Book key (already
            # moved to its Key Book above when it was the only copy). Leaving for
            # another provider (e.g. custom with its own URL) without a new key must
            # not carry that credential to the new endpoint.
            core_cfg['ttsModelApiKey'] = ''
        if 'ttsVoiceId' in data:
            core_cfg['ttsVoiceId'] = data['ttsVoiceId']

        preview_voice_changes = data.get('previewVoiceChanges') is True
        try:
            lost_voices = await asyncio.to_thread(
                _characters_losing_voice, config_manager, existing_core_cfg, core_cfg
            )
        except Exception as exc:
            # Never a reason to refuse the save. This step then clears nothing; the regular
            # cleanup, which runs with the reload below and at every session start anyway,
            # still drops the voices the new settings cannot resolve.
            # Only the type is logged: a resolver error may quote an address or a key.
            logger.warning("判断本次保存影响哪些角色音色失败，只按常规清理处理: %s", type(exc).__name__)
            if preview_voice_changes:
                return {"success": False, "error": "voice_preview_failed"}
            lost_voices = {}
        if preview_voice_changes:
            return {"success": True, "voices_affected": list(lost_voices)}

        checked_resolved_urls = data.get('connectivityCheckedProviderUrls')
        if not isinstance(checked_resolved_urls, dict):
            checked_resolved_urls = {}
        save_connectivity = await _auto_resolve_provider_urls_for_save(core_cfg, checked_resolved_urls)

        # All earlier decisions, including potentially networked URL resolution, use the initial snapshot and may take time;
        # other writers such as memory switches may persist meanwhile. Do not write back the whole snapshot;
        # apply only top-level changes/deletions relative to that snapshot to a freshly read file under lock,
        # retaining latest disk values for untouched fields.
        changed_fields = {
            key: value for key, value in core_cfg.items()
            if key not in existing_core_cfg
            or not json_values_equal(existing_core_cfg[key], value)
        }
        removed_fields = [key for key in existing_core_cfg if key not in core_cfg]

        def _apply_core_config_changes(fresh_cfg):
            # Even without changed fields, update_json_config checks the write fence and rejects maintenance-mode writes.
            # Drop the old tier field names, whatever is saved under the new ones below.
            migrate_renamed_tier_fields(fresh_cfg)
            migrate_custom_slot_protocols(fresh_cfg)
            migrate_legacy_gptsovits_provider(fresh_cfg)
            identity_fields = ('conversationModelProvider', 'conversationModelId', 'conversationModelUrl')
            old_identity = tuple(str(fresh_cfg.get(key) or '').strip() for key in identity_fields)
            for key in removed_fields:
                fresh_cfg.pop(key, None)
            fresh_cfg.update(deepcopy(changed_fields))
            if old_identity != tuple(str(fresh_cfg.get(key) or '').strip() for key in identity_fields):
                # Whitespace-only edits keep the same model/endpoint identity.
                # This file-only window belongs to the old model/endpoint. Compare
                # inside the write lock so concurrent window updates cannot leak
                # into a newly selected model; unrelated saves retain fresh values.
                fresh_cfg.pop('conversationModelContextWindow', None)
            return deepcopy(fresh_cfg)

        async def _persist():
            saved_cfg = await config_manager.aupdate_json_config(
                'core_config.json', _apply_core_config_changes
            )
            if lost_voices:
                try:
                    await _clear_lost_voices(config_manager, lost_voices)
                except Exception as exc:
                    # The settings are already on disk: the sessions below must still restart on them.
                    logger.warning("配置已保存，但清空失效音色失败: %s", type(exc).__name__)
            return saved_cfg

        # One step, finished even if the request is cancelled meanwhile: a retry would compare
        # the new settings with themselves and never clear what this save took the speaker from.
        # Inside the save lock, so a later save cannot bring an account back and then have its
        # voices cleared by what this one decided; and before any session restarts and the
        # default YUI voice is bound below.
        core_cfg = await await_retirement(_persist())
        _core_api_save_lock.release()
        save_lock_held = False

        # A newly picked Claude/Gemini model needs an SDK startup warmup skipped. Start
        # importing it now, in the background, while the page reloads and sessions restart,
        # so the first call does not import it on the event loop.
        from utils.module_warmup import request_config_rewarm
        request_config_rewarm("core_api")

        await ensure_default_yui_voice_for_free_api(config_manager, core_cfg)

        # Reconcile memory_server summary alerts & reset stale dead-letter backoff BEFORE
        # instructing pages to reload, so saved fixes withdraw queued failure notices first.
        await _notify_memory_server_config_changed()

        # After API updates, notify every client first, then close sessions, then reload configuration
        logger.info("API配置已更新，准备通知客户端并重置所有session...")
        
        # 1. Notify connected clients of upcoming refresh concurrently while WebSockets remain connected
        # Capture (name, mgr, session) triples so notification and end_session operate on the same managers
        # **and** the same sessions:
        # - Manager identity prevents killing new managers introduced before phase two
        # - Session identity prevents killing newly rotated sessions on existing managers between phases
        #   (frontend reload reconnects immediately and starts a new session that phase two must preserve)
        # end_session already has expected_session stale guards (core.py:3013/3026);
        # pass the captured session to activate them.
        session_manager = get_session_manager()
        mgr_snapshot = [
            (name, mgr, getattr(mgr, "session", None))
            for name, mgr in session_manager.items()
        ]
        reload_payload = json.dumps(WsEventType.RELOAD_PAGE.frame(
            message="API配置已更新，页面即将刷新",
        ))

        async def _notify(character_name, mgr):
            if not (mgr.is_active and mgr.websocket):
                return False
            try:
                await mgr.websocket.send_text(reload_payload)
                logger.info(f"已通知 {character_name} 的前端刷新页面")
                return True
            except Exception as e:
                logger.warning(f"通知 {character_name} 的WebSocket失败: {e}")
                return False

        _notify_results = await asyncio.gather(
            *(_notify(n, m) for n, m, _session in mgr_snapshot),
            return_exceptions=True,
        )
        notification_count = sum(1 for r in _notify_results if r is True)
        logger.info(f"已通知 {notification_count} 个客户端")

        # 2. Close all active sessions concurrently: end_session takes ~1s each, N seconds serially versus ~1s with gather
        # Reuse the preceding (mgr, session) snapshot, preserving newly reconnected managers
        # and new sessions rotated on existing managers meanwhile.
        async def _end(character_name, mgr, expected_session):
            if not mgr.is_active or expected_session is None:
                return None
            try:
                await mgr.end_session(by_server=True, expected_session=expected_session)
                logger.info(f"{character_name} 的session已结束")
                return character_name
            except Exception as e:
                logger.error(f"结束 {character_name} 的session时出错: {e}")
                return None

        _end_results = await asyncio.gather(
            *(_end(n, m, s) for n, m, s in mgr_snapshot),
            return_exceptions=True,
        )
        sessions_ended = [r for r in _end_results if isinstance(r, str)]
        
        # 3. Reload configuration and rebuild session managers
        logger.info("正在重新加载配置...")
        try:
            initialize_character_data = get_initialize_character_data()
            await initialize_character_data()
            logger.info("配置重新加载完成，新的API配置已生效")
        except Exception as reload_error:
            logger.error(f"重新加载配置失败: {reload_error}")
            return {"success": False, "error": f"配置已保存但重新加载失败: {str(reload_error)}"}
        
        # 4. Notify agent_server to rebuild CUA adapter with fresh config
        # per-call AsyncClient: cold path triggered only when users save API keys
        try:
            import httpx2 as httpx
            from config import TOOL_SERVER_PORT
            from utils.internal_http_client import internal_service_event_hooks, internal_service_transport

            async with httpx.AsyncClient(
                timeout=5,
                proxy=None,
                trust_env=False,
                transport=internal_service_transport(trust_env=False),
                event_hooks=internal_service_event_hooks(),
            ) as client:
                notify_resp = await client.post(f"http://127.0.0.1:{TOOL_SERVER_PORT}/notify_config_changed")
                if notify_resp is not None and not notify_resp.is_success:
                    raise RuntimeError(f"HTTP {notify_resp.status_code}")
            logger.info("已通知 agent_server 刷新 CUA 适配器")
        except Exception as notify_err:
            logger.warning(f"通知 agent_server 刷新 CUA 失败 (非致命): {notify_err}")

        logger.info(f"已通知 {notification_count} 个连接的客户端API配置已更新")
        return {
            "success": True,
            "message": "API Key已保存并重新加载配置",
            "sessions_ended": len(sessions_ended),
            "connectivity": save_connectivity,
            "resolvedProviderUrls": core_cfg.get('resolvedProviderUrls', {}),
        }
    except MaintenanceModeError:
        raise
    except Exception as e:
        return {"success": False, "error": str(e)}
    finally:
        if save_lock_held:
            _core_api_save_lock.release()


async def _notify_memory_server_config_changed() -> bool:
    """Reconcile memory_server summary alerts and backup backoff after config saves.

    In merged single-process mode, memory_server's reconciliation synchronously invokes
    the registered clear callback to withdraw stale recoverable prominent notices.
    In split-process mode, reconciles local recoverable prominent notices against the
    returned ``(instance_id, clear_epoch)`` before triggering client page reloads, so
    stale notices are withdrawn even if a concurrent health/settlement call reconciled
    first, while newer same-epoch failures remain protected.
    """
    from config import MEMORY_SERVER_PORT
    from utils.internal_http_client import get_internal_http_client
    from utils.memory_summary_alerts import get_instance_id, has_notice_sink

    changed = False
    resp_ok = False
    resp_inst = ""
    resp_epoch: int | None = None
    try:
        client = get_internal_http_client()
        notify_resp = await client.post(
            f"http://127.0.0.1:{MEMORY_SERVER_PORT}/internal/memory/notify_config_changed",
            timeout=2.0,
        )
        if notify_resp is not None:
            if not notify_resp.is_success:
                raise RuntimeError(f"HTTP {notify_resp.status_code}")
            resp_ok = True
            try:
                payload = notify_resp.json()
                if isinstance(payload, dict):
                    changed = bool(payload.get("changed"))
                    raw_inst = payload.get("instance_id")
                    resp_inst = str(raw_inst).strip() if isinstance(raw_inst, str) else ""
                    raw_epoch = payload.get("clear_epoch")
                    if isinstance(raw_epoch, int) and not isinstance(raw_epoch, bool) and raw_epoch >= 0:
                        resp_epoch = raw_epoch
            except Exception:
                changed = False
    except Exception as notify_err:
        logger.warning(f"通知 memory_server 对账记忆模型配置失败 (非致命): {notify_err}")

    is_in_process_memory = bool(
        has_notice_sink() and resp_inst and resp_inst == get_instance_id()
    )
    if resp_ok and not is_in_process_memory:
        try:
            from main_logic.cross_server import reconcile_split_process_recoverable_notices

            reconcile_split_process_recoverable_notices(
                resp_inst,
                resp_epoch,
                force_if_untracked=changed,
            )
        except Exception as clear_err:
            logger.debug("split-process summary notice cleanup skipped: %s", clear_err)

    return changed


def _tts_mute_failure(error_code: str, error: str, status_code: int = 200) -> JSONResponse:
    """A failure of ``/tts_mute``: a stable ``error_code`` for the page, ``error`` in English."""
    return JSONResponse(
        {"success": False, "error": error, "error_code": error_code},
        status_code=status_code,
    )


@router.get("/tts_mute")
async def get_tts_mute():
    """Whether her voice is muted: the saved "disable TTS" switch (``disableTts``)."""
    try:
        from utils.config_manager import get_config_manager
        # Strict: a file that cannot be read is a failure here, not "not muted".
        core_config = await asyncio.to_thread(get_config_manager().get_core_config, strict=True)
        return {"success": True, "muted": bool(core_config.get('DISABLE_TTS', False))}
    except Exception as e:
        return _tts_mute_failure("read_failed", str(e))


@router.post("/tts_mute")
async def update_tts_mute(request: Request):
    """Save whether her voice is muted, without the reset of ``/core_api``.

    Body ``{"muted": bool}``, saved as ``disableTts``: the "disable TTS"
    switch of the API settings page and the desktop shell. Unlike a save
    through ``/core_api`` no page is told to reload, no session is ended and
    nothing is reloaded: each live session follows the switch by itself
    once it has stayed put for a cooldown, at a turn boundary
    (``schedule_tts_switch_follow``). Saving the value already saved starts
    nothing, so it does not put off a change still in its cooldown. Answers
    with the saved value.
    """
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        return _tts_mute_failure(
            "unsupported_content_type", "Content-Type must be application/json", 415
        )
    try:
        data = await request.json()
    except (ValueError, UnicodeDecodeError, RecursionError):
        return _tts_mute_failure("invalid_json", "invalid JSON", 400)
    if not isinstance(data, dict):
        return _tts_mute_failure("invalid_body", 'body must be {"muted": true|false}', 400)
    validation_error = _validate_local_mutation_request(
        request,
        payload=data,
        error_defaults={"success": False},
    )
    if validation_error is not None:
        return validation_error
    fields = {key: value for key, value in data.items() if key != "_csrf_token"}
    if set(fields) != {"muted"} or not isinstance(fields["muted"], bool):
        return _tts_mute_failure("invalid_body", 'body must be {"muted": true|false}', 400)
    muted = fields["muted"]

    def _save_muted(fresh_cfg):
        # The value before, read as get_core_config reads it into DISABLE_TTS.
        previous = fresh_cfg.get('disableTts', False)
        was_muted = previous if isinstance(previous, bool) else (
            isinstance(previous, str) and previous.lower() in ('true', '1', 'yes', 'on')
        )
        fresh_cfg['disableTts'] = muted
        return was_muted, fresh_cfg['disableTts']

    try:
        from utils.config_manager import get_config_manager
        config_manager = get_config_manager()
        # disableTts is one of the fields a /core_api save diffs against its snapshot.
        async with _core_api_save_lock:
            was_muted, saved = await config_manager.aupdate_json_config('core_config.json', _save_muted)
    except MaintenanceModeError:
        raise
    except Exception as e:
        logger.warning("Saving the TTS mute switch failed: %s", e)
        return _tts_mute_failure("save_failed", str(e))

    if was_muted == saved:
        # Saved again as it was: the cooldown of the last change is not started over.
        return {"success": True, "muted": saved}
    following = 0
    for character_name, mgr in get_session_manager().items():
        follow = getattr(mgr, "schedule_tts_switch_follow", None)
        if follow is None:
            continue
        try:
            follow()
            following += 1
        except Exception as e:
            logger.warning("Session of %s will not follow the TTS mute switch: %s", character_name, e)
    logger.info("TTS mute switch saved: muted=%s; %d session manager(s) follow it", saved, following)
    return {"success": True, "muted": saved}


@router.get("/api_providers")
async def get_api_providers_config():
    """Get the API provider config (for frontend use)."""
    try:
        from utils.api_config_loader import (
            get_config,
            get_core_api_providers_for_frontend,
            get_assist_api_providers_for_frontend,
            get_assist_api_profiles,
        )

        full_config = get_config(force_reload=True)
        # API settings is an admin/config surface; prefer current provider metadata
        # over stale in-process cache so label/keybook changes show up immediately.
        core_providers = get_core_api_providers_for_frontend(force_reload=True)
        assist_providers = get_assist_api_providers_for_frontend(force_reload=True)

        # TTS-provider frontend metadata has one source in utils.tts.provider_registry,
        # avoiding frontend re-hardcoding of TTS-only dropdown providers, editable endpoints, supported voice sources,
        # and connectivity-probe types (see api_key_settings.js).
        try:
            from utils.tts import provider_registry
            # Trigger worker-side registration effects; tts_client registers adapters after defining workers
            import main_logic.tts_client  # noqa: F401
            tts_providers = provider_registry.ui_metadata()
        except Exception as e:
            logger.warning(f"加载 TTS provider 元数据失败: {e}")
            tts_providers = []

        from utils.image_generation.config import PROVIDERS as image_providers
        from main_logic.asr_client.slot import asr_slot_ui_metadata

        return {
            "image_providers": image_providers,
            # Speech-recognition slot vendors; the dropdown is built from these.
            "asr_slot_vendors": asr_slot_ui_metadata(),
            "success": True,
            "core_api_providers": core_providers,
            "assist_api_providers": assist_providers,
            "api_key_registry": full_config.get("api_key_registry", {}),
            "assist_api_providers_full": full_config.get("assist_api_providers", {}),
            "assist_model_defaults": {
                key: {field: profile.get(field, '') for field in (
                    'CONVERSATION_MODEL', 'VISION_MODEL', 'MEMORY_MODEL',
                    'RECOGNITION_MODEL', 'AGENT_MODEL',
                )}
                for key, profile in get_assist_api_profiles().items()
            },
            "core_api_providers_full": full_config.get("core_api_providers", {}),
            "keybook_api_providers_full": full_config.get("keybook_api_providers", {}),
            "tts_providers": tts_providers,
        }
    except Exception as e:
        logger.error(f"获取API服务商配置失败: {e}")
        return {
            "success": False,
            "error": str(e),
            "core_api_providers": [],
            "assist_api_providers": [],
        }
