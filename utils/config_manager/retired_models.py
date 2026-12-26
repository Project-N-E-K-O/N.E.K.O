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

"""Rewrite saved model ids that their vendor has retired.

A model id the user picked or typed is sent to the vendor verbatim, so once
the vendor retires it every request fails (or, for the decision slot, quietly
drops to the chat-model fallback). Each table below maps one retired id to its
vendor-named successor. The rules are deliberately narrow:

* only an exact retired id is rewritten, compared after stripping surrounding
  whitespace and ignoring case, the same normalisation the readers apply when
  they recognise a model id; anything else the user saved is left alone;
* the rewrite is idempotent: a successor is never itself a retired id, so a
  second run finds nothing to change;
* callers log only the slot and the two catalogue ids, never the saved string,
  keys, or any other user content.
"""

from __future__ import annotations

from typing import Any

from utils.subscriptions.plans import TEXT_TIERS

# Custom decision slot (``decisionModelId`` in core_config.json).
# Bailian retires decision-model-preview on 2026-12-14; decision-model is the
# released version (https://help.aliyun.com/zh/model-studio/decision-model-api).
RETIRED_DECISION_MODEL_IDS: dict[str, str] = {
    'decision-model-preview': 'decision-model',
}

# Subscription plan tiers (``plans.<plan>.tiers`` in subscriptions.json), per plan.
# Bailian retires qwen3.5-plus on 2027-01-19, Coding Plan included; qwen3.7-plus
# is the plan's default and recommended model, and also reads images.
# Ark stops serving glm-5.3 on its Coding Plan on 2027-01-05 and kimi-k2.8-preview on
# 2027-01-06, and names glm-5.4 and kimi-k3.1-pro as the successors
# (https://ark.volcengine.com/region:cn-beijing/docs/coding-plan-personal-model-deprecation).
# Other plans still offer glm-5.3.
RETIRED_SUBSCRIPTION_MODEL_IDS: dict[str, dict[str, str]] = {
    'bailian_coding_plan': {
        'qwen3.5-plus': 'qwen3.7-plus',
    },
    'ark_coding_plan': {
        'glm-5.3': 'glm-5.4',
        'kimi-k2.8-preview': 'kimi-k3.1-pro',
    },
}

DECISION_MODEL_FIELD = 'decisionModelId'

# (slot, retired id, successor id): safe to log, holds catalogue ids only.
Migration = tuple[str, str, str]


def _successor(value: Any, table: dict[str, str]) -> tuple[str, str] | None:
    if not isinstance(value, str):
        return None
    retired = value.strip().lower()
    successor = table.get(retired)
    if successor is None:
        return None
    return retired, successor


def migrate_retired_decision_model(core_cfg: Any) -> list[Migration]:
    """Rewrite a retired id in the custom decision slot of ``core_cfg``, in place."""
    if not isinstance(core_cfg, dict):
        return []
    hit = _successor(core_cfg.get(DECISION_MODEL_FIELD), RETIRED_DECISION_MODEL_IDS)
    if hit is None:
        return []
    retired, successor = hit
    core_cfg[DECISION_MODEL_FIELD] = successor
    return [(DECISION_MODEL_FIELD, retired, successor)]


def migrate_retired_subscription_models(document: Any) -> list[Migration]:
    """Rewrite retired ids in subscription tiers of a subscriptions.json document, in place.

    Works on the raw document: only a matching tier value is replaced, every
    other key and value (unknown fields, whitespace in other tiers) is kept.
    """
    if not isinstance(document, dict) or not isinstance(document.get('plans'), dict):
        return []
    migrations: list[Migration] = []
    for plan_id, table in RETIRED_SUBSCRIPTION_MODEL_IDS.items():
        entry = document['plans'].get(plan_id)
        tiers = entry.get('tiers') if isinstance(entry, dict) else None
        if not isinstance(tiers, dict):
            continue
        for tier, model in list(tiers.items()):
            # Only the tiers the store knows: their names are fixed, so they are
            # safe to log, and nothing else in the file is ours to change.
            if tier not in TEXT_TIERS:
                continue
            hit = _successor(model, table)
            if hit is None:
                continue
            retired, successor = hit
            tiers[tier] = successor
            migrations.append((f'{plan_id}.{tier}', retired, successor))
    return migrations
