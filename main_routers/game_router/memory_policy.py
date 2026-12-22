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

"""Compatibility re-export facade for per-game memory policy helpers.

Canonical domain implementation lives in ``services/game/memory_policy.py``.
"""

from services.game.memory_policy import (  # noqa: F401
    _BADMINTON_GAME_MEMORY_PAYLOAD_KEYS,
    _BADMINTON_GAME_MEMORY_POLICY_FIELDS,
    _DEFAULT_BADMINTON_GAME_MEMORY_ENABLED,
    _DEFAULT_GAME_MEMORY_TAIL_COUNT,
    _DEFAULT_GENERIC_GAME_MEMORY_ENABLED,
    _DEFAULT_SOCCER_GAME_MEMORY_ENABLED,
    _GAME_MEMORY_ARCHIVE_OWNER_FEATURE,
    _GAME_MEMORY_ARCHIVE_OWNER_GENERIC,
    _GAME_MEMORY_POLICY_PAYLOAD_KEYS,
    _GENERIC_GAME_MEMORY_POLICY_FIELDS,
    _MAX_GAME_MEMORY_TAIL_COUNT,
    _SOCCER_GAME_MEMORY_PAYLOAD_KEYS,
    _SOCCER_GAME_MEMORY_POLICY_FIELDS,
    _attach_game_memory_flag_to_event,
    _badminton_game_memory_policy,
    _badminton_game_memory_policy_from_payload,
    _game_memory_archive_enabled,
    _game_memory_camel_key,
    _game_memory_default_enabled,
    _game_memory_enabled,
    _game_memory_event_reply_enabled,
    _game_memory_payload_keys,
    _game_memory_player_interaction_enabled,
    _game_memory_policy,
    _game_memory_policy_fields,
    _game_memory_policy_from_payload,
    _game_memory_postgame_context_enabled,
    _normalize_game_memory_archive_owner,
    _normalize_game_memory_tail_count,
    _normalize_game_memory_type,
    _normalize_soccer_game_memory_enabled,
    _payload_bool_from_keys,
    _soccer_game_memory_archive_enabled,
    _soccer_game_memory_event_reply_enabled,
    _soccer_game_memory_player_interaction_enabled,
    _soccer_game_memory_policy,
    _soccer_game_memory_policy_from_payload,
    _soccer_game_memory_postgame_context_enabled,
    _sync_generic_game_memory_aliases,
)
