"""Bounded text generation with exactly one read-only tool: recall_memory."""
import asyncio
import json
import re

from config import platform_settings as limits
from utils.llm_client import create_chat_llm_async, ChatOpenAI
from utils.llm_client.generation import GenerationStream
from utils.llm_client.thinking import strip_thinking_segments
from utils.llm_client.tool_support import classify_tools_refusal
from utils.llm_tool_leak_filter import strip_tool_call_leaks
from .budget import budget_dialogue_messages, dialogue_context_window, dialogue_output_tokens

_RECALL = {"type": "function", "function": {
    "name": "recall_memory", "description": "查找主人与当前角色已保存的记忆。只读，不执行任务。",
    "parameters": {"type": "object", "properties": {"query": {"type": "string"}},
                   "required": ["query"], "additionalProperties": False}}}


async def generate_reply(config, messages, *, recall, check):
    context_window = dialogue_context_window(config)
    client_config = {key: value for key, value in config.items() if key != "context_window"}
    client = await create_chat_llm_async(
        **client_config, streaming=True, max_retries=0,
        max_completion_tokens=dialogue_output_tokens(context_window),
        timeout=limits.DIALOGUE_TIMEOUT_SECONDS)
    async def before_cache_retry():
        await check()
        return True

    try:
        # At most one recall round and one final text request. No plugins/tasks.
        for turn in range(2):
            await check()
            text, reasoning, deltas = [], [], []
            size = 0
            finish_reason = None
            overrides = {"tools": [_RECALL], "tool_choice": "auto" if turn == 0 else "none"}
            # Budget the complete wire request again after recall, not individual
            # components independently. Tokenizer initialization stays off-loop.
            request_messages = await asyncio.to_thread(
                budget_dialogue_messages, messages, overrides, context_window)
            plain_text = False
            for attempt in range(2):
                await check()
                received_any = False
                try:
                    async with GenerationStream(client, request_messages, overrides=overrides, before_cache_retry=before_cache_retry) as stream:  # noqa: LLM_INPUT_BUDGET  # budget_dialogue_messages includes tools and reserves output
                        async for chunk in stream:
                            received_any = True  # Even an empty/usage chunk forbids retry.
                            if chunk.finish_reason:
                                finish_reason = chunk.finish_reason
                            size += len(chunk.content or "") + len(chunk.reasoning_content or "")
                            size += len(json.dumps(chunk.tool_call_deltas or [], ensure_ascii=False))
                            if size > limits.DIALOGUE_MAX_CONTEXT_CHARS:
                                raise ValueError("model_response_too_large")
                            text.append(chunk.content or "")
                            reasoning.append(chunk.reasoning_content or "")
                            deltas.append(chunk.tool_call_deltas)
                    break
                except Exception as exc:
                    if attempt or received_any or classify_tools_refusal(exc) is None:
                        raise
                    # Same bounded messages, once, without either tools parameter.
                    # This is a final text response, never another recall round.
                    overrides = {}
                    plain_text = True
            await check()
            if finish_reason == "content_filter":
                raise ValueError("dialogue_content_filtered")
            content = strip_thinking_segments("".join(text))
            # The shared desktop stripper intentionally keeps unmatched opens.
            # Buffered independent replies must not publish a length-cut thought.
            content = re.split(r"<think(?:ing)?\s*>", content, maxsplit=1, flags=re.IGNORECASE)[0].strip()
            content = strip_tool_call_leaks(content, tool_names={"recall_memory"}).strip()
            calls = ChatOpenAI.collect_tool_calls(deltas)
            if not calls:
                return content
            if plain_text or turn or any(call.name != "recall_memory" for call in calls):
                raise ValueError("unsupported_dialogue_tool")
            # Providers may emit parallel recalls. Keep the one-recall budget
            # and replay only the call actually executed, after checking all names.
            call = calls[0]
            args = json.loads(call.arguments)
            if not isinstance(args, dict) or set(args) != {"query"} or not isinstance(args["query"], str) or not 0 < len(args["query"]) <= 2000:
                raise ValueError("invalid_recall_query")
            result = await recall(args["query"])
            # Some compatible endpoints omit IDs; replay one matching nonempty
            # ID on both sides of the single allowed recall call.
            call_id = call.id or "call_0"
            wire = {"id": call_id, "type": "function", "function": {
                "name": call.name, "arguments": call.arguments}}
            if call.extra_content:
                wire["extra_content"] = call.extra_content
            assistant = {"role": "assistant", "content": content, "tool_calls": [wire]}
            if any(reasoning):
                assistant["reasoning_content"] = "".join(reasoning)
            messages.extend([assistant, {"role": "tool", "tool_call_id": call_id, "content": result}])
    finally:
        await client.aclose()
