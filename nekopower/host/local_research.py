"""One silent familiar loop for supplied snapshots and read-only topic research."""
from __future__ import annotations

import json
from collections.abc import Callable
from contextlib import AsyncExitStack, aclosing
from dataclasses import asdict, dataclass

from nekopower.runtime.loop import (
    AgentTool,
    AgentToolResult,
    AssistantMessage,
    MessageEndEvent,
    TextContent,
    UserMessage,
    run_agent_loop,
)


@dataclass(frozen=True, slots=True)
class Document:
    title: str
    url: str
    body: str
    kind: str = "article"


@dataclass(frozen=True, slots=True)
class ResearchTurn:
    """One timed model response. Input includes both cache components."""

    model: str
    status: str
    elapsed_ms: int
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_tokens: int | None = None
    cache_write_tokens: int | None = None


def _receipt(message: AssistantMessage, model: str) -> ResearchTurn | None:
    # Only provider responses carry timing. Tool results and loop-generated
    # notices must not add a model call to the host's local counters.
    if message.timing is None:
        return None
    actual = message.response_model or (model if message.model == "unknown" else message.model)
    fields = (actual, message.stop_reason, message.timing.total_duration_ms)
    usage = message.usage
    present = usage.model_fields_set
    if not {"input", "output"} <= present or min(
        usage.input, usage.output, usage.cache_read, usage.cache_write,
    ) < 0:
        return ResearchTurn(*fields)
    return ResearchTurn(
        *fields,
        input_tokens=usage.input + usage.cache_read + usage.cache_write,
        output_tokens=usage.output,
        cached_tokens=usage.cache_read if "cache_read" in present else None,
        cache_write_tokens=usage.cache_write if "cache_write" in present else None,
    )


def local_research(
    *, provider, model: str, system: str, documents: tuple[Document, ...],
    on_turn: Callable[[ResearchTurn], None] | None = None,
):
    """Create the executor for one role. No provider or documents means unavailable."""
    if provider is None or not model or not system or not documents:
        return None
    catalog = documents[:128]

    async def lookup(query):
        term = query.casefold()
        return [doc for doc in catalog if term in doc.title.casefold() or term in doc.body.casefold()]

    async def execute(brief, session):
        return await run_research(
            brief, session, provider=provider, model=model, system=system,
            lookup=lookup, on_turn=on_turn,
        )

    return execute


async def run_research(
    brief, session, *, provider, model, system, lookup, on_turn, read_body=None,
):
    """Source IDs are per invocation. Only the host can turn them into a page read."""
    found: dict[str, Document] = {}
    bodies: dict[str, str] = {}

    class Metered:
        def stream_response(self, **kwargs):
            # The loop can leave a stream part-way through. Release its slot
            # and timeout in the calling task, not in a later GC finalizer.
            stream = self._turn(**kwargs)
            streams.push_async_callback(stream.aclose)
            return stream

        async def _turn(self, **kwargs):
            async with session.turn():
                source = provider.stream_response(**kwargs)
                try:
                    async for event in source:
                        yield event
                finally:
                    close = getattr(source, "aclose", None)
                    if close is not None:
                        await close()

    async def read_text(key):
        doc = found.get(key)
        if doc is not None and key not in bodies and session.active() and session.remaining:
            bodies[key] = ""
            body = doc.body if read_body is None else await read_body(doc)
            if session.active():
                bodies[key] = body[:3000]
        return bodies.get(key, "")

    async def search(tool_call_id, arguments, signal=None, on_update=None):
        query = str(arguments.get("query") or "").strip()
        rows = []
        first_new = None
        if query and session.active() and session.remaining:
            for doc in await lookup(query):
                try:
                    key = session.observe({"title": doc.title, "url": doc.url, "type": doc.kind})
                except ValueError:
                    continue
                is_new = key not in found
                source = found.setdefault(key, doc)
                row = {"id": key, "title": source.title[:160]}
                rows.append(row)
                if is_new and first_new is None:
                    first_new = row
                if len(rows) == 6:
                    break
        # A follow-up may leave only the synthesis turn. Prefer one new URL,
        # then the highest-ranked unread hit. Failed reads also count as attempts.
        if read_body is not None and bodies and session.remaining == 1:
            pick = first_new or next((hit for hit in rows if hit["id"] not in bodies), None)
            if pick is not None:
                text = await read_text(pick["id"])
                if text.strip():
                    pick["body"] = text
        return AgentToolResult(content=[TextContent(text=json.dumps(rows, ensure_ascii=False))])

    async def read(tool_call_id, arguments, signal=None, on_update=None):
        text = await read_text(str(arguments.get("id")))
        return AgentToolResult(content=[TextContent(text=text)])

    def tool(name, description, key, callback):
        return AgentTool(
            name=name, label=name, description=description,
            parameters={
                "type": "object", "properties": {key: {"type": "string"}}, "required": [key]
            },
            execute_fn=callback,
            execution_mode="parallel" if name == "read" else "sequential",
        )

    messages = [UserMessage(content=json.dumps(asdict(brief), ensure_ascii=False))]
    events = run_agent_loop(
        provider=Metered(), model=model, system=system, messages=messages,
        tools=[
            tool("search", "Search for source IDs by keyword.", "query", search),
            tool("read", "Read the text of a source previously found by ID.", "id", read),
        ],
        max_turns=session.remaining, max_tool_calls_per_turn=4,
    )
    async with AsyncExitStack() as streams, aclosing(events):
        async for event in events:
            if (on_turn is not None and isinstance(event, MessageEndEvent)
                    and isinstance(event.message, AssistantMessage)):
                receipt = _receipt(event.message, model)
                if receipt is not None:
                    try:
                        on_turn(receipt)
                    except Exception:
                        # A broken observer must never replay a model call.
                        pass
            if not session.active():
                return None

    final = messages[-1]
    if not isinstance(final, AssistantMessage) or final.stop_reason != "stop" or final.tool_calls:
        return None
    text = final.text.strip()
    lines = text.splitlines()
    if len(lines) >= 3 and lines[0].strip().lower() in {"```", "```json"} and lines[-1] == "```":
        text = "\n".join(lines[1:-1])
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    summary = data.get("summary")
    ids = data.get("source_ids")
    angle = data.get("online_angle", "")
    media = data.get("media_intent", [])
    if not (
        isinstance(summary, str) and isinstance(angle, str)
        and isinstance(ids, list) and isinstance(media, list)
        and all(isinstance(key, str) for key in (*ids, *media))
    ):
        return None
    if read_body is not None:
        # A search title alone is not evidence of what a page says.
        ids = [key for key in ids if bodies.get(key, "").strip()]
    return session.report(summary, angle, ids, media)
