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

"""One-time choice of a provider or protocol for old hand-entered ("custom") slots.

Requests used to guess a slot's provider from its URL; they now follow the
provider the user chose (``config.providers``). A custom slot saved before that
change has no ``{prefix}ModelApiProtocol`` field and relied on the guess, so
every reader of the raw ``core_config.json`` runs
:func:`migrate_custom_slot_protocols` right after ``migrate_renamed_tier_fields``,
and startup persists the result once. It runs until
``apiProtocolMigrationVersion`` is recorded, and then never again, so a
protocol the user picks later (including the default ``""``) is never changed.
Only a slot whose provider is ``custom`` and whose protocol is missing or
``""`` is touched: the first protocol release offered only ``""`` and
``chat_template``, and its ``""`` still meant "guess from the address".

The vision slot has no settings card any more, but an old custom vision slot
still sends requests: it gets layer 2's protocol (no notice, nothing shows it).

Layer 1: the slot's URL is exactly one of a built-in provider's own URLs and
the slot would keep its key and model under that provider: the slot becomes
that named provider (URL, key and model are left as they are). The key book
entry of that provider must hold the slot's key or nothing; when it holds
nothing, the slot's key is written there.

Layer 2: the old address rules (``legacy_endpoint_dialect``) pick a protocol:
Anthropic's own host -> ``anthropic``; Google's Gemini hosts -> ``gemini``;
any DashScope / Bailian address (workspace hosts and relays included) ->
``dashscope``, plus a notice on a DashScope host (explicit caching needs the
named provider); Kimi Code's address -> ``anthropic`` (the runtime keeps Kimi
Code's dialect on that address, see ``config.providers.custom_slot_dialect``). Any other address the old rules gave
special behaviour (DeepSeek, GLM, SiliconFlow, Kimi, OpenCode, the routers,
...) gets ``""`` and a notice naming the provider to pick; an unrecognised
address gets ``""`` silently, which is what it got before.

Notices are kept in ``apiProtocolMigrationNotices`` (``[{slot, provider}]``)
until the settings page shows them and saves the list cleared.
"""

from __future__ import annotations

from typing import Any

from config.providers import (
    API_PROTOCOL_ANTHROPIC,
    API_PROTOCOL_DASHSCOPE,
    API_PROTOCOL_DEFAULT,
    API_PROTOCOL_GEMINI,
    API_PROTOCOL_SLOT_PREFIXES,
)

NOTICES_FIELD = 'apiProtocolMigrationNotices'
VERSION_FIELD = 'apiProtocolMigrationVersion'
MIGRATION_VERSION = 1
# Slots without a settings card: layer 2 only, never a notice.
_HIDDEN_SLOT_PREFIXES: tuple[str, ...] = ('vision',)

# Profile model key a named slot of each prefix takes its tier default from
# (ConfigManager._SLOT_PROFILE_MODEL_KEYS).
_SLOT_PROFILE_MODEL_KEYS = {
    'conversation': 'CONVERSATION_MODEL',
    'memory': 'MEMORY_MODEL',
    'gameMain': 'CONVERSATION_MODEL',
    'gameSummary': 'MEMORY_MODEL',
    'recognition': 'RECOGNITION_MODEL',
    'decision': 'DECISION_MODEL',
    'agent': 'AGENT_MODEL',
    'agentSmall': 'RECOGNITION_MODEL',
    'agentAdvanced': 'AGENT_MODEL',
    'gameRecognition': 'RECOGNITION_MODEL',
}


def _text(value: Any) -> str:
    return str(value or '').strip() if isinstance(value, (str, int, float)) else ''


def _truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ('1', 'true', 'yes', 'on')
    return bool(value)


def _candidates(profile: dict) -> list[str]:
    urls = [profile.get('OPENROUTER_URL')]
    extra = profile.get('OPENROUTER_URLS')
    if isinstance(extra, list):
        urls.extend(extra)
    seen: list[str] = []
    for url in urls:
        url = _text(url)
        if url and url.lower().startswith(('http://', 'https://')) and url not in seen:
            seen.append(url)
    return seen


def _slot_choices(prefix: str) -> list[tuple[str, dict, dict]]:
    """(key, profile, raw profile) of every built-in provider a slot of ``prefix`` may name."""
    from utils.api_config_loader import get_assist_api_profiles, get_config

    raw_profiles = (get_config() or {}).get('assist_api_providers') or {}
    choices = []
    for key, profile in (get_assist_api_profiles() or {}).items():
        raw = raw_profiles.get(key) if isinstance(raw_profiles.get(key), dict) else {}
        if not isinstance(profile, dict) or key.startswith('_'):
            continue
        if _truthy(raw.get('subscription_panel_only')) or _truthy(raw.get('is_free_version')):
            continue
        supported = raw.get('supported_model_types')
        if isinstance(supported, list) and prefix not in supported:
            continue
        choices.append((key, profile, raw))
    return choices


def _named_provider_for(prefix: str, core_cfg: dict, url: str, model: str, key: str) -> str:
    """Layer 1: ``(provider, key book field to fill or '')`` for the built-in provider this slot is.

    A named slot takes its key from the API key book (``api_key_registry``
    ``config_field``) whenever that holds one, and the settings page writes the
    book value into the slot field. So the slot switches when the book's
    effective key is this very key, or when the book has no key at all (the
    caller then writes the slot's key into the book entry). A book holding
    another key keeps the slot custom. The book's effective key includes the
    core key the runtime derives for the core / assist provider, so filling the
    book never replaces a key another slot already uses. The slot URL is
    re-pinned to the provider's saved region and, for a fixed-model provider,
    its model is the provider's own: both must already be the slot's.
    """
    from utils.api_config_loader import get_config
    from utils.http.url import same_endpoint

    if not (url and model and key):
        return '', ''
    registry = (get_config() or {}).get('api_key_registry') or {}
    resolved = core_cfg.get('resolvedProviderUrls')
    resolved = resolved if isinstance(resolved, dict) else {}
    for provider, profile, raw in _slot_choices(prefix):
        candidates = _candidates(profile)
        if prefix == 'decision' and _text(profile.get('DECISION_URL')):
            candidates.append(_text(profile.get('DECISION_URL')))
        if not any(same_endpoint(url, c) for c in candidates):
            continue
        entry = registry.get(provider)
        book_field = _text(entry.get('config_field')) if isinstance(entry, dict) else ''
        if not book_field:
            continue
        book_key = _effective_book_key(core_cfg, provider, book_field)
        if book_key and book_key != key:
            continue
        if not book_key and _other_named_slot_keys(core_cfg, provider, prefix) - {key}:
            # Another slot that already names this provider runs on its own key
            # while the book is empty; filling the book would replace that key.
            continue
        pinned = _text(resolved.get(f'assist:{provider}'))
        primary = pinned if pinned in candidates else (candidates[0] if candidates else '')
        if len(_candidates(profile)) > 1 and not same_endpoint(url, primary):
            # The page and the runtime would move the slot to the provider's pinned region.
            continue
        if _truthy(raw.get('fixed_model')):
            profile_key = _SLOT_PROFILE_MODEL_KEYS.get(prefix, '')
            fixed = _text(profile.get(profile_key)) or _text(profile.get('CONVERSATION_MODEL'))
            if fixed != model:
                continue
        return provider, ('' if book_key else book_field)
    return '', ''


def _other_named_slot_keys(core_cfg: dict, provider: str, prefix: str) -> set[str]:
    """Own keys of the other slots whose provider is ``provider`` (read while the book is empty)."""
    keys = set()
    for field, value in core_cfg.items():
        if not (isinstance(field, str) and field.endswith('ModelProvider')) or field == f'{prefix}ModelProvider':
            continue
        if _text(value) != provider:
            continue
        own = _text(core_cfg.get(field[: -len('Provider')] + 'ApiKey'))
        if own:
            keys.add(own)
    return keys


def _effective_book_key(core_cfg: dict, provider: str, book_field: str) -> str:
    """The key the runtime reads for ``provider`` from the key book (get_core_config ``_fb``).

    The stored entry, or else ``coreApiKey`` when the provider is the core or
    assist provider and can serve as a core provider."""
    stored = _text(core_cfg.get(book_field))
    if stored:
        return stored
    from utils.api_config_loader import get_core_api_profiles

    core_provider = _text(core_cfg.get('coreApi')) or 'qwen'
    assist_provider = _text(core_cfg.get('assistApi')) or ('free' if core_provider == 'free' else 'qwen')
    core_key = _text(core_cfg.get('coreApiKey'))
    if core_key == 'free-access':
        core_key = ''
    if provider in ({core_provider, assist_provider} & set(get_core_api_profiles() or {})):
        return core_key
    return ''


# DashScope rows -> the provider whose explicit (body-level) caching the slot had
# on that host; the dashscope protocol never sends body cache_control.
_DASHSCOPE_ROW_PROVIDER = {
    'qwen': 'qwen', 'qwen_intl': 'qwen_intl', 'qwen_us': 'qwen_intl',
    'qwen_coding_intl': 'bailian_coding_plan', 'qwen_token_plan': 'bailian_token_plan',
    'qwen_token_plan_intl': 'bailian_token_plan',
}


# International rows whose provider in the slot dropdown has only the domestic
# address (GLM: api.z.ai, SiliconFlow: api.siliconflow.com).
_ROWS_WITHOUT_A_PROVIDER_REGION = frozenset({'glm_intl', 'silicon_intl'})


def _dashscope_notice_provider(url: str, row_id: str) -> str:
    """The provider to pick for a DashScope host: the one whose own URL is on that host, else the row's."""
    from urllib.parse import urlsplit

    from utils.api_config_loader import get_config

    host = (urlsplit(url).hostname or '').lower()
    row_provider = _DASHSCOPE_ROW_PROVIDER.get(row_id, 'qwen')
    owners = []
    config = get_config() or {}
    tables = (config.get('assist_api_providers') or {}, config.get('subscription_plans') or {})
    for provider, raw in (item for table in tables if isinstance(table, dict) for item in table.items()):
        if not isinstance(raw, dict) or provider.startswith('_'):
            continue
        regions = raw.get('regions') if isinstance(raw.get('regions'), dict) else {}
        urls = [raw.get('openrouter_url'), *regions.values()]
        if any(isinstance(u, str) and (urlsplit(u).hostname or '').lower() == host for u in urls):
            owners.append(provider)
    # The Coding Plan host (coding.dashscope...) matches the generic DashScope row.
    return row_provider if (row_provider in owners or not owners) else owners[0]


def _plan_for_url(url: str) -> str:
    """The subscription plan whose own address (a region URL) this is, or ''."""
    from utils.api_config_loader import get_config
    from utils.http.url import same_endpoint

    plans = (get_config() or {}).get('subscription_plans') or {}
    for plan, raw in plans.items() if isinstance(plans, dict) else ():
        if plan.startswith('_') or not isinstance(raw, dict):
            continue
        regions = raw.get('regions') if isinstance(raw.get('regions'), dict) else {}
        if any(isinstance(u, str) and same_endpoint(url, u) for u in regions.values()):
            return plan
    return ''


def _notice_fits_slot(prefix: str, provider: str) -> bool:
    """Whether the slot can pick ``provider``: a plan only covers its ``tiers``; a
    provider only the slots in its ``supported_model_types``."""
    from utils.api_config_loader import get_config
    from utils.subscriptions.overlay import TIER_PREFIX

    config = get_config() or {}
    plans = config.get('subscription_plans') or {}
    if isinstance(plans, dict) and isinstance(plans.get(provider), dict):
        tiers = plans[provider].get('tiers')
        if not isinstance(tiers, list):
            return True
        return any(TIER_PREFIX.get(tier) == prefix for tier in tiers)
    raw = (config.get('assist_api_providers') or {}).get(provider)
    supported = raw.get('supported_model_types') if isinstance(raw, dict) else None
    return not isinstance(supported, list) or prefix in supported


def _protocol_for(url: str) -> tuple[str, str]:
    """Layer 2: ``(protocol, provider to notice or '')`` from the old address rules."""
    from .legacy_endpoint_dialect import (
        legacy_dashscope_row,
        legacy_is_kimi_code_url,
        legacy_is_native_genai_url,
        legacy_is_official_anthropic_host,
        legacy_provider_hint,
    )

    if not url:
        return API_PROTOCOL_DEFAULT, ''
    if legacy_is_official_anthropic_host(url):
        return API_PROTOCOL_ANTHROPIC, ''
    if legacy_is_kimi_code_url(url):
        # A custom anthropic slot on Kimi Code's coding endpoint keeps Kimi Code's
        # dialect (config.providers.custom_slot_dialect, used by the runtime and by
        # the settings page's connectivity test and model list): nothing lost.
        return API_PROTOCOL_ANTHROPIC, ''
    if legacy_is_native_genai_url(url):
        return API_PROTOCOL_GEMINI, ''
    if legacy_dashscope_row(url):
        from .legacy_endpoint_dialect import legacy_cache_provider_with_match

        row, host_matched = legacy_cache_provider_with_match(url)
        # On a DashScope host the slot also had explicit caching, which only the
        # named provider keeps: tell the user. Relays never had it.
        if not host_matched:
            return API_PROTOCOL_DASHSCOPE, ''
        return API_PROTOCOL_DASHSCOPE, _dashscope_notice_provider(url, row.provider_id)
    plan = _plan_for_url(url) if legacy_provider_hint(url) else ''
    if plan:
        # A plan's own address the old rules treated specially (GLM Coding Plan on
        # the GLM hosts): the plan keeps that; the general provider would move the
        # slot to its pay-as-you-go address.
        return API_PROTOCOL_DEFAULT, plan
    from .legacy_endpoint_dialect import legacy_resolve_cache_provider

    row = legacy_resolve_cache_provider(url)
    if row is not None and row.provider_id in _ROWS_WITHOUT_A_PROVIDER_REGION:
        # The named provider only offers the other region: switching to it would
        # change the address and the key would not work there. No notice.
        return API_PROTOCOL_DEFAULT, ''
    return API_PROTOCOL_DEFAULT, legacy_provider_hint(url)


def _migration_version(core_cfg: dict) -> int:
    value = core_cfg.get(VERSION_FIELD)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def migrate_custom_slot_protocols(core_cfg: dict) -> bool:
    """Give every old custom text slot a provider or protocol, in place; True when anything changed."""
    if not isinstance(core_cfg, dict) or _migration_version(core_cfg) >= MIGRATION_VERSION:
        return False
    notices: list[dict[str, str]] = []
    for prefix in API_PROTOCOL_SLOT_PREFIXES + _HIDDEN_SLOT_PREFIXES:
        field = f'{prefix}ModelApiProtocol'
        if _text(core_cfg.get(field)) or _text(core_cfg.get(f'{prefix}ModelProvider')) != 'custom':
            continue
        url = _text(core_cfg.get(f'{prefix}ModelUrl'))
        model = _text(core_cfg.get(f'{prefix}ModelId'))
        key = _text(core_cfg.get(f'{prefix}ModelApiKey'))
        hidden = prefix in _HIDDEN_SLOT_PREFIXES
        try:
            provider, book_field = ('', '') if hidden else _named_provider_for(prefix, core_cfg, url, model, key)
            protocol, notice = ('', '') if provider else _protocol_for(url)
        except ValueError:
            # A malformed URL (e.g. an unclosed IPv6 bracket) is no address the old rules knew.
            provider, book_field, protocol, notice = '', '', API_PROTOCOL_DEFAULT, ''
        if provider:
            if book_field:
                # The slot's key moves into the provider's empty key book entry,
                # where a named slot reads it (stored as the page stores it).
                core_cfg[book_field] = key
            core_cfg[f'{prefix}ModelProvider'] = provider
            core_cfg[field] = API_PROTOCOL_DEFAULT
        else:
            core_cfg[field] = protocol
            if notice and not hidden and _notice_fits_slot(prefix, notice):
                # A provider the slot cannot pick (e.g. a plan without this tier)
                # gets no notice; suggesting another one would change the address.
                notices.append({'slot': prefix, 'provider': notice})
    core_cfg[VERSION_FIELD] = MIGRATION_VERSION
    if notices:
        existing = core_cfg.get(NOTICES_FIELD)
        existing = [n for n in existing if isinstance(n, dict)] if isinstance(existing, list) else []
        core_cfg[NOTICES_FIELD] = existing + [n for n in notices if n not in existing]
    return True


def normalize_migration_notices(value: Any) -> list[dict[str, str]]:
    """The notices list as saved: ``[{slot, provider}]`` with known slot prefixes only."""
    if not isinstance(value, list):
        return []
    out: list[dict[str, str]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        slot, provider = _text(item.get('slot')), _text(item.get('provider'))
        if slot in API_PROTOCOL_SLOT_PREFIXES and provider and {'slot': slot, 'provider': provider} not in out:
            out.append({'slot': slot, 'provider': provider})
    return out


# Plugin model slots (plugin_models.json) ----------------------------------

PLUGIN_PROTOCOL_MIGRATION_VERSION = 1


def migrate_plugin_slot_protocols(config: Any) -> bool:
    """Give old manual plugin slots on a DashScope / Bailian address the ``dashscope`` protocol.

    ``config`` is a ``PluginModelsConfig``. Manual plugin slots name no
    provider, so only the protocol the address implied is restored: a manual
    ``openai_chat`` slot whose URL the old rules matched to a DashScope row
    (host, workspace host or relay) gets ``dashscope``. Other recognised
    addresses have no protocol to move to and are left as they are. Runs once:
    ``protocol_migration_version`` records it, so a protocol picked later is
    kept. Returns True when anything changed.
    """
    from .legacy_endpoint_dialect import legacy_dashscope_row

    if getattr(config, 'protocol_migration_version', PLUGIN_PROTOCOL_MIGRATION_VERSION) >= (
        PLUGIN_PROTOCOL_MIGRATION_VERSION
    ):
        return False
    for slot in (getattr(config, 'slots', None) or {}).values():
        if slot.source == 'manual' and slot.protocol == 'openai_chat' and legacy_dashscope_row(slot.base_url):
            slot.protocol = API_PROTOCOL_DASHSCOPE
    config.protocol_migration_version = PLUGIN_PROTOCOL_MIGRATION_VERSION
    return True
