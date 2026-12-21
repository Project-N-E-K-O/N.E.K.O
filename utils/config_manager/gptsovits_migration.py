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

"""One-time explicit provider for very old GPT-SoVITS voice configs.

GPT-SoVITS is on when the TTS slot's provider (``ttsModelProvider``) is
``gptsovits``; before that dropdown, a ``gptsovitsEnabled`` flag said so, and
before the flag a TTS slot holding only a local server address (no model, no
key) was a GPT-SoVITS setup. The settings page kept recognising that last
shape by its address and showed GPT-SoVITS as on, writing ``gptsovits`` the
next time the page was saved.

That guess now happens once, here: every reader of the raw
``core_config.json`` runs :func:`migrate_legacy_gptsovits_provider` after the
other field migrations and startup persists the result. A config the page
would have shown as GPT-SoVITS gets ``ttsModelProvider = "gptsovits"``;
nothing else changes. The run is recorded in ``gptsovitsProviderMigrationVersion``
and never repeated, so a later choice of the user is never overridden.
"""

from __future__ import annotations

from typing import Any

PROVIDER_FIELD = 'ttsModelProvider'
VERSION_FIELD = 'gptsovitsProviderMigrationVersion'
MIGRATION_VERSION = 1
GPTSOVITS_PROVIDER = 'gptsovits'

# Provider values that meant "nothing chosen" (the page fell back to the old flag / guess).
_UNCHOSEN_PROVIDERS = ('', 'follow_assist', 'follow_core')
_DISABLED_VOICE_PREFIX = '__gptsovits_disabled__|'
_LOCAL_URL_PREFIXES = ('http://127.0.0.1:', 'http://localhost:', 'https://127.0.0.1:', 'https://localhost:')
# What JavaScript's String.prototype.trim removes (the page's rule is reproduced exactly).
_JS_WHITESPACE = (
    '\t\n\v\f\r              '
    '    　﻿'
)


def _js_text(value: Any) -> str | None:
    """``(value || '').trim()`` of the page; None where the page would have thrown (a non-string)."""
    if not value:
        return ''
    if not isinstance(value, str):
        return None
    return value.strip(_JS_WHITESPACE)


def looks_like_legacy_gptsovits(core_cfg: dict) -> bool:
    """Whether the settings page's old guess showed this config as GPT-SoVITS on.

    Its rule, unchanged: no provider chosen (missing, empty, ``follow_assist``
    or ``follow_core``); no ``gptsovitsEnabled`` boolean; the voice field not a
    disabled-GPT-SoVITS placeholder; and the TTS URL an http(s) address on
    ``127.0.0.1`` / ``localhost`` with an explicit port, with no model and no key.
    """
    if not isinstance(core_cfg, dict):
        return False
    provider = _js_text(core_cfg.get(PROVIDER_FIELD))
    if provider is None or provider not in _UNCHOSEN_PROVIDERS:
        return False
    if isinstance(core_cfg.get('gptsovitsEnabled'), bool):
        return False
    voice = core_cfg.get('ttsVoiceId')
    if voice and (not isinstance(voice, str) or voice.startswith(_DISABLED_VOICE_PREFIX)):
        return False
    url, model, key = (_js_text(core_cfg.get(f)) for f in ('ttsModelUrl', 'ttsModelId', 'ttsModelApiKey'))
    if url is None or model is None or key is None or model or key:
        return False
    lowered = url.rstrip('/').lower()
    if not (lowered.startswith('http://') or lowered.startswith('https://')):
        return False
    return lowered.startswith(_LOCAL_URL_PREFIXES)


def _migration_version(core_cfg: dict) -> int:
    value = core_cfg.get(VERSION_FIELD)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def migrate_legacy_gptsovits_provider(core_cfg: dict) -> bool:
    """Write ``gptsovits`` as the TTS provider of an old address-only GPT-SoVITS config, once.

    In place; True when anything changed (including recording the run).
    """
    if not isinstance(core_cfg, dict) or _migration_version(core_cfg) >= MIGRATION_VERSION:
        return False
    if looks_like_legacy_gptsovits(core_cfg):
        core_cfg[PROVIDER_FIELD] = GPTSOVITS_PROVIDER
    core_cfg[VERSION_FIELD] = MIGRATION_VERSION
    return True
