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

"""The isolated LLM session of one visit side (design §3.6.1, §5 PR-09a ``session_pool.py``).

A visit never touches ``mgr.session``: each side talks through its own
``OmniOfflineClient`` built from the reviewed visit persona (the caller
passes ``build_visit_instructions(...)``; the original character card is
never read here, OD-10 v3), with no tools, a short response budget and the
neutral family term as ``master_name``.

History order is the visit's total order ``(lp, side_rank)`` (host 0, guest
1), not arrival order, so both sides feed the same history to their LLM.
Every message the runtime adds is registered with its key
(:func:`append_visit_message`, :func:`tag_last_turn`); :func:`sort_visit_history`
re-sorts before each LLM turn (inside ``turn_lock``). A message without a
key stays right after the keyed message it followed; the leading system
message never moves.

Streaming: the client's ``on_text_delta`` forwards to the sink the current
line installed (:meth:`VisitSession.set_sink`); a delta that arrives with no
sink is dropped. Rerolls of the length guard are off: a retry would push a
second answer into a line whose first answer is already being spoken.
"""

from __future__ import annotations
from collections.abc import Awaitable, Callable
from typing import Any, Optional

from config.prompts.prompts_visit import get_family_neutral_term
from config.visit_settings import VISIT_RESPONSE_MAX_TOKENS
from services.visit.runtime.history import (  # noqa: F401
    _content_text,
    _effective_keys,
    _system_prefix_len,
    _UNKEYED_FLOOR,
    append_visit_message,
    DeltaSink,
    estimate_turn_usage,
    pop_trailing_ai_message,
    SIDE_RANK,
    sort_key,
    sort_visit_history,
    SortKey,
    tag_last_turn,
    trim_visit_history,
    VISIT_HISTORY_MAX_MESSAGES,
    VISIT_HISTORY_TRIM_TO_MESSAGES,
    VisitSession,
)
from utils.logger_config import get_module_logger

logger = get_module_logger(__name__, "Main")


async def create_visit_session(
    name: str,
    side: str,
    *,
    instructions: str,
    lang: str | None,
    api_config: dict | None = None,
    client_factory: Callable[..., Any] | None = None,
) -> VisitSession:
    """Build and connect one side's isolated session.

    ``instructions`` is the full system prompt built by the caller from the
    reviewed persona and the visit memory block. ``api_config`` defaults to
    the ``conversation`` model; ``client_factory`` defaults to
    ``OmniOfflineClient`` (tests pass a fake).
    """
    if side not in SIDE_RANK:
        raise ValueError("side must be 'host' or 'guest'")
    if api_config is None:
        from utils.config_manager import get_config_manager

        api_config = await get_config_manager().aget_model_api_config("conversation")
    if client_factory is None:
        from main_logic.omni_offline_client import OmniOfflineClient

        client_factory = OmniOfflineClient
    holder: dict[str, VisitSession] = {}

    async def forward(text: str, is_first: bool = False, **kwargs: Any) -> None:
        session = holder.get("session")
        if session is not None:
            await session.on_text_delta(text, is_first, **kwargs)

    client = client_factory(
        base_url=api_config.get("base_url", ""),
        api_key=api_config.get("api_key", ""),
        model=api_config.get("model", ""),
        provider_type=api_config.get("provider_type"),
        api_protocol=api_config.get("api_protocol"),
        on_text_delta=forward,
        max_response_length=VISIT_RESPONSE_MAX_TOKENS,
        character_name=name,
        master_name=get_family_neutral_term(lang),
        tool_definitions=[],
    )
    # The length guard does not reroll: rerolling feeds a second answer into the line already being spoken.
    client.max_response_rerolls = 0
    # Consecutive similar replies do not clear history, which would erase ordered utterances from both sides and this round's markers.
    client.repetition_reset_enabled = False
    session = VisitSession(client=client, side=side)
    holder["session"] = session
    try:
        await client.connect(instructions=instructions)
    except BaseException:
        await close_visit_session(session)
        raise
    return session


async def close_visit_session(session: VisitSession) -> None:
    """Drop the sink and close the client (never raises)."""
    session.set_sink(None)
    close: Optional[Callable[[], Awaitable[Any]]] = getattr(session.client, "close", None)
    if close is None:
        return
    try:
        await close()
    except Exception as exc:  # noqa: BLE001 - Do not raise on cleanup paths.
        logger.warning("visit session: close failed: %s", type(exc).__name__)
