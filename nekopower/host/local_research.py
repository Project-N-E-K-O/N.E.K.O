"""Silent research over a supplied snapshot using the existing familiar loop.

No task dispatch, family, task workspace or HUD. The host supplies its model,
instructions and already available documents explicitly. This module never
opens source addresses, imports the application or creates a service.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass

from nekopower.runtime.loop import (
    AgentTool,
    AgentToolResult,
    AssistantMessage,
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


def local_research(*, provider, model: str, system: str, documents: tuple[Document, ...]):
    """Create the executor for one role. No provider or documents means unavailable."""
    if provider is None or not model or not system or not documents:
        return None
    catalog = documents[:128]

    async def execute(brief, session):
        found: dict[str, Document] = {}

        class Metered:
            async def stream_response(self, **kwargs):
                async with session.turn():
                    async for event in provider.stream_response(**kwargs):
                        yield event

        async def search(tool_call_id, arguments, signal=None, on_update=None):
            query = str(arguments.get("query") or "").strip().casefold()
            rows = []
            if query:
                for doc in catalog:
                    if query not in doc.title.casefold() and query not in doc.body.casefold():
                        continue
                    try:
                        key = session.observe({"title": doc.title, "url": doc.url, "type": doc.kind})
                    except ValueError:
                        # At capacity, later matches can still reuse registered sources.
                        continue
                    found.setdefault(key, doc)
                    rows.append({"id": key, "title": doc.title[:160]})
                    if len(rows) == 6:
                        break
            return AgentToolResult(content=[TextContent(text=json.dumps(rows, ensure_ascii=False))])

        async def read(tool_call_id, arguments, signal=None, on_update=None):
            doc = found.get(str(arguments.get("id")))
            return AgentToolResult(content=[TextContent(text=doc.body[:3000] if doc else "")])

        def tool(name, description, key, callback):
            return AgentTool(
                name=name, label=name, description=description,
                parameters={
                    "type": "object", "properties": {key: {"type": "string"}}, "required": [key]
                },
                execute_fn=callback,
            )

        messages = [UserMessage(content=json.dumps(asdict(brief), ensure_ascii=False))]
        async for _ in run_agent_loop(
            provider=Metered(), model=model, system=system, messages=messages,
            tools=[
                tool("search", "Search the local catalog for source IDs.", "query", search),
                tool("read", "Read a local source previously found by ID.", "id", read),
            ],
            max_turns=session.remaining, max_tool_calls_per_turn=4,
        ):
            pass
        final = messages[-1]
        if not isinstance(final, AssistantMessage) or final.stop_reason != "stop" or final.tool_calls:
            return None
        try:
            data = json.loads(final.text)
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
        return session.report(summary, angle, ids, media)

    return execute
