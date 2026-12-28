"""Independent conversation orchestration over the standard memory API."""
from __future__ import annotations

import asyncio
from utils.dialogue_types import OwnerRequest, OwnerAccessDenied

from config import platform_settings as limits
from utils.dialogue_persona import bounded_platform_persona, configured_character_persona
from utils.dialogue_model import configured_character_model
from .generation import generate_reply
from .budget import MEMORY_CONTEXT_PREFIX


class OwnerDialogue:
    """Borrow persona/model/memory, never a running desktop conversation.

    The caller owns durable admission, conversation serialization and output.
    All callbacks are trusted service dependencies, not message-supplied fields.
    """

    def __init__(self, memory, *, persona=configured_character_persona,
                 model=configured_character_model, generate=generate_reply):
        self.memory = memory
        self.persona = persona
        self.model = model
        self.generate = generate

    async def authorize(self, account_id) -> tuple[str, str, int]:
        profile = await self.memory.profile(account_id)
        if not isinstance(profile, dict) or profile.get("is_owner_dm") is not True:
            raise OwnerAccessDenied("owner_not_authorized")
        entity_id, generation = profile.get("entity_id"), profile.get("generation")
        incarnation = profile.get("incarnation")
        if (profile.get("loaded") is not True or not isinstance(entity_id, str)
                or not entity_id or type(generation) is not int or generation < 0
                or not isinstance(incarnation, str) or not incarnation.strip()):
            raise OwnerAccessDenied("owner_authorization_unavailable")
        return entity_id, incarnation, generation

    async def reply(self, request: OwnerRequest, *, live_check=None) -> str:
        if not request.text.strip() or len(request.text) > limits.DIALOGUE_MAX_TEXT_CHARS:
            raise ValueError("invalid_dialogue_text")
        async with asyncio.timeout(limits.DIALOGUE_TIMEOUT_SECONDS):
            authorization = await self.authorize(request.account_id)

            async def check():
                if live_check is not None:
                    await live_check()
                # A new grant cannot authorize context read under the old grant,
                # even when the account has returned to the same owner entity.
                if await self.authorize(request.account_id) != authorization:
                    raise OwnerAccessDenied("owner_authorization_changed")

            await check()
            persona = await self.persona(request.character)
            config = await self.model()
            if not config:
                raise RuntimeError("conversation_model_unavailable")
            await check()
            # This is a persisted memory snapshot, not desktop in-flight history.
            context = await self.memory.context(request.character)
            await check()
            messages = [{"role": "system", "content": bounded_platform_persona(
                persona, limits.DIALOGUE_MAX_CONTEXT_CHARS)}]
            if context:
                # /new_dialog places recent conversations after persona/profile
                # material; keep the newest history when the snapshot is long.
                messages.append({"role": "system", "content":
                    MEMORY_CONTEXT_PREFIX + context[-limits.DIALOGUE_MAX_CONTEXT_CHARS:]})
            history = []
            remaining = limits.DIALOGUE_MAX_CONTEXT_CHARS
            for item in reversed(request.history[-limits.DIALOGUE_MAX_HISTORY_MESSAGES:]):
                if item.get("role") not in {"user", "assistant"} or not isinstance(item.get("content"), str):
                    continue
                if len(item["content"]) > remaining:
                    break
                remaining -= len(item["content"])
                history.append({"role": item["role"], "content": item["content"]})
            # Either cap can split a turn. The oldest collected messages are
            # at the tail here; discard answers whose question was not retained.
            while history and history[-1]["role"] == "assistant":
                history.pop()
            messages.extend(reversed(history))
            messages.append({"role": "user", "content": request.text})

            async def recall(query):
                await check()
                result = await self.memory.recall(request.character, query)
                await check()
                return result[:limits.DIALOGUE_MAX_CONTEXT_CHARS]

            # Character caps bound assembly; generation applies one shared token
            # budget to the complete payload before every provider request.
            reply = await self.generate(config, messages, recall=recall, check=check)
            await check()
            if not isinstance(reply, str) or not reply.strip():
                raise ValueError("empty_dialogue_reply")
            return reply.strip()

    async def remember(self, request: OwnerRequest, reply: str):
        # A separate persistence stage: never repeat generation after a cache timeout.
        await self.authorize(request.account_id)
        return await self.memory.cache(request.character, request.account_id, request.text, reply)
