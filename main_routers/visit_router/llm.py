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

"""Thin compatibility facade for visit one-shot LLM calls.

Domain implementation lives in ``services/visit/llm.py``. This module preserves
module-level monkeypatch surfaces (``_ACLOSE_TIMEOUT_S`` and ``one_shot``).
"""

from __future__ import annotations

from services.visit import llm as _svc
from services.visit.llm import (  # noqa: F401
    OneShotLLM,
    VisitLLMUnavailable,
    logger,
)

_ACLOSE_TIMEOUT_S = _svc._ACLOSE_TIMEOUT_S
"""Upper bound on closing the client after a call (it may run while that call is being cancelled)."""


async def one_shot(prompt: str, *, max_tokens: int, timeout: float, model_type: str = "memory") -> str:
    """Send ``prompt`` as one user message to the ``model_type`` model and return the reply text."""
    return await _svc.one_shot(
        prompt,
        max_tokens=max_tokens,
        timeout=timeout,
        model_type=model_type,
        aclose_timeout_s=_ACLOSE_TIMEOUT_S,
    )


def one_shot_llm(*, max_tokens: int, timeout: float, model_type: str = "memory") -> OneShotLLM:
    """A :data:`OneShotLLM` bound to one budget and timeout (late-binds :func:`one_shot`)."""

    async def call(prompt: str) -> str:
        return await one_shot(prompt, max_tokens=max_tokens, timeout=timeout, model_type=model_type)

    return call


__all__ = [
    "OneShotLLM",
    "VisitLLMUnavailable",
    "one_shot",
    "one_shot_llm",
]
