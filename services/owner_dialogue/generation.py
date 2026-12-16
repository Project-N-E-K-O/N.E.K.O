"""Bounded text generation with exactly one read-only tool: recall_memory."""
import json

from config import platform_settings as limits
from utils.llm_client import create_chat_llm, ChatOpenAI
from utils.llm_client.generation import GenerationStream
from utils.llm_client.thinking import strip_thinking_segments

_RECALL = {"type": "function", "function": {
    "name": "recall_memory", "description": "查找主人与当前角色已保存的记忆。只读，不执行任务。",
    "parameters": {"type": "object", "properties": {"query": {"type": "string"}},
                   "required": ["query"], "additionalProperties": False}}}


async def generate_reply(config, messages, *, recall, check):
    client = create_chat_llm(**config, streaming=True, max_retries=0,
                             max_completion_tokens=limits.DIALOGUE_MAX_OUTPUT_TOKENS,
                             timeout=limits.DIALOGUE_TIMEOUT_SECONDS)
    try:
        # At most one recall round and one final text request. No plugins/tasks.
        for turn in range(2):
            await check()
            text, reasoning, deltas = [], [], []
            size = 0
            finish_reason = None
            async with GenerationStream(client, messages, overrides={  # noqa: LLM_INPUT_BUDGET  # OwnerDialogue caps persona, memory, history and text; recall capped too
                "tools": [_RECALL], "tool_choice": "auto" if turn == 0 else "none",
            }) as stream:
                async for chunk in stream:
                    if chunk.finish_reason:
                        finish_reason = chunk.finish_reason
                    size += len(chunk.content or "") + len(chunk.reasoning_content or "")
                    size += len(json.dumps(chunk.tool_call_deltas or [], ensure_ascii=False))
                    if size > limits.DIALOGUE_MAX_CONTEXT_CHARS:
                        raise ValueError("model_response_too_large")
                    text.append(chunk.content or "")
                    reasoning.append(chunk.reasoning_content or "")
                    deltas.append(chunk.tool_call_deltas)
            await check()
            if finish_reason == "content_filter":
                raise ValueError("dialogue_content_filtered")
            content = strip_thinking_segments("".join(text))
            calls = ChatOpenAI.collect_tool_calls(deltas)
            if not calls:
                return content
            if turn or len(calls) != 1 or calls[0].name != "recall_memory":
                raise ValueError("unsupported_dialogue_tool")
            call = calls[0]
            args = json.loads(call.arguments)
            if not isinstance(args, dict) or set(args) != {"query"} or not isinstance(args["query"], str) or not 0 < len(args["query"]) <= 2000:
                raise ValueError("invalid_recall_query")
            result = await recall(args["query"])
            wire = {"id": call.id, "type": "function", "function": {
                "name": call.name, "arguments": call.arguments}}
            if call.extra_content:
                wire["extra_content"] = call.extra_content
            assistant = {"role": "assistant", "content": content, "tool_calls": [wire]}
            if any(reasoning):
                assistant["reasoning_content"] = "".join(reasoning)
            messages.extend([assistant, {"role": "tool", "tool_call_id": call.id, "content": result}])
    finally:
        await client.aclose()
