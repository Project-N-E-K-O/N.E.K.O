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

"""Backend prompt and runtime text modules for Xiao8.

Scope boundary:
- Allowed here: LLM prompts / tool descriptions, character voice lines,
  persisted backend memory/ledger text, and standalone non-SPA callback pages.
- Forbidden here: frontend UI display copy (button labels, form field/option
  labels, card titles/hints, Toast/HUD notices, user-facing HTTP error messages).
  Frontend copy belongs in ``static/locales/*.json`` or
  ``frontend/plugin-manager/src/i18n/``; backend APIs should return stable
  structured keys (``error_code`` / ``key`` / ``choice`` / ``reason``) plus
  interpolation params (and an optional single-language English fallback).

Heuristic static guardrail: ``scripts/check_prompt_hygiene.py`` checks UI naming
and HTML snippets in ``config/prompts/`` as well as ``HTTPException``/UI payload
references to ``config.prompts`` (plain single-language strings still rely on review).
"""
