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
"""Resolve a single model tier from an already assembled configuration.

Snapshot construction and runtime resolution use the same slot descriptors.
The resolver owns no process state. A following tier delegates through the
manager with the original snapshot, so an already-read config is never
silently refreshed halfway through a request.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlparse

from ._shared import _as_bool


@dataclass(frozen=True, slots=True)
class _Tier:
    """Map a frontend prefix to the snapshot fields that travel together."""

    prefix: str
    custom_model: str
    fallback_type: str = 'assist'
    follows: tuple[str, ...] = ()

    @property
    def custom_url(self) -> str:
        return f'{self.custom_model}_URL'

    @property
    def custom_key(self) -> str:
        return f'{self.custom_model}_API_KEY'

    @property
    def default_model(self) -> str:
        # Both TTS routes share a saved slot. Its default model comes from
        # Core even when the custom-voice credentials fall back to Assist.
        return 'CORE_MODEL' if self.prefix in ('omni', 'tts') else self.custom_model


_TIERS = {
    'conversation': _Tier('conversation', 'CONVERSATION_MODEL'),
    'memory': _Tier('memory', 'MEMORY_MODEL'),
    'game_main': _Tier('gameMain', 'GAME_MAIN_MODEL', 'conversation'),
    'game_summary': _Tier('gameSummary', 'GAME_SUMMARY_MODEL', 'memory'),
    'recognition': _Tier('recognition', 'RECOGNITION_MODEL'),
    'decision': _Tier('decision', 'DECISION_MODEL'),
    'vision': _Tier('vision', 'VISION_MODEL'),
    'agent': _Tier('agent', 'AGENT_MODEL'),
    'agent_small': _Tier('agentSmall', 'AGENT_SMALL_MODEL', 'recognition', ('recognition', 'agent')),
    'agent_advanced': _Tier('agentAdvanced', 'AGENT_ADVANCED_MODEL', 'agent', ('agent',)),
    'game_recognition': _Tier('gameRecognition', 'GAME_RECOGNITION_MODEL', 'recognition', ('recognition',)),
    'realtime': _Tier('omni', 'REALTIME_MODEL', 'core'),
    'tts_default': _Tier('tts', 'TTS_MODEL', 'core'),
    'tts_custom': _Tier('tts', 'TTS_MODEL'),
}

# Snapshot resolution is ordered. Read the shared TTS slot only once.
SNAPSHOT_SLOT_FIELDS = tuple(
    (slot.prefix, slot.custom_model, slot.custom_url, slot.custom_key)
    for slot in (
        _TIERS[name]
        for name in (
            'conversation',
            'memory',
            'game_main',
            'game_summary',
            'recognition',
            'game_recognition',
            'decision',
            'vision',
            'agent',
            'agent_small',
            'agent_advanced',
            'realtime',
            'tts_default',
        )
    )
)

# An incomplete whole-follow slot inherits every field from the followed tier.
# This shape is shared with get_core_config, which also clears stale URLs
# before deciding whether the free-route region probe should run.
WHOLE_FOLLOW_SLOTS = {
    slot.prefix: (
        name,
        slot.fallback_type,
        {f'follow_{target}': target for target in slot.follows},
        slot.custom_model,
    )
    for name, slot in _TIERS.items()
    if slot.follows
}

_TEXT_DIALECT_MODEL_TYPES = frozenset(
    name for name, slot in _TIERS.items() if slot.prefix not in ('omni', 'tts')
)


class _TierHost(Protocol):
    """The existing manager owns URL policy and any overridden tier lookups."""

    _REGION_HOSTS_RAW: tuple[str, ...]

    def get_model_api_config(self, model_type: str, *, _core_config: dict | None = None) -> dict: ...

    def _provider_url_candidates(self, profile: dict, url_key: str, list_key: str) -> list[str]: ...

    def _get_saved_provider_url(
        self,
        core_cfg: dict,
        scope: str,
        provider_key: str,
        profile: dict,
        url_key: str,
        list_key: str,
    ) -> str: ...

    def _adjust_free_api_url(self, url: str, is_free: bool, non_mainland: bool | None = None) -> str: ...


def _api_protocol_field(dialect: str) -> dict:
    # The request dialect (config.providers.normalize_api_dialect): the
    # chosen provider key for built-in slots, the stored protocol for
    # custom ones. Present only when known, so an unknown one resolves
    # to the dict it resolved to before.
    from config.providers import normalize_api_dialect

    dialect = normalize_api_dialect(dialect)
    return {'api_protocol': dialect} if dialect else {}


def _normalize_provider_type_value(value: object) -> str:
    provider_type = str(value or 'openai_compatible').strip().lower()
    if provider_type not in ('openai_compatible', 'anthropic', 'websocket', 'chatgpt'):
        return 'openai_compatible'
    return provider_type


@dataclass(slots=True, frozen=True, repr=False)
class TierResolver:
    """A request-local resolver. Its representation must never expose the snapshot."""

    manager: _TierHost
    snapshot: dict
    assist_profiles: Callable[[], dict]
    core_profiles: Callable[[], dict]
    same_endpoint: Callable[[str, str], bool]

    def resolve(self, model_type: str) -> dict:
        """Apply precedence in order, preserving the selected endpoint's dialect."""
        core_config = self.snapshot
        enable_custom_api = _as_bool(core_config.get('ENABLE_CUSTOM_API', False))
        if model_type == 'image':
            from utils.image_generation.config import resolve_image_config

            image = resolve_image_config(
                core_config.get('IMAGE_GENERATION_CONFIG', {}),
                enabled=enable_custom_api,
            )
            if image is None:
                return {'enabled': False}
            return {
                'enabled': True,
                'provider': image.provider,
                'protocol': image.protocol,
                'base_url': image.base_url,
                'model': image.model,
                'api_key': image.api_key,
                'is_custom': True,
            }

        # The GPT-SoVITS switch enables custom voices independently of the
        # per-feature toggle. No other tier receives this exception.
        gsv_enabled_for_tts = model_type == 'tts_custom' and core_config.get('GPTSOVITS_ENABLED', False)
        treat_as_custom = enable_custom_api or gsv_enabled_for_tts
        if model_type not in _TIERS:
            raise ValueError(f'Unknown model_type: {model_type}. Valid types: {list(_TIERS)}')
        slot = _TIERS[model_type]
        plan = self._subscription(model_type, treat_as_custom)
        if plan is not None:
            return plan

        followed = self._follow(model_type, slot, treat_as_custom)
        if followed is not None:
            return followed

        # The agent always uses its own URL, but is_custom still tracks the
        # user setting. Its free endpoint is pinned by the snapshot builder.
        if treat_as_custom or model_type == 'agent':
            custom = self._custom(model_type, slot, treat_as_custom, gsv_enabled_for_tts)
            if custom is not None:
                return self._finalize(model_type, custom, treat_as_custom)

        if model_type == 'tts_custom':
            voice = self._qwen_voice(slot)
            if voice is not None:
                return voice

        fallback = self._fallback(model_type, slot)
        return self._finalize(model_type, fallback, treat_as_custom)

    def _subscription(self, model_type: str, treat_as_custom: bool) -> dict | None:
        # Subscriptions & plans. Precedence: the tier's own per-feature setting when
        # set up in full, then a subscription that takes the tier, then everything
        # below (follow options, general providers). Followers reach the followed
        # tier's subscription through the delegations below, which resolve that tier
        # the same way.
        subscription = (self.snapshot.get('SUBSCRIPTION_OVERLAY') or {}).get(model_type)
        if subscription:
            from utils.subscriptions.overlay import tier_setting_in_effect

            if not tier_setting_in_effect(model_type, self.snapshot, treat_as_custom):
                return {
                    'model': subscription['model'],
                    'api_key': subscription['api_key'],
                    'base_url': subscription['base_url'],
                    'is_custom': True,
                    'provider_type': subscription['provider_type'],
                    'api_type': None,
                    'subscription': subscription['subscription'],
                    # Request dialect: the plan's own key (config.providers tables).
                    **_api_protocol_field(str(subscription['subscription'] or '')),
                }
        return None

    def _delegate(self, target: str) -> dict:
        """Inherit another slot without its conversation-only context window."""
        resolved = self.manager.get_model_api_config(target, _core_config=self.snapshot)
        if 'context_window' in resolved:
            return {key: value for key, value in resolved.items() if key != 'context_window'}
        return resolved

    def _follow(self, model_type: str, slot: _Tier, treat_as_custom: bool) -> dict | None:
        if model_type in ('game_main', 'game_summary'):
            # Game slots follow their default tier as a whole. When explicitly
            # following the other tier, a subscription takes precedence over
            # the field-by-field values already assembled in the snapshot.
            default = slot.fallback_type
            provider = str(self.snapshot.get(f'{slot.prefix}ModelProvider') or f'follow_{default}').strip()
            if not treat_as_custom or provider == f'follow_{default}':
                return self._delegate(default)
            other = 'memory' if default == 'conversation' else 'conversation'
            if provider == f'follow_{other}':
                followed = self._delegate(other)
                if followed.get('subscription'):
                    return followed
        elif slot.follows:
            # Whole-follow slots delegate rather than mixing one tier's
            # endpoint with another tier's model, key or protocol.
            provider = str(self.snapshot.get(f'{slot.prefix}ModelProvider') or '').strip()
            _, default_tier, follows, model_key = WHOLE_FOLLOW_SLOTS[slot.prefix]
            target = follows.get(provider) if treat_as_custom else None
            if not treat_as_custom or not provider:
                target = default_tier
            elif target is None and not (
                str(self.snapshot.get(model_key) or '').strip()
                and str(self.snapshot.get(slot.custom_url) or '').strip()
            ):
                target = default_tier
            if target:
                return self._delegate(target)
        return None

    def _custom(
        self,
        model_type: str,
        slot: _Tier,
        treat_as_custom: bool,
        gsv_enabled_for_tts: bool,
    ) -> dict | None:
        custom_model = self.snapshot.get(slot.custom_model, '')
        custom_url = self.snapshot.get(slot.custom_url, '')
        custom_key = self.snapshot.get(slot.custom_key, '')

        # In GSV mode, voice_id identifies the voice with no model concept, so URL alone counts as configured;
        # do not broaden all tts_custom cases, preserving cosyvoice users' existing fallthrough.
        is_gsv_url = gsv_enabled_for_tts and custom_url.startswith(('http://', 'https://'))

        # Use complete custom configuration when available.
        if (custom_model and custom_url) or is_gsv_url:
            resolved_api_key = custom_key
            # With only GSV enabled and TTS_MODEL_API_KEY empty, the CosyVoice clone path still reuses
            # tts_custom (register_voice -> get_tts_api_key('cosyvoice')
            # -> api_key here). Returning an empty key makes CosyVoice report
            # TTS_AUDIO_API_KEY_MISSING; ASSIST_API_KEY_QWEN fallback preserves the CosyVoice cloning
            # capability users had before enabling GSV.
            if is_gsv_url and not resolved_api_key and model_type == 'tts_custom':
                resolved_api_key = (self.snapshot.get('ASSIST_API_KEY_QWEN') or '').strip()
            return {
                'model': custom_model,
                'api_key': resolved_api_key,
                'base_url': custom_url,
                'is_custom': treat_as_custom,
                # Slot dropdown values represent protocol only while their custom configuration actually applies.
                # Agent alone bypasses treat_as_custom to enter this branch directly
                # (`if treat_as_custom or model_type == 'agent'` above).
                # Disabling custom API falls URL/key back to assist; protocol must follow,
                # or leftover claude/kimi_code selections create assist URL + Anthropic protocol.
                # GSV keeps treat_as_custom true (= enable_custom_api or gsv_enabled),
                # so remains unaffected.
                'provider_type': (
                    self._resolved_provider_type_for_model(model_type, effective_url=custom_url)
                    if treat_as_custom
                    else _normalize_provider_type_value(self.snapshot.get('PROVIDER_TYPE'))
                ),
                # Realtime api_type must identify the WebSocket provider's dialect.
                # Only hand-entered endpoints are local. All named choices
                # follow the single audio provider selected by Core.
                'api_type': (self._resolved_realtime_api_type() if model_type == 'realtime' else None),
                # Request dialect: the stored protocol of a custom slot, the
                # chosen provider's key otherwise (text slots only). The agent
                # slot reaches this branch without custom API on the assist
                # provider's agent URL.
                **_api_protocol_field(
                    ''
                    if model_type not in _TEXT_DIALECT_MODEL_TYPES
                    else self._resolved_api_dialect_for_model(model_type, custom_url)
                    if treat_as_custom
                    else self._on_assist_endpoint(custom_url)
                ),
            }
        return None

    def _qwen_voice(self, slot: _Tier) -> dict | None:
        """Prefer the current Qwen region for a custom voice, then try the other one."""
        active_assist = str(self.snapshot.get('assistApi') or '').strip()
        candidates = ('qwen_intl', 'qwen') if active_assist == 'qwen_intl' else ('qwen', 'qwen_intl')
        for qwen_provider in candidates:
            key_field = 'ASSIST_API_KEY_QWEN_INTL' if qwen_provider == 'qwen_intl' else 'ASSIST_API_KEY_QWEN'
            qwen_api_key = (self.snapshot.get(key_field) or '').strip()
            if not qwen_api_key:
                continue
            if qwen_provider == active_assist:
                base_url = self.snapshot.get('OPENROUTER_URL', '')
            else:
                qwen_profile = self.assist_profiles().get(qwen_provider, {})
                resolved_urls = self.snapshot.get('RESOLVED_PROVIDER_URLS')
                resolved_core_cfg = {
                    'resolvedProviderUrls': resolved_urls if isinstance(resolved_urls, dict) else {},
                }
                base_url = self.manager._get_saved_provider_url(
                    resolved_core_cfg,
                    'assist',
                    qwen_provider,
                    qwen_profile,
                    'OPENROUTER_URL',
                    'OPENROUTER_URLS',
                ) or qwen_profile.get('OPENROUTER_URL', self.snapshot.get('OPENROUTER_URL', ''))
            return {
                'model': self.snapshot.get(
                    slot.default_model, ''
                ),  # Placeholder; downstream replaces it with the actual model.
                'api_key': qwen_api_key,
                'base_url': base_url,
                'is_custom': False,
                'provider_type': self._provider_type_from_assist_key(qwen_provider),
            }
        return None

    def _fallback(self, model_type: str, slot: _Tier) -> dict:
        # A disabled custom slot must use its fallback provider's protocol,
        # even if the saved selection would normally speak another dialect.
        if slot.fallback_type == 'core':
            # Fall back to core API configuration.
            return {
                'model': self.snapshot.get(slot.default_model, ''),
                'api_key': self.snapshot.get('CORE_API_KEY', ''),
                'base_url': self.snapshot.get('CORE_URL', ''),
                'is_custom': False,
                'provider_type': self._provider_type_from_core_key(self.snapshot.get('CORE_API_TYPE', '')),
                # Realtime models falling back to core use configured CORE_API_TYPE.
                'api_type': self.snapshot.get('CORE_API_TYPE', '') if model_type == 'realtime' else None,
            }
        elif slot.fallback_type in ('conversation', 'memory'):
            return self._delegate(slot.fallback_type)
        else:
            return {
                'model': self.snapshot.get(slot.default_model, ''),
                'api_key': self.snapshot.get('OPENROUTER_API_KEY', ''),
                'base_url': self.snapshot.get('OPENROUTER_URL', ''),
                'is_custom': False,
                'provider_type': _normalize_provider_type_value(self.snapshot.get('PROVIDER_TYPE')),
                **_api_protocol_field(
                    self._on_assist_endpoint(self.snapshot.get('OPENROUTER_URL', ''))
                    if model_type in _TEXT_DIALECT_MODEL_TYPES
                    else ''
                ),
            }

    def _provider_type_from_assist_key(self, provider_key: str) -> str:
        profile = self.assist_profiles().get(str(provider_key or '').strip(), {})
        if isinstance(profile, dict):
            return _normalize_provider_type_value(profile.get('PROVIDER_TYPE'))
        return 'openai_compatible'

    def _provider_type_from_core_key(self, provider_key: str) -> str:
        profile = self.core_profiles().get(str(provider_key or '').strip(), {})
        if isinstance(profile, dict):
            return _normalize_provider_type_value(profile.get('PROVIDER_TYPE'))
        return self._provider_type_from_assist_key(provider_key)

    def _custom_slot_provider_type(self, target_model_type: str, effective_url: str = '') -> str:
        """Wire protocol of a hand-entered slot: its stored ``anthropic`` protocol
        speaks the Messages API (like the named Claude provider), anything else
        is OpenAI-compatible.

        Like the dialect, the protocol travels with the endpoint it was chosen
        for: when ``effective_url`` (where the requesting slot's requests go)
        is given, it must be the same endpoint as this slot's own URL."""
        from config.providers import (
            API_PROTOCOL_ANTHROPIC,
            API_PROTOCOL_RUNTIME_SLOT_PREFIXES,
            normalize_api_protocol,
        )

        prefix = _TIERS[target_model_type].prefix
        source = _TIERS[target_model_type]
        source_url = str(self.snapshot.get(source.custom_url) or '').strip()
        complete = source_url and str(self.snapshot.get(source.custom_model) or '').strip()
        if effective_url and complete and not self.same_endpoint(source_url, effective_url):
            return 'openai_compatible'
        if (
            complete
            and prefix in API_PROTOCOL_RUNTIME_SLOT_PREFIXES
            and normalize_api_protocol(self.snapshot.get(f'{prefix}ModelApiProtocol'))
            == API_PROTOCOL_ANTHROPIC
        ):
            return 'anthropic'
        return 'openai_compatible'

    def _named_candidates(self, provider: str, *, include_decision: bool = False) -> list[str]:
        """Addresses declared by the selected provider, including any dedicated decision route."""
        profile = self.assist_profiles().get(provider)
        if not isinstance(profile, dict):
            return []
        candidates = self.manager._provider_url_candidates(profile, 'OPENROUTER_URL', 'OPENROUTER_URLS')
        if include_decision and profile.get('DECISION_URL'):
            return [*candidates, str(profile['DECISION_URL'])]
        return candidates

    def _resolved_provider_type_for_model(
        self,
        target_model_type: str,
        _seen: frozenset[str] = frozenset(),
        effective_url: str = '',
    ) -> str:
        if target_model_type in _seen:
            return _normalize_provider_type_value(self.snapshot.get('PROVIDER_TYPE'))
        seen = _seen | {target_model_type}
        slot = _TIERS[target_model_type]
        provider = str(self.snapshot.get(f'{slot.prefix}ModelProvider') or '').strip()
        if provider == 'custom':
            return self._custom_slot_provider_type(target_model_type, effective_url)
        if provider in ('follow_conversation', 'follow_memory'):
            return self._resolved_provider_type_for_model(
                provider.removeprefix('follow_'), seen, effective_url
            )
        if provider == 'follow_core':
            return self._provider_type_from_core_key(self.snapshot.get('CORE_API_TYPE', ''))
        if provider == 'follow_assist':
            return _normalize_provider_type_value(self.snapshot.get('PROVIDER_TYPE'))

        # An incomplete slot can inherit an assist URL while retaining a
        # different named provider in the dropdown. Keep protocol and
        # credentials on the same endpoint.
        if provider:
            url = str(self.snapshot.get(slot.custom_url) or '').strip()
            if not url or any(self.same_endpoint(url, c) for c in self._named_candidates(provider)):
                return self._provider_type_from_assist_key(provider)
        fallback = slot.fallback_type
        if fallback == 'core':
            return self._provider_type_from_core_key(self.snapshot.get('CORE_API_TYPE', ''))
        if fallback in _TIERS:
            return self._resolved_provider_type_for_model(fallback, seen, effective_url)
        return _normalize_provider_type_value(self.snapshot.get('PROVIDER_TYPE'))

    def _on_endpoint(self, effective_url: str, provider_key: str, endpoints: list) -> str:
        from config.providers import API_PROTOCOL_DEFAULT

        provider_key = str(provider_key or '').strip()
        if provider_key and any(
            str(endpoint or '').strip() and self.same_endpoint(effective_url, str(endpoint))
            for endpoint in endpoints
        ):
            return provider_key
        return API_PROTOCOL_DEFAULT

    def _on_core_endpoint(self, effective_url: str) -> str:
        """Accept the profile address and the host's regional or livestream rewrites."""
        from config.providers import API_PROTOCOL_DEFAULT

        core_key = str(self.snapshot.get('CORE_API_TYPE') or '').strip()
        candidates = self._named_candidates(core_key)
        # Avoid region rewrites on a direct match. Each rewrite can emit a
        # livestream warning even if no rewritten endpoint will be used.
        direct = self._on_endpoint(effective_url, core_key, candidates)
        if direct != API_PROTOCOL_DEFAULT:
            return direct
        routed = [
            self.manager._adjust_free_api_url(str(c or ''), True, non_mainland=overseas)
            for c in candidates
            for overseas in (False, True)
        ]
        return self._on_endpoint(effective_url, core_key, routed)

    def _resolved_api_dialect_for_model(
        self,
        target_model_type: str,
        effective_url: str = '',
        _seen: frozenset[str] = frozenset(),
    ) -> str:
        """Request dialect of a text slot, resolved along the same chain as its provider type.

        A slot whose provider is 'custom' has its stored protocol
        (config.providers.API_PROTOCOLS). Any other slot runs on a provider
        the user chose, and its dialect is that provider's key: a named
        provider, the core provider (follow_core) or the assist provider
        (follow_assist, an empty slot falling back to assist). follow_* and
        empty slots take the dialect of the slot they fall back to, exactly
        where _resolved_provider_type_for_model takes the provider type from;
        a named provider whose URL is not one of its own candidates falls back
        the same way.

        The dialect travels with the endpoint it was chosen for: it applies
        only while ``effective_url`` (where this slot's requests go) is the
        same endpoint as the source's own (the custom slot's complete config,
        the named provider's slot URL, the core / assist provider's URL).
        Anything else sends nothing provider-specific ('').
        """
        from config.providers import (
            API_PROTOCOL_DEFAULT,
            API_PROTOCOL_RUNTIME_SLOT_PREFIXES,
            custom_slot_dialect,
            normalize_api_protocol,
        )

        if target_model_type in _seen:
            return API_PROTOCOL_DEFAULT
        seen = _seen | frozenset((target_model_type,))
        prefix = _TIERS[target_model_type].prefix
        provider = str(self.snapshot.get(f'{prefix}ModelProvider') or '').strip()

        def _inherit(source_type: str) -> str:
            return self._resolved_api_dialect_for_model(source_type, effective_url, seen)

        def _from_fallback() -> str:
            fallback_type = _TIERS[target_model_type].fallback_type
            if fallback_type in _TIERS:
                return _inherit(fallback_type)
            if fallback_type == 'assist':
                return self._on_assist_endpoint(effective_url)
            return API_PROTOCOL_DEFAULT

        if provider == 'custom':
            source = _TIERS[target_model_type]
            source_url = str(self.snapshot.get(source.custom_url) or '').strip()
            source_model = str(self.snapshot.get(source.custom_model) or '').strip()
            if not (source_url and source_model):
                # Incomplete: the source slot itself runs on what it falls back to.
                return _from_fallback()
            if prefix not in API_PROTOCOL_RUNTIME_SLOT_PREFIXES or not self.same_endpoint(
                source_url, effective_url
            ):
                return API_PROTOCOL_DEFAULT
            # No Kimi Code protocol to pick, and the named provider does not offer
            # every region / model: on its coding endpoint, anthropic is Kimi Code.
            return custom_slot_dialect(
                normalize_api_protocol(self.snapshot.get(f'{prefix}ModelApiProtocol')),
                source_url,
            )
        if provider == 'follow_conversation':
            if target_model_type == 'conversation':
                return self._on_assist_endpoint(effective_url)
            return _inherit('conversation')
        if provider == 'follow_memory':
            if target_model_type == 'memory':
                return self._on_assist_endpoint(effective_url)
            return _inherit('memory')
        if provider == 'follow_core':
            return self._on_core_endpoint(effective_url)
        if provider == 'follow_assist':
            return self._on_assist_endpoint(effective_url)
        if not provider:
            return _from_fallback()
        # A dedicated decision endpoint can use the provider's request
        # dialect even if it differs from its regular chat endpoint.
        url = str(self.snapshot.get(_TIERS[target_model_type].custom_url) or '').strip()
        candidates = self._named_candidates(provider, include_decision=prefix == 'decision')
        if not url or not any(self.same_endpoint(url, c) for c in candidates):
            return _from_fallback()
        return self._on_endpoint(effective_url, provider, [url])

    def _on_assist_endpoint(self, url: object) -> str:
        """The assist provider's key while ``url`` is the assist provider's URL.

        Counterpart of ``_on_core_endpoint()``, which takes the profile's own addresses and
        their route-rewritten forms. OPENROUTER_URL already is the rewritten form,
        so add the profile's own address where the rewrite changes it (the free
        ``lanlan.tech`` host): the agent tiers stay there (AGENT_TIER_URL_KEYS
        exemption in get_core_config) and it is still the assist provider's.
        """
        assist_key = str(self.snapshot.get('assistApi') or '').strip()
        url = str(url or '').strip()
        if not (assist_key and url):
            return ''

        def _region_rewritten(candidate: str) -> bool:
            # Host match, as in _adjust_free_api_url (only lanlan.tech is rewritten).
            try:
                host = (urlparse(candidate).hostname or '').lower()
            except ValueError:
                return False
            return any(host == h or host.endswith('.' + h) for h in self.manager._REGION_HOSTS_RAW)

        endpoints = [self.snapshot.get('OPENROUTER_URL')]
        assist_profile = self.assist_profiles().get(assist_key)
        if isinstance(assist_profile, dict):
            endpoints.extend(
                c
                for c in self.manager._provider_url_candidates(
                    assist_profile, 'OPENROUTER_URL', 'OPENROUTER_URLS'
                )
                if _region_rewritten(c)
            )
        if any(
            str(endpoint or '').strip() and self.same_endpoint(url, str(endpoint)) for endpoint in endpoints
        ):
            return assist_key
        return ''

    def _resolved_realtime_api_type(self) -> str:
        """Wire dialect for a custom-configured realtime session.

        Only two answers are coherent here. ``local`` means an endpoint the
        user typed themselves. Everything else follows the core provider —
        including an explicitly named one.

        Returning a named provider's own identity looks like honouring the
        user's pick, but this value is not just the realtime dialect: it
        becomes the process-wide core api type, which also selects the TTS
        worker, the native-voice catalog and the audio credential. Those
        still resolve against the core provider, so a divergent pick
        produced e.g. a Qwen TTS worker holding the OpenAI core key —
        silence, plus one vendor's credential sent to another. The audio
        stack has exactly one provider identity; a per-slot override cannot
        express a second one, so it is not offered (the omni dropdown lists
        only the follow options and the custom entry) and not honoured here.
        """
        omni_provider = str(self.snapshot.get('omniModelProvider') or '').strip()
        if omni_provider == 'custom':
            return 'local'
        # Legacy configurations allowed hand-entered realtime endpoints before omniModelProvider existed; they have
        # no provider value but are genuinely custom endpoints and must preserve previous behavior.
        # Require actually persisted omniModelUrl; profile-default-filled URLs never enter
        # this key, avoiding misclassification of unselected configurations as custom.
        if not omni_provider and str(self.snapshot.get('omniModelUrl') or '').strip():
            return 'local'
        return str(self.snapshot.get('CORE_API_TYPE', '') or '')

    def _finalize(self, model_type: str, result: dict, treat_as_custom: bool) -> dict:
        # Keep the dialogue window tied to the effective custom conversation slot.
        # Snapshot loading preserves its raw value for dialogue admission to validate.
        if (model_type == 'conversation' and treat_as_custom and result.get('is_custom')
                and str(self.snapshot.get('conversationModelProvider') or '').strip() == 'custom'
                and 'CONVERSATION_MODEL_CONTEXT_WINDOW' in self.snapshot):
            result = {**result, 'context_window': self.snapshot['CONVERSATION_MODEL_CONTEXT_WINDOW']}
        if model_type != 'decision':
            return result
        from utils.decision_client.schema import (
            infer_decision_protocol,
            resolve_decision_endpoint,
        )

        assist_profiles = self.assist_profiles()
        selected_provider = str(self.snapshot.get('decisionModelProvider') or '').strip()
        if not treat_as_custom or selected_provider in ('', 'follow_assist'):
            effective_provider = str(self.snapshot.get('assistApi') or '').strip()
        elif selected_provider == 'follow_core':
            effective_provider = str(self.snapshot.get('CORE_API_TYPE') or '').strip()
        elif selected_provider == 'custom':
            effective_provider = ''
        else:
            effective_provider = selected_provider

        profile = assist_profiles.get(effective_provider, {}) if effective_provider else {}
        if not isinstance(profile, dict):
            profile = {}

        model_name = str(result.get('model') or '').strip()
        base_url = str(result.get('base_url') or '').strip()
        profile_protocol = (
            str(
                profile.get('DECISION_PROTOCOL')
                or (self.snapshot.get('DECISION_PROTOCOL') if not treat_as_custom else '')
                or ''
            )
            .strip()
            .lower()
        )
        profile_model = str(profile.get('DECISION_MODEL') or '').strip()
        profile_decision_url = str(
            profile.get('DECISION_URL')
            or (self.snapshot.get('DECISION_URL') if not treat_as_custom else '')
            or ''
        ).strip()

        profile_url_candidates = self.manager._provider_url_candidates(
            profile, 'OPENROUTER_URL', 'OPENROUTER_URLS'
        )
        base_url_matches_profile = (
            not base_url
            or any(self.same_endpoint(base_url, c) for c in profile_url_candidates)
            or (bool(profile_decision_url) and self.same_endpoint(base_url, profile_decision_url))
        )

        # Preserve custom/gateway base_url instead of forcing the profile's fixed
        # DECISION_URL onto a different host; only apply profile_decision_url when
        # base_url still targets the profile's default service.
        decision_protocol = infer_decision_protocol(
            model_name,
            base_url,
            dialect=result.get('api_protocol'),
            profile_protocol=profile_protocol,
            profile_model=profile_model,
        )
        # Workspace-only native endpoints (Bailian decision-model): the
        # profile carries a host template filled with the user's saved
        # workspace API Host. It applies only while the slot still targets the
        # profile's own service; a hand-entered URL (custom provider or
        # gateway) wins. A saved bare workspace ID takes its region from the
        # chat endpoint the key resolved to, and a region without a documented
        # decision endpoint (e.g. DashScope US) decides with chat instead.
        native_unavailable_reason = ''
        decision_url_template = str(profile.get('DECISION_URL_TEMPLATE') or '').strip()
        if (
            decision_url_template
            and decision_protocol != 'chat_fallback'
            and base_url_matches_profile
            and not profile_decision_url
        ):
            from config.api_profiles import ASSIST_WORKSPACE_HOST_FIELDS
            from utils.decision_client.workspace import resolve_workspace_decision_url

            workspace_fields = ASSIST_WORKSPACE_HOST_FIELDS.get(effective_provider)
            stored_workspace = self.snapshot.get(workspace_fields[2], '') if workspace_fields else ''
            profile_decision_url, native_unavailable_reason = resolve_workspace_decision_url(
                decision_url_template,
                stored_workspace,
                base_url or str(profile.get('OPENROUTER_URL') or '').strip(),
            )

        decision_url = resolve_decision_endpoint(
            decision_protocol,
            base_url,
            profile_decision_url
            if (decision_protocol != 'chat_fallback' and base_url_matches_profile)
            else '',
        )
        # Only pair fallback_model with the decision slot's own base_url/api_key
        # when this slot targets a known profile's default service. For custom or
        # gateway-overridden slots, keep fallback_model empty so DecisionClient
        # resolves a complete emotion/summary chat slot instead of mixing provider
        # A's model name with provider B's endpoint.
        fallback_model = (
            str(profile.get('RECOGNITION_MODEL') or profile.get('MEMORY_MODEL') or '').strip()
            if (profile and base_url_matches_profile)
            else ''
        )

        enriched = dict(result)
        if native_unavailable_reason:
            # No usable native host: run the slot as a plain chat decision with
            # the profile's chat model instead of sending a request that can
            # only 404 (the native model name is not a chat model either).
            enriched['native_decision_model'] = model_name
            if fallback_model:
                enriched['model'] = fallback_model
            decision_protocol = 'chat_fallback'
            decision_url = resolve_decision_endpoint(decision_protocol, base_url, '')
        enriched['decision_protocol'] = decision_protocol
        enriched['decision_url'] = decision_url
        enriched['fallback_model'] = fallback_model
        enriched['native_unavailable_reason'] = native_unavailable_reason
        return enriched
